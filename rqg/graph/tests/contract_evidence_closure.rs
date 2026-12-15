//! Public CLI contracts for bounded C3 proofs; no private graph/solver helpers.
#![cfg(feature = "flow")]

use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::atomic::{AtomicU64, Ordering};

use serde_json::{Value, json};
use sha2::Digest;

static NEXT_WORKSPACE: AtomicU64 = AtomicU64::new(0);

struct Workspace {
    root: PathBuf,
    project: PathBuf,
}

impl Workspace {
    fn new() -> Self {
        let id = NEXT_WORKSPACE.fetch_add(1, Ordering::Relaxed);
        let root = env::temp_dir().join(format!("rqg-c3-public-{}-{id}", std::process::id()));
        let project = root.join("project");
        fs::create_dir_all(&project).expect("create isolated public C3 fixture");
        Self { root, project }
    }

    fn path(&self) -> &Path {
        &self.project
    }
}

impl Drop for Workspace {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.root).expect("remove isolated public C3 fixture");
    }
}

fn cli(arguments: &[&str]) -> Value {
    let executable =
        env::var_os("RQG_GRAPH_CLI").expect("RQG_GRAPH_CLI must name the same-source Graph CLI");
    let output = Command::new(executable)
        .args(arguments)
        .output()
        .expect("run public Graph CLI");
    assert!(
        output.status.success(),
        "{}\n{}",
        String::from_utf8_lossy(&output.stderr),
        String::from_utf8_lossy(&output.stdout)
    );
    serde_json::from_slice(&output.stdout).expect("public JSON result")
}

fn declaration(document: &Value, name: &str) -> String {
    document["declarations"]
        .as_array()
        .expect("native declarations")
        .iter()
        .find(|row| row["qualified_name"] == name)
        .and_then(|row| row["declaration_id"].as_str())
        .unwrap_or_else(|| panic!("missing native declaration {name}"))
        .to_owned()
}

fn query(body: &str, include_producer: bool) -> Value {
    let source = format!(
        "from typing import TypedDict\n\nclass Payload(TypedDict):\n    id: int\n\ndef produce() -> Payload:\n    return {{\"id\": 7}}\n\ndef consume(data: Payload, flag: bool, callback):\n{body}\n\ndef dispatch(flag: bool, callback):\n    payload = produce()\n    consume(payload, flag, callback)\n"
    );
    let workspace = Workspace::new();
    fs::write(workspace.path().join("sample.py"), &source).expect("write public Python fixture");
    let source_hash = sha2::Sha256::digest(source.as_bytes())
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect::<String>();
    let repository = workspace.path().to_str().expect("UTF-8 repository path");
    let declarations = cli(&["declarations", "--repo", repository, "--format", "json"]);
    let schema_id = declaration(&declarations, "sample.Payload");
    let producer_id = declaration(&declarations, "sample.produce");
    let consumer_id = declaration(&declarations, "sample.consume");
    let producers = if include_producer {
        vec![
            json!({"schema_symbol_id": schema_id, "producer_symbol_id": producer_id,
                    "path": "sample.py", "source_sha256": source_hash, "line": 7,
                    "declaration_kind": "OBSERVED_RETURN_LITERAL"}),
        ]
    } else {
        Vec::new()
    };
    let request = json!({
        "schema": "rqg.graph.contract_evidence.request.v1",
        "source_snapshot_sha256": declarations["source_snapshot"]["sha256"],
        "schema_fields": [{"schema_symbol_id": schema_id, "path": "sample.py",
                           "source_sha256": source_hash, "line": 4, "field": "id",
                           "required": false, "type_binding": "BUILTIN"}],
        "producers": producers,
        "consumer_bindings": [{"schema_symbol_id": schema_id, "consumer_symbol_id": consumer_id,
                               "path": "sample.py", "source_sha256": source_hash, "line": 9,
                               "column": 12, "receiver": "data", "declared_type": "Payload"}],
        "consumers": [],
        "domain_coverage": {"python_file_count": 1, "python_parsed_file_count": 1,
                            "complete": true, "parse_failures": []},
    });
    // Query DTOs are outside the analyzed repository: creating a request must
    // not change the SourceSnapshot returned by the declarations query.
    let contracts = workspace.root.join("contracts.json");
    fs::write(
        &contracts,
        serde_json::to_vec(&request).expect("serialize public contract"),
    )
    .expect("write public contract");
    let result = cli(&[
        "contract-evidence",
        "--repo",
        repository,
        "--target-id",
        &consumer_id,
        "--file",
        "sample.py",
        "--contracts-json",
        contracts.to_str().expect("UTF-8 request path"),
    ]);
    assert_eq!(result["schema"], "rqg.graph.contract_evidence.v1");
    assert_eq!(result["provider"], "bifrost-native");
    let closure = &result["coverage"]["usage_closure"];
    assert_eq!(
        closure["all_path_must"], "NOT_PROVEN",
        "conditional consumer proofs cannot become whole-program MUST"
    );
    assert_eq!(closure["whole_program_unused"], "NOT_PROVEN");
    for scope in closure["consumer_scopes"]
        .as_array()
        .expect("explicit consumer scopes")
    {
        assert_eq!(
            scope["scope"],
            "CONSUMER_INVOCATION_AFTER_NATIVE_PRODUCER_DELIVERY"
        );
        assert_eq!(
            scope["source_snapshot_sha256"],
            result["source_snapshot"]["sha256"]
        );
        assert_eq!(scope["whole_program_unused"], "NOT_PROVEN");
        assert_eq!(scope["unconditional_all_path_must"], "NOT_PROVEN");
    }
    result
}

