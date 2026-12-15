//! 独立的公开 Graph CLI 行为：运算/条件/返回/字段交付与重绑定反例。

use std::collections::BTreeSet;
use std::env;
use std::fs;
use std::path::PathBuf;
use std::process::Command;
use std::sync::atomic::{AtomicU64, Ordering};

use serde_json::{Value, json};
use sha2::Digest;

static NEXT_WORKSPACE: AtomicU64 = AtomicU64::new(0);

const OPERATIONS_SOURCE: &str = r#"from typing import TypedDict

class Payload(TypedDict):
    id: int

def produce() -> Payload:
    return {"id": 1}

def consume(data: Payload):
    alias = data
    combined = alias | {}
    compared = alias is data
    if alias:
        return alias
    return {}

def entry():
    consume(produce())
"#;

const FIELDS_SOURCE: &str = r#"from typing import TypedDict

class Payload(TypedDict):
    id: int

def produce() -> Payload:
    return {"id": 1}

def consume(data: Payload):
    target = {}
    target["saved"] = data
    data["id"] = 2
    fetched = data["id"]
    return None

def entry():
    consume(produce())
"#;

const REBOUND_SOURCE: &str = r#"from typing import TypedDict

class Payload(TypedDict):
    id: int

def produce() -> Payload:
    return {"id": 1}

def consume(data: Payload):
    alias = data
    unused = alias
    data = {"id": 2}
    if data:
        return data
    return {}

def entry():
    consume(produce())
"#;

struct TemporaryWorkspace(PathBuf);

impl TemporaryWorkspace {
    fn new(case: &str) -> Self {
        let sequence = NEXT_WORKSPACE.fetch_add(1, Ordering::Relaxed);
        let root = env::temp_dir().join(format!(
            "rqg-graph-observations-{}-{case}-{sequence}",
            std::process::id()
        ));
        fs::create_dir(&root).expect("create isolated Graph observation workspace");
        Self(root)
    }
}

impl Drop for TemporaryWorkspace {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.0).expect("remove owned Graph observation workspace");
    }
}

fn run_cli(arguments: &[&str]) -> Value {
    let binary = env::var_os("RQG_GRAPH_CLI")
        .expect("RQG_GRAPH_CLI must name the same-source compiled Graph CLI");
    let output = Command::new(binary)
        .args(arguments)
        .output()
        .expect("run real Graph CLI");
    assert!(
        output.status.success(),
        "Graph CLI failed: {}\n{}",
        String::from_utf8_lossy(&output.stderr),
        String::from_utf8_lossy(&output.stdout)
    );
    serde_json::from_slice(&output.stdout).expect("Graph CLI JSON response")
}

fn declaration_id(document: &Value, name: &str) -> String {
    document["declarations"]
        .as_array()
        .expect("native declarations")
        .iter()
        .find(|row| row["qualified_name"] == name)
        .and_then(|row| row["declaration_id"].as_str())
        .unwrap_or_else(|| panic!("missing native declaration {name}"))
        .to_owned()
}

