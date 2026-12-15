use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::atomic::{AtomicU64, Ordering};

use serde_json::{Value, json};
use sha2::Digest;

static NEXT_WORKSPACE: AtomicU64 = AtomicU64::new(0);

struct TemporaryWorkspace(PathBuf);

impl TemporaryWorkspace {
    fn new(case_id: &str) -> Self {
        let sequence = NEXT_WORKSPACE.fetch_add(1, Ordering::Relaxed);
        let path = env::temp_dir().join(format!(
            "rqg-graph-contract-evidence-{}-{case_id}-{sequence}",
            std::process::id()
        ));
        fs::create_dir_all(&path).expect("create contract-evidence fixture workspace");
        Self(path)
    }

    fn path(&self) -> &Path {
        &self.0
    }
}

impl Drop for TemporaryWorkspace {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.0).expect("remove contract-evidence fixture workspace");
    }
}

fn cli_path() -> std::ffi::OsString {
    env::var_os("RQG_GRAPH_CLI").expect("RQG_GRAPH_CLI must name the compiled RQG Graph CLI")
}

fn run_cli(arguments: &[&str]) -> Value {
    let output = Command::new(cli_path())
        .args(arguments)
        .output()
        .expect("run RQG Graph CLI");
    assert!(
        output.status.success(),
        "Graph CLI failed: {}\n{}",
        String::from_utf8_lossy(&output.stderr),
        String::from_utf8_lossy(&output.stdout)
    );
    serde_json::from_slice(&output.stdout).expect("Graph CLI returns a JSON document")
}

fn declaration_id(document: &Value, qualified_name: &str) -> String {
    document["declarations"]
        .as_array()
        .expect("native declarations array")
        .iter()
        .find(|row| row["qualified_name"] == qualified_name)
        .and_then(|row| row["declaration_id"].as_str())
        .unwrap_or_else(|| panic!("missing native declaration {qualified_name}"))
        .to_owned()
}

