//! Exercise the public declaration provider on nested short-circuit expressions.
use serde_json::Value;
use std::{env, fs, process::Command};

#[test]
fn rust_boolean_results_keep_declarations_in_a_mixed_workspace() {
    let root = env::temp_dir().join(format!("rqg-bool-{}", std::process::id()));
    fs::create_dir(&root).unwrap();
    fs::write(root.join("entry.py"), "def entry():\n    return 1\n").unwrap();
    fs::write(
        root.join("check.rs"),
        r#"pub fn complete(total: usize, passed: usize, blocked: bool) -> bool {
    total > 0 && passed == total && !blocked
}
pub fn allowed(left: bool, right: bool, veto: bool) -> bool {
    !(left && right) || (!veto && right)
}
"#,
    )
    .unwrap();
    let output = Command::new(env::var_os("RQG_GRAPH_CLI").unwrap())
        .args(["declarations", "--repo"])
        .arg(&root)
        .args(["--format", "json"])
        .output()
        .unwrap();
    fs::remove_dir_all(root).unwrap();
    assert!(output.status.success());
    let doc: Value = serde_json::from_slice(&output.stdout).unwrap();
    assert!(doc["provider_panics"].as_array().unwrap().is_empty());
    assert!(matches!(doc["status"].as_str(), Some("complete" | "partial")));
    for name in ["entry", "complete", "allowed"] {
        assert!(doc["declarations"].as_array().unwrap().iter().any(|item| {
            item["kind"] == "function" && item["name"] == name
        }));
    }
}