fn certificates(result: &Value) -> Vec<&Value> {
    result["coverage"]["usage_closure"]["consumer_scopes"]
        .as_array()
        .expect("consumer scopes")
        .iter()
        .flat_map(|scope| {
            scope["certificates"]
                .as_array()
                .expect("source-specific certificates")
        })
        .collect()
}

fn has_real_delivery(certificate: &Value) -> bool {
    certificate["native_return_source"] == true
        && certificate["delivery"]["steps"]
            .as_array()
            .is_some_and(|steps| {
                steps
                    .iter()
                    .any(|step| step["kind"] == "Edge(NormalReturn)")
                    && steps.iter().any(|step| step["kind"] == "Edge(Call)")
            })
}

#[test]
fn producer_return_is_observed_on_every_normal_consumer_return() {
    let result = query("    return data", true);
    assert!(
        certificates(&result).iter().any(|certificate| {
            has_real_delivery(certificate)
                && certificate["control"]["normal_return_must"] == "PROVEN"
                && certificate["control"]["all_local_paths_must"] == "PROVEN"
                && certificate["observations"].as_array().is_some_and(|rows| {
                    !rows.is_empty() && rows.iter().all(|row| row["kind"] != "FORMAL_ENTRY")
                })
        }),
        "a native Producer-return -> Consumer-return route must support a non-vacuous bounded MUST: {result}"
    );
}

#[test]
fn both_normal_branches_observe_the_delivered_value() {
    let result = query("    if flag:\n        return data\n    return data", true);
    assert!(
        certificates(&result).iter().any(|certificate| {
            has_real_delivery(certificate)
                && certificate["control"]["normal_return_must"] == "PROVEN"
        }),
        "two distinct observation sites collectively cover the normal exits: {result}"
    );
}

#[test]
fn a_real_normal_bypass_preserves_may_without_claiming_must() {
    let result = query("    if flag:\n        return data\n    return None", true);
    let rows = certificates(&result);
    assert!(
        rows.iter().any(|certificate| has_real_delivery(certificate)
            && certificate["observation"] == "SOURCE_BOUND_MAY"
            && certificate["control"]["normal_exit_bypass"] == true),
        "retain the used branch and native bypass: {result}"
    );
    assert!(
        rows.iter()
            .all(|certificate| certificate["control"]["normal_return_must"] != "PROVEN")
    );
}

#[test]
fn closed_unused_consumer_body_does_not_erase_argument_delivery() {
    let result = query("    return None", true);
    assert!(
        certificates(&result).iter().any(|certificate| {
            has_real_delivery(certificate)
                && certificate["negative_certificate"]["status"] == "CLOSED"
                && certificate["observation"] == "UNUSED_IN_THIS_CONSUMER_INVOCATION"
                && certificate["negative_certificate"]["native_result_complete"] == true
        }),
        "complete native coverage should certify this bounded negative: {result}"
    );
    assert!(
        result["usage_witnesses"]
            .as_array()
            .expect("usage witnesses")
            .iter()
            .any(|witness| witness["boundary"]["kind"] == "CALL_ARGUMENT_BINDING"),
        "the call-site handoff remains a genuine use outside the consumer-body negative scope"
    );
}