fn run_contract_case(case_id: &str) {
    let fixture_root = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("tests")
        .join("fixtures")
        .join("contract-evidence");
    let oracle_document: Value = serde_json::from_slice(
        &fs::read(fixture_root.join("oracles.json")).expect("read independent C07 Oracles"),
    )
    .expect("parse independent C07 Oracles");
    let case_id_upper = case_id.to_ascii_uppercase();
    let oracle = oracle_document["cases"]
        .as_array()
        .expect("Oracle cases")
        .iter()
        .find(|item| item["case_id"].as_str() == Some(case_id_upper.as_str()))
        .unwrap_or_else(|| panic!("missing independent Oracle {case_id}"));

    let fixture = fixture_root.join(oracle["fixture"].as_str().expect("fixture path"));
    let source = fs::read(&fixture).expect("read source-bound contract fixture");
    let source_sha256 = sha2::Sha256::digest(&source)
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect::<String>();
    assert_eq!(
        source_sha256,
        oracle["source_sha256"]
            .as_str()
            .expect("Oracle source SHA256"),
        "{case_id}: fixture source identity changed"
    );

    let workspace = TemporaryWorkspace::new(case_id);
    let project = workspace.path().join("project");
    fs::create_dir(&project).expect("create analyzed source root");
    fs::write(project.join("sample.py"), &source).expect("copy source-bound contract fixture");
    // Request transport is outside the analyzed tree so creating it cannot
    // change the SourceSnapshot captured by declarations. Fixtures and Oracles
    // remain byte-for-byte unchanged.
    let repository = project.to_str().expect("UTF-8 fixture path");
    let declarations = run_cli(&["declarations", "--repo", repository, "--format", "json"]);
    assert_eq!(declarations["schema"], "rqg.graph.declarations.v1");
    let snapshot_sha256 = declarations["source_snapshot"]["sha256"]
        .as_str()
        .expect("native SourceSnapshot SHA256");
    let schema_id = declaration_id(&declarations, "sample.Payload");
    let consumer_id = declaration_id(
        &declarations,
        oracle["target"].as_str().expect("target qualified name"),
    );

    let consumers = if oracle["boundary"] == "FIELD_READ" {
        vec![json!({
            "schema_symbol_id": schema_id,
            "consumer_symbol_id": consumer_id,
            "path": "sample.py",
            "source_sha256": source_sha256,
            "line": oracle["line"],
            "column": oracle["column"],
            "receiver": "data",
            "field": oracle["field"],
            "observation": "DIRECT_SUBSCRIPT_READ",
        })]
    } else {
        Vec::new()
    };

    let request = json!({
        "schema": "rqg.graph.contract_evidence.request.v1",
        "source_snapshot_sha256": snapshot_sha256,
        "schema_fields": [{
            "schema_symbol_id": schema_id,
            "path": "sample.py",
            "source_sha256": source_sha256,
            "line": 4,
            "field": "id",
            "required": true,
            "type_binding": "BUILTIN",
        }],
        "producers": [{
            "schema_symbol_id": schema_id,
            "producer_symbol_id": "sample.py:6:payload",
            "path": "sample.py",
            "source_sha256": source_sha256,
            "line": 6,
            "declaration_kind": "ANNOTATED_ASSIGNMENT",
        }],
        "consumer_bindings": [{
            "schema_symbol_id": schema_id,
            "consumer_symbol_id": consumer_id,
            "path": "sample.py",
            "source_sha256": source_sha256,
            "line": 8,
            "column": 12,
            "receiver": "data",
            "declared_type": "Payload",
        }],
        "consumers": consumers,
        "domain_coverage": {
            "python_file_count": 1,
            "python_parsed_file_count": 1,
            "complete": true,
            "parse_failures": [],
        },
    });
    let contracts_path = workspace.path().join("contracts.json");
    fs::write(
        &contracts_path,
        serde_json::to_vec_pretty(&request).expect("serialize independent contract input"),
    )
    .expect("write contract request");

    let contracts_path = contracts_path.to_str().expect("UTF-8 contracts path");
    let result = run_cli(&[
        "contract-evidence",
        "--repo",
        repository,
        "--target-id",
        &consumer_id,
        "--file",
        "sample.py",
        "--contracts-json",
        contracts_path,
    ]);
    assert_eq!(result["schema"], "rqg.graph.contract_evidence.v1");
    assert_eq!(result["provider"], "bifrost-native");
    assert!(result["source_snapshot"]["sha256"].is_string());
    assert!(result["provider_run"]["sha256"].is_string());

    let expected_boundary = oracle["boundary"].as_str().expect("Oracle boundary");
    let usage = result["usage_witnesses"]
        .as_array()
        .expect("native usage_witnesses array");
    let witness = usage
        .iter()
        .find(|item| item["boundary"]["kind"] == expected_boundary)
        .unwrap_or_else(|| panic!("{case_id}: missing {expected_boundary} Usage Witness"));
    assert_eq!(witness["producer"], oracle["producer"]);
    assert_eq!(witness["consumer"], oracle["consumer"]);
    assert_eq!(witness["proof"], "SOURCE_BOUND_MAY");
    assert!(
        witness["value_flow"]["steps"]
            .as_array()
            .is_some_and(|steps| !steps.is_empty()),
        "{case_id}: Usage Witness must retain its native ValueFlow path"
    );

    if expected_boundary == "FIELD_READ" {
        assert_eq!(witness["field"], oracle["field"]);
        assert_eq!(witness["boundary"]["path"], "sample.py");
        assert_eq!(witness["boundary"]["source_sha256"], source_sha256);
        assert_eq!(witness["boundary"]["line"], oracle["line"]);
        assert_eq!(witness["boundary"]["column"], oracle["column"]);
    } else {
        assert_eq!(
            witness["boundary"]["parameter"]["name"],
            oracle["parameter"]
        );
        assert_eq!(witness["boundary"]["parameter"]["path"], "sample.py");
        assert_eq!(
            witness["boundary"]["parameter"]["source_sha256"],
            source_sha256
        );
        assert!(
            witness["boundary"]["call_sites"]
                .as_array()
                .is_some_and(|sites| !sites.is_empty())
        );
        assert!(result["effects"].as_array().is_some_and(Vec::is_empty));
    }

    assert!(
        matches!(
            result["coverage"]["usage_observation"].as_str(),
            Some("SOURCE_BOUND_MAY" | "CLOSED_FOR_FIXTURE")
        ),
        "{case_id}: unexpected usage coverage {}",
        result["coverage"]["usage_observation"]
    );
    assert!(usage.iter().all(|item| item["proof"] == "SOURCE_BOUND_MAY"));
    assert!(
        result["effects"]
            .as_array()
            .expect("effects array")
            .iter()
            .all(|effect| effect["execution_certainty"] != "MUST")
    );
    assert!(
        result["coverage"]["container_semantics"] == "UNSUPPORTED_OR_OPEN"
            || result["coverage"]["container_semantics"] == "not_evaluated"
    );
}

#[test]
fn contract_evidence_reports_plain_call_argument_usage_without_queue_semantics() {
    run_contract_case("c07-17");
}

#[test]
fn contract_evidence_reports_field_read_before_an_arbitrary_call() {
    run_contract_case("c07-18");
}