fn observe_case(case: &str, source: &str, expected_source_sha256: &str) -> Value {
    let workspace = TemporaryWorkspace::new(case);
    let project = workspace.0.join("project");
    fs::create_dir(&project).expect("create isolated source snapshot root");
    fs::write(project.join("sample.py"), source).expect("write independent source fixture");
    let source_sha256 = sha2::Sha256::digest(source.as_bytes())
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect::<String>();
    assert_eq!(
        source_sha256, expected_source_sha256,
        "fixture source changed"
    );
    let repository = project.to_str().expect("UTF-8 workspace path");
    let declarations = run_cli(&["declarations", "--repo", repository, "--format", "json"]);
    assert_eq!(declarations["schema"], "rqg.graph.declarations.v1");
    let schema = declaration_id(&declarations, "sample.Payload");
    let producer = declaration_id(&declarations, "sample.produce");
    let consumer = declaration_id(&declarations, "sample.consume");
    let request = json!({
        "schema": "rqg.graph.contract_evidence.request.v1",
        "source_snapshot_sha256": declarations["source_snapshot"]["sha256"],
        "schema_fields": [{
            "schema_symbol_id": schema,
            "path": "sample.py", "source_sha256": source_sha256,
            "line": 4, "field": "id", "required": true, "type_binding": "BUILTIN",
        }],
        "producers": [{
            "schema_symbol_id": schema, "producer_symbol_id": producer,
            "path": "sample.py", "source_sha256": source_sha256,
            "line": 7, "declaration_kind": "OBSERVED_RETURN_LITERAL",
        }],
        "consumer_bindings": [{
            "schema_symbol_id": schema, "consumer_symbol_id": consumer,
            "path": "sample.py", "source_sha256": source_sha256,
            "line": 9, "column": 12, "receiver": "data", "declared_type": "Payload",
        }],
        "consumers": [],
        "domain_coverage": {
            "python_file_count": 1, "python_parsed_file_count": 1,
            "complete": true, "parse_failures": [],
        },
    });
    let contracts = workspace.0.join("contracts.json");
    fs::write(
        &contracts,
        serde_json::to_vec_pretty(&request).expect("serialize domain contract"),
    )
    .expect("write independent domain input");
    let result = run_cli(&[
        "contract-evidence",
        "--repo",
        repository,
        "--target-id",
        &consumer,
        "--file",
        "sample.py",
        "--contracts-json",
        contracts.to_str().expect("UTF-8 contract path"),
    ]);
    assert_eq!(result["schema"], "rqg.graph.contract_evidence.v1");
    assert_eq!(result["provider"], "bifrost-native");
    assert_eq!(
        result["source_snapshot"]["sha256"],
        request["source_snapshot_sha256"]
    );
    assert!(result["provider_run"]["sha256"].is_string());
    for witness in result["usage_witnesses"]
        .as_array()
        .expect("public usage witnesses")
    {
        assert_eq!(witness["producer"], "sample.produce");
        assert_eq!(witness["consumer"], "sample.consume");
        assert_eq!(witness["proof"], "SOURCE_BOUND_MAY");
        assert!(
            witness["value_flow"]["steps"]
                .as_array()
                .is_some_and(|steps| !steps.is_empty()),
            "a Usage Witness must retain native source-to-boundary steps"
        );
        if witness["boundary"]["kind"] != "CALL_ARGUMENT_BINDING" {
            assert_eq!(witness["boundary"]["observation"]["path"], "sample.py");
            assert_eq!(
                witness["boundary"]["observation"]["source_sha256"],
                source_sha256
            );
            assert!(witness["boundary"]["observation"]["line"].is_u64());
        }
    }
    assert!(result["effects"].as_array().is_some_and(Vec::is_empty));
    assert_ne!(result["coverage"]["usage_observation"], "UNUSED");
    result
}

#[test]
fn native_reads_report_operation_comparison_condition_and_return_delivery() {
    let result = observe_case(
        "operations",
        OPERATIONS_SOURCE,
        "67374f9b6b4e44ca7575ad6a25f555074b3f88020c0607e3d53d57b3a011322e",
    );
    let observed = result["usage_witnesses"]
        .as_array()
        .expect("usage witnesses")
        .iter()
        .filter_map(|witness| {
            Some((
                witness["boundary"]["kind"].as_str()?,
                witness["boundary"]["observation"]["line"].as_u64()?,
            ))
        })
        .collect::<BTreeSet<_>>();
    for expected in [
        ("OPERATION_READ", 11),
        ("COMPARISON_READ", 12),
        ("CONDITION_READ", 13),
        ("RETURN_DELIVERY", 14),
    ] {
        assert!(
            observed.contains(&expected),
            "missing independent observation {expected:?}: {result}"
        );
    }
    assert!(
        observed.iter().all(|(_, line)| *line != 10),
        "ordinary alias assignment is propagation, not a usage boundary"
    );
}

#[test]
fn native_memory_facts_distinguish_field_value_delivery_and_receiver_use() {
    let result = observe_case(
        "fields",
        FIELDS_SOURCE,
        "cbb7fd814e34cab1afbfa1ddd3948b634f0e06ed5701656021fcdc315b134db1",
    );
    let observed = result["usage_witnesses"]
        .as_array()
        .expect("usage witnesses")
        .iter()
        .filter_map(|witness| {
            Some((
                witness["boundary"]["kind"].as_str()?,
                witness["boundary"]["observation"]["line"].as_u64()?,
                witness["boundary"]["observation"]["role"].as_str()?,
            ))
        })
        .collect::<BTreeSet<_>>();
    for expected in [
        ("FIELD_WRITE", 11, "stored_value"),
        ("FIELD_WRITE", 12, "receiver"),
        ("FIELD_READ", 13, "receiver"),
    ] {
        assert!(
            observed.contains(&expected),
            "missing independent field boundary {expected:?}: {result}"
        );
    }
}

#[test]
fn copying_then_rebinding_does_not_attribute_later_observations_to_the_old_producer() {
    let result = observe_case(
        "rebound",
        REBOUND_SOURCE,
        "15e1d5696135f6d1b7778e7d7cb756eb39ec65441e74e11b1a341182ae4f7978",
    );
    let witnesses = result["usage_witnesses"]
        .as_array()
        .expect("usage witnesses");
    assert!(
        witnesses
            .iter()
            .any(|witness| witness["boundary"]["kind"] == "CALL_ARGUMENT_BINDING"),
        "the completed call boundary survives later formal rebinding"
    );
    assert!(
        witnesses
            .iter()
            .all(|witness| witness["boundary"]["kind"] == "CALL_ARGUMENT_BINDING"),
        "alias copies are propagation and later uses of the replacement have a different value identity: {result}"
    );
}