#[test]
fn a_loop_before_the_observation_keeps_nonreturning_paths_open() {
    let result = query("    while flag:\n        pass\n    return data", true);
    let rows = certificates(&result);
    assert!(!rows.is_empty());
    assert!(
        rows.iter()
            .all(|certificate| certificate["control"]["all_local_paths_must"] != "PROVEN")
    );
    assert!(
        rows.iter()
            .any(|certificate| certificate["control"]["cycle_before_observation"] == true),
        "the native cycle cannot be hidden by normal-exit dominance: {result}"
    );
}

#[test]
fn an_exception_before_observation_never_gets_all_exit_must() {
    let result = query(
        "    if flag:\n        raise ValueError(\"stop\")\n    return data",
        true,
    );
    let rows = certificates(&result);
    assert!(!rows.is_empty());
    assert!(
        rows.iter()
            .all(|certificate| certificate["control"]["all_local_paths_must"] != "PROVEN")
    );
}

#[test]
fn an_open_callback_is_not_a_closed_unused_body() {
    let result = query("    callback(data)\n    return None", true);
    let rows = certificates(&result);
    assert!(!rows.is_empty());
    assert!(
        rows.iter()
            .all(|certificate| certificate["negative_certificate"]["status"] != "CLOSED")
    );
}

#[test]
fn an_implicit_truth_call_can_diverge_before_a_finally_observation() {
    let result = query(
        "    try:\n        if flag:\n            pass\n    finally:\n        return data",
        true,
    );
    let rows = certificates(&result);
    assert!(
        rows.iter()
            .any(|certificate| has_real_delivery(certificate)),
        "this counterexample must retain a real Producer-to-Consumer delivery: {result}"
    );
    assert!(
        rows.iter().any(|certificate| {
            has_real_delivery(certificate)
                && certificate["control"]["pre_observation_runtime_execution_open"] == true
                && certificate["control"]["runtime_execution_gaps_before_observation"]
                    .as_array()
                    .is_some_and(|gaps| gaps.iter().any(|gap| gap["capability"] == "calls"))
        }),
        "native truth-test execution remains open even when finally dominates represented exits: {result}"
    );
    assert!(
        rows.iter()
            .all(|certificate| { certificate["control"]["all_local_paths_must"] != "PROVEN" })
    );
}

#[test]
fn implicit_execution_is_not_reported_as_a_call_free_closed_negative() {
    let result = query("    if flag:\n        pass\n    return None", true);
    let rows = certificates(&result);
    assert!(
        rows.iter()
            .any(|certificate| has_real_delivery(certificate)),
        "implicit calls cannot erase the actual argument delivery: {result}"
    );
    assert!(rows.iter().all(|certificate| {
        certificate["negative_certificate"]["status"] != "CLOSED"
            && certificate["negative_certificate"]["consumer_runtime_execution_account_closed"]
                == false
    }));
}

#[test]
fn rebinding_the_formal_does_not_observe_the_delivered_value() {
    let result = query("    data = {\"id\": 9}\n    return data", true);
    let rows = certificates(&result);
    assert!(!rows.is_empty());
    assert!(
        rows.iter()
            .any(|certificate| has_real_delivery(certificate)),
        "rebinding inside the consumer cannot erase the prior native delivery: {result}"
    );
    for certificate in rows {
        assert_ne!(certificate["control"]["normal_return_must"], "PROVEN");
        assert_ne!(certificate["control"]["all_local_paths_must"], "PROVEN");
    }
}

#[test]
fn absent_observations_and_absent_sources_do_not_make_vacuous_must() {
    for result in [
        query("    while True:\n        pass", true),
        query("    return data", false),
    ] {
        for certificate in certificates(&result) {
            assert_ne!(certificate["control"]["normal_return_must"], "PROVEN");
            assert_ne!(certificate["control"]["all_local_paths_must"], "PROVEN");
        }
    }
}
