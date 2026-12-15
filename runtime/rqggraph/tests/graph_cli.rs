use std::env;
use std::fs;
use std::path::PathBuf;
use std::process::Command;
use std::sync::atomic::{AtomicU64, Ordering};

use serde_json::Value;

static NEXT_WORKSPACE: AtomicU64 = AtomicU64::new(0);

struct TemporaryWorkspace(PathBuf);

impl TemporaryWorkspace {
    fn new() -> Self {
        let sequence = NEXT_WORKSPACE.fetch_add(1, Ordering::Relaxed);
        let path = env::temp_dir().join(format!(
            "rqg-graph-declarations-{}-{sequence}",
            std::process::id()
        ));
        fs::create_dir_all(&path).expect("create declarations fixture workspace");
        Self(path)
    }

    fn path(&self) -> &std::path::Path {
        &self.0
    }
}

impl Drop for TemporaryWorkspace {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.0).expect("remove declarations fixture workspace");
    }
}

fn cli_path() -> std::ffi::OsString {
    env::var_os("RQG_GRAPH_CLI").expect("RQG_GRAPH_CLI must name the compiled RQG Graph CLI")
}

#[test]
fn declarations_cli_preserves_native_identity_and_marks_unsupported_files() {
    let workspace = TemporaryWorkspace::new();
    fs::write(
        workspace.path().join("sample.py"),
        "def add(first: int, second: int) -> int:\n    return first + second\n",
    )
    .expect("write Python declaration fixture");
    fs::write(
        workspace.path().join("README.txt"),
        "This file has no Bifrost language provider.\n",
    )
    .expect("write unsupported file fixture");

    let output = Command::new(cli_path())
        .args([
            "declarations",
            "--repo",
            workspace.path().to_str().expect("UTF-8 fixture path"),
            "--format",
            "json",
        ])
        .output()
        .expect("run RQG Graph CLI");
    assert!(
        output.status.success(),
        "CLI failed: {}",
        String::from_utf8_lossy(&output.stderr)
    );

    let document: Value = serde_json::from_slice(&output.stdout).expect("valid JSON document");
    assert_eq!(document["schema"], "rqg.graph.declarations.v1");
    assert_eq!(document["provider"], "bifrost-native");
    assert_eq!(document["provider_version"], "0.15.2");
    assert_eq!(
        document["provider_commit"],
        "75e40e74aae46ba90cc675dd95ee46f57ffab727"
    );
    assert_eq!(document["status"], "partial");
    assert_eq!(document["workspace"]["files_total"], 2);
    assert_eq!(document["workspace"]["files_analyzed"], 1);
    assert_eq!(document["workspace"]["files_unsupported"], 1);
    assert_eq!(document["workspace"]["declarations"], 2);

    let function = document["declarations"]
        .as_array()
        .expect("declarations array")
        .iter()
        .find(|row| row["qualified_name"] == "sample.add")
        .expect("Bifrost function declaration");
    assert_eq!(function["kind"], "function");
    assert_eq!(function["name"], "add");
    assert_eq!(function["signature"], "(first: int, second: int)");
    assert_eq!(function["language"], "python");
    assert_eq!(function["source_path"], "sample.py");
    assert_eq!(function["qualified_name_segments"][0], "sample");
    assert_eq!(function["qualified_name_segments"][1], "add");
    assert!(
        function["declaration_id"]
            .as_str()
            .expect("declaration identity")
            .starts_with("decl:v1:")
    );
    assert_eq!(function["source_range"]["start_byte"], 0);
    assert_eq!(function["source_range"]["end_byte"], 66);
    assert_eq!(function["source_range"]["start_line"], 1);
    assert_eq!(function["source_range"]["end_line"], 2);
    assert_eq!(
        function["source_ranges"]
            .as_array()
            .expect("source ranges")
            .len(),
        1
    );

    let unsupported = document["files"]
        .as_array()
        .expect("files array")
        .iter()
        .find(|row| row["path"] == "README.txt")
        .expect("unsupported file status");
    assert_eq!(unsupported["language"], "none");
    assert_eq!(unsupported["status"], "unsupported");
}

#[test]
fn declarations_cli_rejects_unsupported_output_formats() {
    let workspace = TemporaryWorkspace::new();
    let output = Command::new(cli_path())
        .args([
            "declarations",
            "--repo",
            workspace.path().to_str().expect("UTF-8 fixture path"),
            "--format",
            "yaml",
        ])
        .output()
        .expect("run RQG Graph CLI");
    assert!(!output.status.success());
    assert!(String::from_utf8_lossy(&output.stderr).contains("unsupported format: yaml"));
}

#[test]
fn declarations_cli_reports_persisted_workspace_progress_on_stderr() {
    let workspace = TemporaryWorkspace::new();
    fs::write(
        workspace.path().join("sample.py"),
        "def add(first: int, second: int) -> int:\n    return first + second\n",
    )
    .expect("write Python declaration fixture");

    for arguments in [
        vec!["init", "-q"],
        vec!["config", "user.email", "rqg-test@example.invalid"],
        vec!["config", "user.name", "RQG-Test"],
        vec!["add", "sample.py"],
        vec!["commit", "-qm", "fixture"],
    ] {
        let output = Command::new("git")
            .args(arguments)
            .current_dir(workspace.path())
            .output()
            .expect("run Git fixture command");
        assert!(
            output.status.success(),
            "Git fixture command failed: {}",
            String::from_utf8_lossy(&output.stderr)
        );
    }

    let output = Command::new(cli_path())
        .args([
            "declarations",
            "--repo",
            workspace.path().to_str().expect("UTF-8 fixture path"),
        ])
        .output()
        .expect("run RQG Graph CLI");
    assert!(
        output.status.success(),
        "CLI failed: {}",
        String::from_utf8_lossy(&output.stderr)
    );
    let document: Value = serde_json::from_slice(&output.stdout).expect("valid JSON document");
    assert_eq!(document["workspace"]["declarations"], 2);
    let progress = String::from_utf8_lossy(&output.stderr);
    assert!(progress.contains("[Bifrost] Parse python ["));
    assert!(progress.contains("100% 1/1"));
}

#[test]
fn declarations_cli_returns_native_facts_for_all_supported_languages() {
    let fixture = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("tests")
        .join("fixtures")
        .join("declarations-12lang");
    let output = Command::new(cli_path())
        .args([
            "declarations",
            "--repo",
            fixture.to_str().expect("UTF-8 fixture path"),
        ])
        .output()
        .expect("run RQG Graph CLI");
    assert!(
        output.status.success(),
        "CLI failed: {}",
        String::from_utf8_lossy(&output.stderr)
    );

    let document: Value = serde_json::from_slice(&output.stdout).expect("valid JSON document");
    assert_eq!(document["status"], "complete");
    assert_eq!(document["workspace"]["files_total"], 12);
    assert_eq!(document["workspace"]["files_analyzed"], 12);
    assert_eq!(document["workspace"]["files_partial"], 0);
    assert_eq!(document["workspace"]["files_unsupported"], 0);
    assert_eq!(document["workspace"]["declarations"], 19);

    let expected_languages = [
        "cpp",
        "csharp",
        "go",
        "java",
        "javascript",
        "kotlin",
        "php",
        "python",
        "ruby",
        "rust",
        "scala",
        "typescript",
    ];
    let declarations = document["declarations"]
        .as_array()
        .expect("declarations array");
    let actual_languages = declarations
        .iter()
        .filter(|row| row["kind"] == "function")
        .map(|row| row["language"].as_str().expect("declaration language"))
        .collect::<std::collections::BTreeSet<_>>();
    assert_eq!(actual_languages.len(), expected_languages.len());
    for language in expected_languages {
        assert!(
            actual_languages.contains(language),
            "missing {language} declaration"
        );
    }
    for declaration in declarations {
        assert!(
            declaration["declaration_id"]
                .as_str()
                .unwrap()
                .starts_with("decl:v1:")
        );
        assert!(declaration["qualified_name"].as_str().is_some());
        assert!(declaration["source_path"].as_str().is_some());
        assert!(declaration["source_range"].is_object());
        assert!(!declaration["source_ranges"].as_array().unwrap().is_empty());
    }
}

#[test]
fn references_cli_resolves_native_declaration_id_and_emits_provider_run() {
    let workspace = TemporaryWorkspace::new();
    fs::write(
        workspace.path().join("sample.py"),
        "def add(first: int, second: int) -> int:\n    return first + second\n\ndef use() -> int:\n    return add(1, 2) + add(3, 4)\n",
    )
    .expect("write Python references fixture");

    let declarations = Command::new(cli_path())
        .args([
            "declarations",
            "--repo",
            workspace.path().to_str().expect("UTF-8 fixture path"),
        ])
        .output()
        .expect("run declarations command");
    assert!(declarations.status.success());
    let declaration_document: Value =
        serde_json::from_slice(&declarations.stdout).expect("valid declarations JSON");
    let target = declaration_document["declarations"]
        .as_array()
        .expect("declarations array")
        .iter()
        .find(|row| row["qualified_name"] == "sample.add")
        .expect("target declaration");
    let target_id = target["declaration_id"].as_str().expect("declaration ID");

    let references = Command::new(cli_path())
        .args([
            "references",
            "--repo",
            workspace.path().to_str().expect("UTF-8 fixture path"),
            "--target-id",
            target_id,
            "--file",
            "sample.py",
            "--max-files",
            "100",
            "--max-usages",
            "100",
        ])
        .output()
        .expect("run references command");
    assert!(
        references.status.success(),
        "references failed: {}",
        String::from_utf8_lossy(&references.stderr)
    );

    let document: Value =
        serde_json::from_slice(&references.stdout).expect("valid references JSON");
    assert_eq!(document["schema"], "rqg.graph.references.v1");
    assert_eq!(document["status"], "complete");
    assert_eq!(document["targets"].as_array().unwrap().len(), 1);
    assert_eq!(document["targets"][0]["declaration_id"], target_id);
    assert_eq!(document["result"]["status"], "complete");
    assert_eq!(document["result"]["proof_authority"], "native");
    assert_eq!(document["result"]["proof_authority_certified"], true);
    assert_eq!(document["result"]["hits"].as_array().unwrap().len(), 2);
    assert_eq!(document["result"]["unproven_total"], 0);
    assert_eq!(document["workspace"]["status"], "complete");
    assert_eq!(document["provider_run"]["bifrost_version"], "0.15.2");
    assert_eq!(
        document["provider_run"]["bifrost_commit"],
        "75e40e74aae46ba90cc675dd95ee46f57ffab727"
    );
    assert_eq!(document["provider_run"]["store"]["mode"], "ephemeral");
    assert_eq!(
        document["provider_run"]["termination"]["status"],
        "complete"
    );
    assert_eq!(
        document["provider_run"]["budget"]["limits"]["max_files"],
        100
    );
    assert_eq!(
        document["provider_run"]["budget"]["limits"]["max_usages"],
        100
    );
    assert!(
        document["provider_run"]["sha256"]
            .as_str()
            .expect("ProviderRun digest")
            .len()
            == 64
    );

    for hit in document["result"]["hits"].as_array().unwrap() {
        assert_eq!(hit["usage_kind"], "reference");
        assert_eq!(hit["proof"], "proven");
        assert_eq!(hit["source_path"], "sample.py");
        assert_eq!(hit["source_range"]["start_line"], 5);
        assert_eq!(hit["reference_kind"]["known"][0], "method_call");
        assert_eq!(hit["enclosing"]["qualified_name"], "sample.use");
    }
}

#[test]
fn references_cli_uses_exact_qualified_name_and_marks_unsupported_workspace_coverage() {
    let workspace = TemporaryWorkspace::new();
    fs::write(
        workspace.path().join("sample.py"),
        "def add(first: int, second: int) -> int:\n    return first + second\n\ndef use() -> int:\n    return add(1, 2) + add(3, 4)\n",
    )
    .expect("write Python references fixture");
    fs::write(workspace.path().join("README.txt"), "unsupported file\n")
        .expect("write unsupported file fixture");

    for arguments in [
        vec!["init", "-q"],
        vec!["config", "user.email", "rqg-test@example.invalid"],
        vec!["config", "user.name", "RQG-Test"],
        vec!["add", "sample.py", "README.txt"],
        vec!["commit", "-qm", "fixture"],
    ] {
        let output = Command::new("git")
            .args(arguments)
            .current_dir(workspace.path())
            .output()
            .expect("run Git fixture command");
        assert!(output.status.success());
    }

    let references = Command::new(cli_path())
        .args([
            "references",
            "--repo",
            workspace.path().to_str().expect("UTF-8 fixture path"),
            "--target-fqn",
            "sample.add",
        ])
        .output()
        .expect("run references command");
    assert!(
        references.status.success(),
        "references failed: {}",
        String::from_utf8_lossy(&references.stderr)
    );
    let document: Value =
        serde_json::from_slice(&references.stdout).expect("valid references JSON");
    assert_eq!(document["result"]["status"], "complete");
    assert_eq!(document["result"]["hits"].as_array().unwrap().len(), 2);
    assert_eq!(document["status"], "partial");
    assert_eq!(document["workspace"]["files_analyzed"], 1);
    assert_eq!(document["workspace"]["files_unsupported"], 1);
    assert_eq!(document["workspace"]["status"], "partial");
    assert_eq!(document["provider_run"]["store"]["mode"], "persistent");
    assert_eq!(document["provider_run"]["termination"]["status"], "partial");
}

#[test]
fn references_cli_rejects_unbounded_declaration_ids_and_zero_budgets() {
    let workspace = TemporaryWorkspace::new();
    let missing_file = Command::new(cli_path())
        .args([
            "references",
            "--repo",
            workspace.path().to_str().expect("UTF-8 fixture path"),
            "--target-id",
            "decl:v1:invalid",
        ])
        .output()
        .expect("run invalid references command");
    assert!(!missing_file.status.success());
    assert!(String::from_utf8_lossy(&missing_file.stderr).contains("--target-id requires --file"));

    let zero_budget = Command::new(cli_path())
        .args([
            "references",
            "--repo",
            workspace.path().to_str().expect("UTF-8 fixture path"),
            "--target-fqn",
            "sample.add",
            "--max-files",
            "0",
        ])
        .output()
        .expect("run invalid budget command");
    assert!(!zero_budget.status.success());
    assert!(
        String::from_utf8_lossy(&zero_budget.stderr)
            .contains("--max-files must be greater than zero")
    );
}

#[test]
fn imports_cli_preserves_native_imports_and_marks_unclassified_targets_unknown() {
    let workspace = TemporaryWorkspace::new();
    fs::write(
        workspace.path().join("main.py"),
        "from local_mod import local_func\nimport json\nimport missing_package_xyz\n\ndef use():\n    return local_func()\n",
    )
    .expect("write importing Python fixture");
    fs::write(
        workspace.path().join("local_mod.py"),
        "def local_func() -> int:\n    return 7\n",
    )
    .expect("write local import target");

    let output = Command::new(cli_path())
        .args([
            "imports",
            "--repo",
            workspace.path().to_str().expect("UTF-8 fixture path"),
            "--file",
            "main.py",
        ])
        .output()
        .expect("run imports command");
    assert!(
        output.status.success(),
        "imports failed: {}",
        String::from_utf8_lossy(&output.stderr)
    );

    let document: Value = serde_json::from_slice(&output.stdout).expect("valid imports JSON");
    assert_eq!(document["schema"], "rqg.graph.imports.v1");
    assert_eq!(document["status"], "partial");
    assert_eq!(document["workspace"]["files_queried"], 1);
    assert_eq!(document["workspace"]["imports"], 3);
    assert_eq!(document["workspace"]["imports_local"], 1);
    assert_eq!(
        document["workspace"]["imports_external_or_unresolved_unknown"],
        2
    );
    assert_eq!(document["source_snapshot"]["root_kind"], "directory");
    assert_eq!(document["provider_run"]["bifrost_version"], "0.15.2");
    assert_eq!(document["provider_run"]["termination"]["status"], "partial");

    let imports = document["imports"].as_array().expect("imports array");
    let local = imports
        .iter()
        .find(|row| row["statement"].as_str().unwrap().contains("local_mod"))
        .expect("local import row");
    assert_eq!(local["resolution"]["status"], "local");
    assert_eq!(local["resolution"]["certainty"], "proven");
    assert_eq!(local["resolution"]["target_files"][0], "local_mod.py");
    assert_eq!(local["source_anchor"]["line"], 1);
    assert_eq!(local["source_sha256"].as_str().unwrap().len(), 64);
    assert_eq!(local["path"]["segments"][0], "local_mod");

    for module in ["json", "missing_package_xyz"] {
        let row = imports
            .iter()
            .find(|row| row["statement"].as_str().unwrap().contains(module))
            .expect("non-workspace import row");
        assert_eq!(row["resolution"]["status"], "not_resolved_to_workspace");
        assert_eq!(row["resolution"]["classification"], "unknown");
        assert_eq!(row["resolution"]["certainty"], "unknown");
        assert!(
            row["resolution"]["diagnostic"]
                .as_str()
                .unwrap()
                .contains("does not distinguish external dependencies")
        );
    }
}

#[test]
fn imports_cli_rejects_reference_only_selectors() {
    let workspace = TemporaryWorkspace::new();
    let output = Command::new(cli_path())
        .args([
            "imports",
            "--repo",
            workspace.path().to_str().expect("UTF-8 fixture path"),
            "--target-fqn",
            "sample.add",
        ])
        .output()
        .expect("run invalid imports command");
    assert!(!output.status.success());
    assert!(
        String::from_utf8_lossy(&output.stderr)
            .contains("references selectors and budgets are valid only for the references command")
    );
}

#[test]
fn imports_cli_keeps_twelve_language_provider_coverage_and_php_raw_facts() {
    let workspace = TemporaryWorkspace::new();
    let fixture = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("tests")
        .join("fixtures")
        .join("declarations-12lang");
    let import_prefixes = [
        ("Sample.cs", "using System;\n"),
        ("Sample.java", "import java.util.List;\n"),
        ("Sample.kt", "import kotlin.collections.List\n"),
        ("Sample.scala", "import scala.collection.mutable\n"),
        ("sample.cpp", "#include <vector>\n"),
        ("sample.go", "import \"fmt\"\n"),
        ("sample.js", "import { readFile } from \"node:fs\";\n"),
        ("sample.py", "import json\n"),
        ("sample.rb", "require \"json\"\n"),
        ("sample.rs", "use std::collections::HashMap;\n"),
        ("sample.ts", "import type { PathLike } from \"node:fs\";\n"),
    ];
    for (name, prefix) in import_prefixes {
        let source = fs::read_to_string(fixture.join(name)).expect("read language fixture");
        fs::write(workspace.path().join(name), format!("{prefix}{source}"))
            .expect("write language import fixture");
    }
    let php_source = fs::read_to_string(fixture.join("sample.php")).expect("read PHP fixture");
    fs::write(
        workspace.path().join("sample.php"),
        php_source.replacen("<?php\n", "<?php\nuse DateTime;\n", 1),
    )
    .expect("write PHP import fixture");

    let output = Command::new(cli_path())
        .args([
            "imports",
            "--repo",
            workspace.path().to_str().expect("UTF-8 fixture path"),
        ])
        .output()
        .expect("run twelve-language imports command");
    assert!(
        output.status.success(),
        "imports failed: {}",
        String::from_utf8_lossy(&output.stderr)
    );

    let document: Value = serde_json::from_slice(&output.stdout).expect("valid imports JSON");
    assert_eq!(document["status"], "partial");
    assert_eq!(document["workspace"]["files_total"], 12);
    assert_eq!(document["workspace"]["files_analyzed"], 12);
    assert_eq!(document["workspace"]["files_partial"], 0);
    assert_eq!(document["workspace"]["files_imports_partial"], 12);
    assert_eq!(document["workspace"]["files_unsupported"], 0);
    assert_eq!(document["workspace"]["imports"], 12);
    assert_eq!(document["workspace"]["imports_structured"], 11);
    assert_eq!(document["workspace"]["imports_raw_statements"], 1);
    assert_eq!(document["workspace"]["imports_resolution_unsupported"], 3);
    assert_eq!(
        document["workspace"]["imports_external_or_unresolved_unknown"],
        9
    );

    let imports = document["imports"].as_array().expect("imports array");
    let languages = imports
        .iter()
        .map(|row| row["language"].as_str().expect("language"))
        .collect::<std::collections::BTreeSet<_>>();
    assert_eq!(languages.len(), 12);
    let php = imports
        .iter()
        .find(|row| row["language"] == "php")
        .expect("PHP raw import statement");
    assert_eq!(php["fact_source"], "bifrost_import_statements");
    assert_eq!(php["structured"], false);
    assert_eq!(php["source_anchor"]["status"], "unique_exact_text_match");
    assert_eq!(php["source_anchor"]["position"]["line"], 2);

    for language in ["kotlin", "scala"] {
        let row = imports
            .iter()
            .find(|row| row["language"] == language)
            .expect("language import row");
        assert_eq!(row["resolution"]["status"], "unsupported");
        assert_eq!(row["resolution"]["classification"], "unsupported");
    }
}

#[test]
fn exports_cli_preserves_export_forms_source_identity_and_local_bindings() {
    let workspace = TemporaryWorkspace::new();
    fs::create_dir_all(workspace.path().join("src")).expect("create source directory");
    fs::write(
        workspace.path().join("src/index.ts"),
        "export const answer = 42;\nexport function add(a: number, b: number): number { return a + b; }\nexport default function main(): void {}\n",
    )
    .expect("write ES module fixture");
    fs::write(
        workspace.path().join("src/cjs.js"),
        "module.exports = { answer: 42, greet: function () { return \"hi\"; } };\n",
    )
    .expect("write CommonJS fixture");
    fs::write(
        workspace.path().join("src/api.py"),
        "__all__ = [\"public_fn\", \"missing_name\"]\ndef public_fn() -> int:\n    return 1\n",
    )
    .expect("write Python export fixture");

    let output = Command::new(cli_path())
        .args([
            "exports",
            "--repo",
            workspace.path().to_str().expect("UTF-8 fixture path"),
        ])
        .output()
        .expect("run exports command");
    assert!(
        output.status.success(),
        "exports failed: {}",
        String::from_utf8_lossy(&output.stderr)
    );

    let document: Value = serde_json::from_slice(&output.stdout).expect("valid exports JSON");
    assert_eq!(document["schema"], "rqg.graph.exports.v1");
    assert_eq!(document["status"], "complete");
    assert_eq!(document["workspace"]["files_total"], 3);
    assert_eq!(document["workspace"]["files_analyzed"], 3);
    assert_eq!(document["workspace"]["files_partial"], 0);
    assert_eq!(document["workspace"]["files_unsupported"], 0);
    assert_eq!(document["workspace"]["exports"], 8);
    assert_eq!(document["workspace"]["exports_with_native_target"], 2);
    assert_eq!(document["workspace"]["exports_python_all"], 2);
    assert_eq!(
        document["provider_run"]["termination"]["status"],
        "complete"
    );

    let exports = document["exports"].as_array().expect("exports array");
    let named = exports
        .iter()
        .find(|row| row["source_path"] == "src/index.ts" && row["exported_name"] == "answer")
        .expect("named export row");
    assert_eq!(named["form"], "named");
    assert_eq!(named["target"], Value::Null);
    assert_eq!(named["target_status"], "not_materialized_by_provider");
    assert_eq!(named["source_fact"]["range"]["start_byte"], 0);
    assert_eq!(named["content_identity"].as_str().unwrap().len(), 64);
    assert_eq!(named["source_sha256"].as_str().unwrap().len(), 64);

    let cjs_member = exports
        .iter()
        .find(|row| row["form"] == "common_js_member" && row["exported_name"] == "answer")
        .expect("CommonJS member export");
    assert_eq!(cjs_member["target_status"], "native_target");
    assert!(
        cjs_member["target"]["declaration_id"]
            .as_str()
            .unwrap()
            .starts_with("decl:v1:")
    );
    assert_eq!(cjs_member["target"]["source_path"], "src/cjs.js");

    let python_defined = exports
        .iter()
        .find(|row| row["form"] == "python_all" && row["exported_name"] == "public_fn")
        .expect("Python defined export");
    assert_eq!(python_defined["local_definition"]["status"], "defined");
    assert_eq!(
        python_defined["local_definition"]["binding"]["kind"],
        "function"
    );
    let python_undefined = exports
        .iter()
        .find(|row| row["form"] == "python_all" && row["exported_name"] == "missing_name")
        .expect("Python undefined export");
    assert_eq!(python_undefined["local_definition"]["status"], "undefined");

    let filtered = Command::new(cli_path())
        .args([
            "exports",
            "--repo",
            workspace.path().to_str().expect("UTF-8 fixture path"),
            "--file",
            "src/index.ts",
        ])
        .output()
        .expect("run file-scoped exports command");
    assert!(filtered.status.success());
    let filtered: Value = serde_json::from_slice(&filtered.stdout).expect("valid filtered JSON");
    assert_eq!(filtered["workspace"]["files_queried"], 1);
    assert_eq!(filtered["workspace"]["exports"], 3);
    assert_eq!(filtered["files"][0]["path"], "src/index.ts");
}

#[test]
fn exports_cli_reports_per_language_axis_coverage_without_empty_success() {
    let workspace = TemporaryWorkspace::new();
    let fixture = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("tests")
        .join("fixtures")
        .join("declarations-12lang");
    for entry in fs::read_dir(&fixture).expect("read twelve-language fixture") {
        let entry = entry.expect("fixture entry");
        if entry.file_type().expect("fixture file type").is_file() {
            fs::copy(entry.path(), workspace.path().join(entry.file_name()))
                .expect("copy language fixture");
        }
    }
    let python = workspace.path().join("sample.py");
    let source = fs::read_to_string(&python).expect("read Python fixture");
    fs::write(
        python,
        format!(
            "__all__ = [\"public_fn\", \"missing_name\"]\ndef public_fn():\n    return 1\n{source}"
        ),
    )
    .expect("add Python export surface");

    let output = Command::new(cli_path())
        .args([
            "exports",
            "--repo",
            workspace.path().to_str().expect("UTF-8 fixture path"),
        ])
        .output()
        .expect("run twelve-language exports command");
    assert!(
        output.status.success(),
        "exports failed: {}",
        String::from_utf8_lossy(&output.stderr)
    );

    let document: Value = serde_json::from_slice(&output.stdout).expect("valid exports JSON");
    assert_eq!(document["status"], "partial");
    assert_eq!(document["workspace"]["files_total"], 12);
    assert_eq!(document["workspace"]["files_analyzed"], 12);
    assert_eq!(document["workspace"]["files_partial"], 9);
    assert_eq!(document["workspace"]["files_unsupported"], 0);
    assert_eq!(
        document["workspace"]["files_without_complete_export_surface"],
        9
    );
    assert_eq!(document["workspace"]["exports"], 4);
    assert_eq!(document["workspace"]["exports_python_all"], 2);
    assert_eq!(document["workspace"]["provider_panics"], 0);

    let csharp = document["files"]
        .as_array()
        .unwrap()
        .iter()
        .find(|row| row["path"] == "Sample.cs")
        .expect("C# coverage row");
    assert_eq!(csharp["status"], "partial");
    assert!(
        csharp["completeness"]["unsupported_axes"]
            .as_array()
            .unwrap()
            .iter()
            .any(|axis| axis == "exports")
    );
    let javascript = document["files"]
        .as_array()
        .unwrap()
        .iter()
        .find(|row| row["path"] == "sample.js")
        .expect("JavaScript coverage row");
    assert_eq!(javascript["status"], "complete");
    assert_eq!(javascript["completeness"]["exports_complete"], true);
}

#[test]
fn exports_cli_rejects_reference_only_selectors() {
    let workspace = TemporaryWorkspace::new();
    let output = Command::new(cli_path())
        .args([
            "exports",
            "--repo",
            workspace.path().to_str().expect("UTF-8 fixture path"),
            "--target-fqn",
            "sample.add",
        ])
        .output()
        .expect("run invalid exports command");
    assert!(!output.status.success());
    assert!(
        String::from_utf8_lossy(&output.stderr)
            .contains("references selectors and budgets are valid only for the references command")
    );
}

#[test]
fn calls_cli_reports_call_sites_in_both_directions_without_upgrading_unknown_inventory() {
    let workspace = TemporaryWorkspace::new();
    fs::write(
        workspace.path().join("sample.py"),
        "def callee(value: int) -> int:\n    return value + 1\n\ndef caller(value: int) -> int:\n    return callee(value)\n",
    )
    .expect("write call relation fixture");
    let repository = workspace.path().to_str().expect("UTF-8 fixture path");

    let outgoing = Command::new(cli_path())
        .args([
            "calls",
            "--repo",
            repository,
            "--direction",
            "outgoing",
            "--target-fqn",
            "sample.caller",
            "--format",
            "json",
        ])
        .output()
        .expect("run outgoing calls query");
    assert!(
        outgoing.status.success(),
        "outgoing calls failed: {}",
        String::from_utf8_lossy(&outgoing.stderr)
    );
    let outgoing: Value = serde_json::from_slice(&outgoing.stdout).expect("valid outgoing JSON");
    assert_eq!(outgoing["schema"], "rqg.graph.calls.v1");
    assert_eq!(outgoing["status"], "complete");
    assert_eq!(outgoing["direction"], "outgoing");
    assert_eq!(outgoing["workspace_calls"]["call_sites"], 1);
    assert_eq!(outgoing["workspace_calls"]["proven"], 1);
    let outgoing_call = &outgoing["calls"][0];
    assert_eq!(outgoing_call["caller"]["qualified_name"], "sample.caller");
    assert_eq!(outgoing_call["callee"]["qualified_name"], "sample.callee");
    assert_eq!(outgoing_call["proof"], "proven");
    assert_eq!(outgoing_call["call_kind"], "function");
    assert_eq!(outgoing_call["call_range"]["start_line"], 5);
    assert_eq!(outgoing_call["source_path"], "sample.py");
    assert_eq!(outgoing_call["source_sha256"].as_str().unwrap().len(), 64);
    assert_eq!(
        outgoing["provider_run"]["termination"]["status"],
        "complete"
    );

    let incoming = Command::new(cli_path())
        .args([
            "calls",
            "--repo",
            repository,
            "--direction",
            "incoming",
            "--target-fqn",
            "sample.callee",
            "--format",
            "json",
        ])
        .output()
        .expect("run incoming calls query");
    assert!(
        incoming.status.success(),
        "incoming calls failed: {}",
        String::from_utf8_lossy(&incoming.stderr)
    );
    let incoming: Value = serde_json::from_slice(&incoming.stdout).expect("valid incoming JSON");
    assert_eq!(incoming["schema"], "rqg.graph.calls.v1");
    assert_eq!(incoming["direction"], "incoming");
    assert_eq!(incoming["workspace_calls"]["call_sites"], 1);
    assert_eq!(
        incoming["calls"][0]["caller"]["qualified_name"],
        "sample.caller"
    );
    assert_eq!(
        incoming["calls"][0]["callee"]["qualified_name"],
        "sample.callee"
    );
    assert_eq!(incoming["calls"][0]["proof"], "proven");
    assert_eq!(incoming["query"]["caller_inventory"]["unknown"], 1);
    assert_eq!(incoming["status"], "partial");
    assert_eq!(incoming["provider_run"]["termination"]["status"], "partial");
}

#[test]
fn calls_cli_rejects_missing_direction_and_invalid_limits() {
    let workspace = TemporaryWorkspace::new();
    let repository = workspace.path().to_str().expect("UTF-8 fixture path");
    let missing_direction = Command::new(cli_path())
        .args([
            "calls",
            "--repo",
            repository,
            "--target-fqn",
            "sample.caller",
        ])
        .output()
        .expect("run invalid calls query");
    assert!(!missing_direction.status.success());
    assert!(
        String::from_utf8_lossy(&missing_direction.stderr).contains("calls requires --direction")
    );

    let invalid_limit = Command::new(cli_path())
        .args([
            "calls",
            "--repo",
            repository,
            "--direction",
            "outgoing",
            "--target-fqn",
            "sample.caller",
            "--max-sites",
            "0",
        ])
        .output()
        .expect("run calls query with invalid limit");
    assert!(!invalid_limit.status.success());
    assert!(
        String::from_utf8_lossy(&invalid_limit.stderr)
            .contains("--max-sites must be greater than zero")
    );
}

#[test]
fn inheritance_cli_preserves_type_hierarchy_and_method_family_relations() {
    let workspace = TemporaryWorkspace::new();
    fs::write(
        workspace.path().join("Types.java"),
        "class Base {\n    void run() {}\n}\n\nclass Child extends Base {\n    @Override\n    void run() {}\n}\n",
    )
    .expect("write Java hierarchy fixture");
    let repository = workspace.path().to_str().expect("UTF-8 fixture path");

    for (direction, target, expected_edge) in [
        ("ancestors", "Child", "Base"),
        ("descendants", "Base", "Child"),
    ] {
        let output = Command::new(cli_path())
            .args([
                "inheritance",
                "--repo",
                repository,
                "--direction",
                direction,
                "--target-fqn",
                target,
                "--format",
                "json",
            ])
            .output()
            .expect("run type hierarchy query");
        assert!(
            output.status.success(),
            "{direction} query failed: {}",
            String::from_utf8_lossy(&output.stderr)
        );
        let document: Value = serde_json::from_slice(&output.stdout).expect("valid hierarchy JSON");
        assert_eq!(document["schema"], "rqg.graph.inheritance.v1");
        assert_eq!(document["status"], "complete");
        assert_eq!(document["targets"][0]["status"], "complete");
        assert_eq!(
            document["targets"][0]["result"]["edges"][0]["qualified_name"],
            expected_edge
        );
        assert_eq!(
            document["targets"][0]["result"]["open"]
                .as_array()
                .unwrap()
                .len(),
            0
        );
        assert_eq!(
            document["provider_run"]["termination"]["status"],
            "complete"
        );
    }

    let family = Command::new(cli_path())
        .args([
            "inheritance",
            "--repo",
            repository,
            "--direction",
            "member-family",
            "--target-fqn",
            "Child.run",
            "--format",
            "json",
        ])
        .output()
        .expect("run member-family query");
    assert!(
        family.status.success(),
        "member-family query failed: {}",
        String::from_utf8_lossy(&family.stderr)
    );
    let family: Value = serde_json::from_slice(&family.stdout).expect("valid member-family JSON");
    assert_eq!(family["status"], "complete");
    assert_eq!(family["targets"][0]["result"]["outcome"], "proven");
    assert_eq!(
        family["targets"][0]["result"]["capability"],
        "parameter_type_spellings"
    );
    assert_eq!(
        family["targets"][0]["result"]["edges"][0]["relation"],
        "overrides"
    );
    assert_eq!(
        family["targets"][0]["result"]["edges"][0]["target"]["qualified_name"],
        "Base.run"
    );
    assert_eq!(
        family["targets"][0]["result"]["edges"][0]["structurally_unique"],
        true
    );
}

#[test]
fn inheritance_cli_keeps_unsupported_member_family_explicit() {
    let workspace = TemporaryWorkspace::new();
    fs::write(
        workspace.path().join("sample.py"),
        "def run():\n    return 1\n",
    )
    .expect("write Python member fixture");
    let output = Command::new(cli_path())
        .args([
            "inheritance",
            "--repo",
            workspace.path().to_str().expect("UTF-8 fixture path"),
            "--direction",
            "member-family",
            "--target-fqn",
            "sample.run",
            "--format",
            "json",
        ])
        .output()
        .expect("run unsupported member-family query");
    assert!(
        output.status.success(),
        "unsupported query must return an explicit result: {}",
        String::from_utf8_lossy(&output.stderr)
    );
    let document: Value = serde_json::from_slice(&output.stdout).expect("valid unsupported JSON");
    assert_eq!(document["status"], "unsupported");
    assert_eq!(document["targets"][0]["status"], "unsupported");
    assert_eq!(document["targets"][0]["result"]["status"], "unsupported");
    assert_eq!(document["provider_run"]["termination"]["status"], "partial");
}

#[test]
fn session_reuses_native_workspace_and_rejects_stale_source_snapshot() {
    use std::io::{BufRead, BufReader, Write};
    use std::process::Stdio;

    let workspace = TemporaryWorkspace::new();
    let source = workspace.path().join("session.py");
    fs::write(&source, "def value():\n    return 1\n").expect("source fixture");

    let one_shot = Command::new(cli_path())
        .args(["declarations", "--repo", workspace.path().to_str().unwrap()])
        .output()
        .expect("one-shot declarations");
    assert!(one_shot.status.success());
    let expected: Value = serde_json::from_slice(&one_shot.stdout).expect("one-shot JSON");

    let mut child = Command::new(cli_path())
        .args(["session", "--repo", workspace.path().to_str().unwrap()])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .expect("Graph session");
    let mut stdin = child.stdin.take().expect("session stdin");
    let mut stdout = BufReader::new(child.stdout.take().expect("session stdout"));

    for request_id in [1, 2] {
        writeln!(stdin, "{{\"id\":{request_id},\"argv\":[\"declarations\"]}}").expect("send query");
        stdin.flush().expect("flush request");
        let mut response = String::new();
        stdout.read_line(&mut response).expect("read response");
        let document: Value = serde_json::from_str(&response).expect("session JSON");
        assert_eq!(document["schema"], "rqg.graph.session.v1");
        assert_eq!(document["id"], request_id);
        assert_eq!(document["result"], expected);
    }

    // Same-length source mutation must invalidate the persisted analyzer.
    fs::write(&source, "def value():\n    return 2\n").expect("mutate fixture");
    writeln!(stdin, "{{\"id\":3,\"argv\":[\"declarations\"]}}").expect("request after mutation");
    stdin.flush().expect("flush request");
    let mut response = String::new();
    stdout.read_line(&mut response).expect("read invalidation");
    let document: Value = serde_json::from_str(&response).expect("invalidation JSON");
    assert!(
        document["error"]
            .as_str()
            .unwrap_or("")
            .contains("source snapshot changed")
    );
    assert!(document.get("result").is_none());
    drop(stdin);
    assert!(child.wait().expect("session natural exit").success());
}

#[test]
fn flow_state_cli_projects_native_property_events_and_keeps_open_axes_partial() {
    let workspace = TemporaryWorkspace::new();
    fs::write(
        workspace.path().join("sample.py"),
        "class Record:\n    def __init__(self, value):\n        self.value = value\n    def update(self, value):\n        self.value = value\n    def get(self):\n        return self.value\n",
    )
    .expect("write Python property-flow fixture");

    let output = Command::new(cli_path())
        .args([
            "flow-state",
            "--repo",
            workspace.path().to_str().expect("UTF-8 fixture path"),
            "--file",
            "sample.py",
        ])
        .output()
        .expect("run flow-state command");
    assert!(
        output.status.success(),
        "flow-state failed: {}",
        String::from_utf8_lossy(&output.stderr)
    );
    let document: Value = serde_json::from_slice(&output.stdout).expect("valid flow-state JSON");
    assert_eq!(document["schema"], "rqg.graph.flow_state.v1");
    assert_eq!(document["provider"], "bifrost-native-flow-state");
    assert_eq!(document["query"]["scope"], "single_file");
    assert_eq!(document["query"]["file"], "sample.py");
    assert_eq!(document["query"]["parse_completeness"], "complete");
    assert_eq!(document["query"]["property_events"], 3);
    assert_eq!(document["status"], "partial");
    assert_eq!(document["provider_run"]["termination"]["status"], "partial");
    assert_eq!(document["provider_run"]["store"]["mode"], "ephemeral");
    assert_eq!(
        document["source_snapshot"]["sha256"]
            .as_str()
            .unwrap()
            .len(),
        64
    );

    let procedures = document["procedures"].as_array().expect("procedure rows");
    let mut observed = std::collections::BTreeSet::new();
    for procedure in procedures {
        assert_eq!(procedure["axes"]["property_events"], true);
        assert_eq!(procedure["axes"]["property_reaching_relation"], false);
        assert_eq!(procedure["axes"]["property_dominance_relation"], false);
        for event in procedure["property_events"]
            .as_array()
            .expect("property events")
        {
            assert_eq!(event["member"], "value");
            assert_eq!(event["source_path"], "sample.py");
            assert_eq!(
                event["source_sha256"],
                "5a2702f3e766cf9ec5fa2e94173900d1c7ffae2ab58109bccf815c50cf6f4d06"
            );
            assert!(event["base_value_id"].is_number());
            assert!(event["point_id"].is_string());
            observed.insert((
                event["event_class"].as_str().unwrap().to_owned(),
                event["source_range"]["start_line"].as_u64().unwrap(),
            ));
        }
        assert!(procedure["incomplete_reasons"].is_array());
    }
    assert_eq!(
        observed,
        [
            ("establish".to_owned(), 3),
            ("establish".to_owned(), 5),
            ("read".to_owned(), 7),
        ]
        .into_iter()
        .collect()
    );
}

#[test]
fn flow_state_cli_marks_unsupported_file_without_claiming_empty_complete() {
    let workspace = TemporaryWorkspace::new();
    fs::write(workspace.path().join("README.txt"), "not a source file\n")
        .expect("write unsupported flow-state fixture");

    let output = Command::new(cli_path())
        .args([
            "flow-state",
            "--repo",
            workspace.path().to_str().expect("UTF-8 fixture path"),
            "--file",
            "README.txt",
        ])
        .output()
        .expect("run unsupported flow-state command");
    assert!(
        output.status.success(),
        "flow-state failed: {}",
        String::from_utf8_lossy(&output.stderr)
    );
    let document: Value = serde_json::from_slice(&output.stdout).expect("valid flow-state JSON");
    assert_eq!(document["status"], "unsupported");
    assert_eq!(document["query"]["parse_completeness"], "unsupported");
    assert_eq!(document["query"]["procedures"], 0);
    assert_eq!(document["query"]["property_events"], 0);
    assert_eq!(document["provider_run"]["termination"]["status"], "partial");
    assert!(!document["diagnostics"].as_array().unwrap().is_empty());
}

#[test]
fn flow_state_cli_proves_allocation_rooted_local_alias_chain() {
    let workspace = TemporaryWorkspace::new();
    fs::write(
        workspace.path().join("sample.py"),
        "class Box:\n    def __init__(self):\n        self.value = 1\n\ndef alias_chain():\n    root = Box()\n    second = root\n    third = second\n    return third.value\n\ndef independent():\n    other = Box()\n    return other.value\n",
    )
    .expect("write allocation alias fixture");

    let output = Command::new(cli_path())
        .args([
            "flow-state",
            "--repo",
            workspace.path().to_str().expect("UTF-8 fixture path"),
            "--file",
            "sample.py",
        ])
        .output()
        .expect("run allocation alias query");
    assert!(
        output.status.success(),
        "flow-state failed: {}",
        String::from_utf8_lossy(&output.stderr)
    );
    let document: Value = serde_json::from_slice(&output.stdout).expect("valid flow-state JSON");
    let procedures = document["procedures"].as_array().expect("procedure rows");
    let alias_chain = procedures
        .iter()
        .find(|procedure| {
            procedure["object_identities"]
                .as_array()
                .is_some_and(|identities| {
                    identities.iter().any(|row| {
                        row["aliases"]
                            .as_array()
                            .is_some_and(|aliases| aliases.len() >= 3)
                    })
                })
        })
        .expect("allocation with two exact local aliases");
    let identity = alias_chain["object_identities"]
        .as_array()
        .expect("object identity rows")
        .iter()
        .find(|row| {
            row["aliases"]
                .as_array()
                .is_some_and(|aliases| aliases.len() >= 3)
        })
        .expect("three-binding alias closure");
    assert_eq!(identity["identity_status"], "proven");
    assert_eq!(identity["proof_open"], false);
    assert_eq!(identity["root_establishments"].as_array().unwrap().len(), 1);
    assert_eq!(identity["aliases"].as_array().unwrap().len(), 3);
    assert!(identity["source_sha256"].as_str().unwrap().len() == 64);
    assert!(
        identity["property_uses"]
            .as_array()
            .is_some_and(|uses| uses.iter().any(|row| row["member"] == "value"))
    );
    assert!(
        identity["read_identity_witnesses"]
            .as_array()
            .is_some_and(|rows| {
                !rows.is_empty() && rows.iter().all(|row| row["identity_closed"] == true)
            })
    );

    let independent = procedures
        .iter()
        .find(|procedure| {
            procedure["object_identities"]
                .as_array()
                .is_some_and(|identities| {
                    identities.iter().any(|row| {
                        row["aliases"]
                            .as_array()
                            .is_some_and(|aliases| aliases.len() == 1)
                    })
                })
        })
        .expect("independent allocation remains separate");
    assert!(
        independent["object_identities"]
            .as_array()
            .unwrap()
            .iter()
            .any(|row| row["aliases"]
                .as_array()
                .is_some_and(|aliases| aliases.len() == 1))
    );
}

#[test]
fn flow_state_cli_projects_property_reaching_and_dominance_path_proofs() {
    let workspace = TemporaryWorkspace::new();
    fs::write(
        workspace.path().join("sample.py"),
        "class Box:\n    pass\n\ndef straight():\n    box = Box()\n    box.value = 1\n    return box.value\n\ndef branch(flag):\n    box = Box()\n    if flag:\n        box.value = 1\n    else:\n        box.value = 2\n    return box.value\n\ndef conditional_overwrite(flag):\n    box = Box()\n    box.value = 1\n    if flag:\n        box.value = 2\n    return box.value\n\ndef conditional_first_write(flag):\n    box = Box()\n    if flag:\n        box.value = 1\n    return box.value\n",
    )
    .expect("write property path fixture");

    let output = Command::new(cli_path())
        .args([
            "flow-state",
            "--repo",
            workspace.path().to_str().expect("UTF-8 fixture path"),
            "--file",
            "sample.py",
        ])
        .output()
        .expect("run property path query");
    assert!(
        output.status.success(),
        "flow-state failed: {}",
        String::from_utf8_lossy(&output.stderr)
    );
    let document: Value = serde_json::from_slice(&output.stdout).expect("valid flow-state JSON");
    assert_eq!(document["schema"], "rqg.graph.flow_state.v1");
    assert_eq!(document["status"], "partial");

    let procedures = document["procedures"].as_array().expect("procedure rows");
    let proofs = procedures
        .iter()
        .flat_map(|procedure| {
            procedure["property_path_proofs"]
                .as_array()
                .expect("property path proof rows")
        })
        .collect::<Vec<_>>();
    assert_eq!(document["query"]["property_path_proofs"], proofs.len());
    assert!(proofs.len() >= 8);

    let proofs_for_read = |line: u64| {
        proofs
            .iter()
            .copied()
            .filter(|proof| proof["target_event"]["source_range"]["start_line"] == line)
            .collect::<Vec<_>>()
    };

    let straight = proofs_for_read(7);
    assert!(
        straight
            .iter()
            .any(|proof| { proof["relation"] == "reaching" && proof["certainty"] == "may" })
    );
    assert!(
        straight
            .iter()
            .any(|proof| { proof["relation"] == "dominates" && proof["certainty"] == "exact" })
    );

    let branch = proofs_for_read(15);
    assert_eq!(
        branch
            .iter()
            .filter(|proof| proof["relation"] == "reaching")
            .count(),
        2
    );
    assert!(!branch.iter().any(|proof| proof["relation"] == "dominates"));

    let conditional_overwrite = proofs_for_read(22);
    assert_eq!(
        conditional_overwrite
            .iter()
            .filter(|proof| proof["relation"] == "reaching")
            .count(),
        2
    );
    assert!(
        conditional_overwrite
            .iter()
            .any(|proof| { proof["relation"] == "dominates" && proof["certainty"] == "exact" })
    );

    let conditional_first_write = proofs_for_read(28);
    assert!(
        conditional_first_write
            .iter()
            .any(|proof| { proof["relation"] == "reaching" && proof["certainty"] == "may" })
    );
    assert!(
        !conditional_first_write
            .iter()
            .any(|proof| proof["relation"] == "dominates")
    );

    for procedure in procedures {
        let events = procedure["property_events"]
            .as_array()
            .expect("property event rows");
        for proof in procedure["property_path_proofs"]
            .as_array()
            .expect("property path proof rows")
        {
            assert_eq!(proof["generation"], procedure["generation"]);
            let source_event = events
                .iter()
                .find(|event| event["event"] == proof["source_event"]["event"])
                .expect("proof source joins to a property event");
            let target_event = events
                .iter()
                .find(|event| event["event"] == proof["target_event"]["event"])
                .expect("proof target joins to a property event");
            assert_eq!(
                source_event["event_class"],
                proof["source_event"]["event_class"]
            );
            assert_eq!(
                target_event["event_class"],
                proof["target_event"]["event_class"]
            );
            assert_eq!(target_event["event_class"], "read");
            if proof["relation"] == "reaching" {
                assert_eq!(source_event["event_class"], "establish");
            } else {
                assert!(matches!(
                    source_event["event_class"].as_str(),
                    Some("establish" | "kill")
                ));
            }
        }
    }

    for proof in &proofs {
        if proof["relation"] == "reaching" {
            assert_eq!(proof["axis"], "property_reaching_relation");
        } else {
            assert_eq!(proof["relation"], "dominates");
            assert_eq!(proof["axis"], "property_dominance_relation");
        }
        assert_eq!(proof["path_scope"], "retained_cfg_only");
        assert_eq!(proof["axis_complete"], false);
        if proof["certainty"] == "exact" {
            assert_eq!(proof["proof_status"], "exact_open_coverage");
        } else {
            assert_eq!(proof["proof_status"], "candidate");
        }
        if proof["relation"] == "reaching" {
            assert_eq!(proof["claim_level"], "candidate_reaching");
        } else {
            assert_eq!(proof["claim_level"], "retained_cfg_dominance");
        }
        assert_eq!(
            proof["property"]["identity_basis"],
            "bifrost_structured_property_location"
        );
        assert_eq!(proof["property"]["source_member"], "value");
        assert_eq!(proof["property"]["target_member"], "value");
        for endpoint in ["source_event", "target_event"] {
            assert_eq!(proof[endpoint]["source_path"], "sample.py");
            assert_eq!(proof[endpoint]["source_sha256"].as_str().unwrap().len(), 64);
            assert!(proof[endpoint]["point_id"].is_string());
            assert!(proof[endpoint]["source_range"]["start_byte"].is_number());
        }
        assert!(!proof["blocking_reasons"].as_array().unwrap().is_empty());
    }
}

#[test]
fn contract_evidence_keeps_optional_field_read_without_guard_requirement() {
    use sha2::Digest;

    let workspace = TemporaryWorkspace::new();
    let project = workspace.path().join("project");
    fs::create_dir(&project).expect("create isolated source snapshot root");
    let source = concat!(
        "from typing import TypedDict\n",
        "class Payload(TypedDict, total=False):\n",
        "    id: int\n",
        "\n",
        "class AnySink:\n",
        "    def store(self, value):\n",
        "        pass\n",
        "\n",
        "def make_payload() -> Payload:\n",
        "    return {\"id\": 1}\n",
        "\n",
        "def consume(data: Payload, sink: AnySink) -> int:\n",
        "    sink.store(data[\"id\"])\n",
        "    return 1\n",
        "\n",
        "def dispatch(sink: AnySink) -> int:\n",
        "    return consume(make_payload(), sink)\n",
    );
    fs::write(project.join("sample.py"), source)
        .expect("write optional TypedDict field fixture");

    let declarations = Command::new(cli_path())
        .args([
            "declarations",
            "--repo",
            project.to_str().expect("UTF-8 fixture path"),
            "--format",
            "json",
        ])
        .output()
        .expect("run declarations for optional-field fixture");
    assert!(
        declarations.status.success(),
        "declarations failed: {}",
        String::from_utf8_lossy(&declarations.stderr)
    );
    let declarations: Value =
        serde_json::from_slice(&declarations.stdout).expect("valid declarations JSON");
    let declaration_id = |name: &str| -> String {
        declarations["declarations"]
            .as_array()
            .expect("declaration rows")
            .iter()
            .find(|row| row["qualified_name"] == name)
            .and_then(|row| row["declaration_id"].as_str())
            .unwrap_or_else(|| panic!("missing declaration {name}"))
            .to_owned()
    };
    let schema_id = declaration_id("sample.Payload");
    let producer_id = declaration_id("sample.make_payload");
    let consumer_id = declaration_id("sample.consume");
    let source_sha256 = sha2::Sha256::digest(source.as_bytes())
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect::<String>();
    let request = serde_json::json!({
        "schema": "rqg.graph.contract_evidence.request.v1",
        "source_snapshot_sha256": declarations["source_snapshot"]["sha256"],
        "schema_fields": [{
            "schema_symbol_id": schema_id,
            "path": "sample.py",
            "source_sha256": source_sha256,
            "line": 3,
            "field": "id",
            "required": false,
            "type_binding": "BUILTIN"
        }],
        "producers": [{
            "schema_symbol_id": schema_id,
            "producer_symbol_id": producer_id,
            "path": "sample.py",
            "source_sha256": source_sha256,
            "line": 10,
            "declaration_kind": "OBSERVED_RETURN_LITERAL"
        }],
        "consumer_bindings": [{
            "schema_symbol_id": schema_id,
            "consumer_symbol_id": consumer_id,
            "path": "sample.py",
            "source_sha256": source_sha256,
            "line": 12,
            "column": 12,
            "receiver": "data",
            "declared_type": "Payload"
        }],
        "consumers": [{
            "schema_symbol_id": schema_id,
            "consumer_symbol_id": consumer_id,
            "path": "sample.py",
            "source_sha256": source_sha256,
            "line": 13,
            "column": 15,
            "receiver": "data",
            "field": "id",
            "observation": "DIRECT_SUBSCRIPT_READ"
        }],
        "domain_coverage": {
            "python_file_count": 1,
            "python_parsed_file_count": 1,
            "complete": true,
            "parse_failures": []
        }
    });
    let contracts_path = workspace.path().join("contracts.json");
    fs::write(
        &contracts_path,
        serde_json::to_vec_pretty(&request).expect("serialize contract request"),
    )
    .expect("write contract request");

    let output = Command::new(cli_path())
        .args([
            "contract-evidence",
            "--repo",
            project.to_str().expect("UTF-8 fixture path"),
            "--target-id",
            &consumer_id,
            "--file",
            "sample.py",
            "--contracts-json",
            contracts_path.to_str().expect("UTF-8 contracts path"),
            "--format",
            "json",
        ])
        .output()
        .expect("run optional-field contract evidence");
    assert!(
        output.status.success(),
        "contract-evidence failed: {}\n{}",
        String::from_utf8_lossy(&output.stderr),
        String::from_utf8_lossy(&output.stdout)
    );
    let result: Value = serde_json::from_slice(&output.stdout).expect("valid contract evidence JSON");
    let witness = result["witnesses"]
        .as_array()
        .expect("witness rows")
        .iter()
        .find(|row| row["field"] == "id")
        .expect("optional field-read witness");
    assert_eq!(witness["usage_boundary"]["kind"], "FIELD_READ");
    assert_eq!(witness["guard"], "NOT_REQUIRED");
    assert_eq!(witness["guard_proof"]["required"], false);
    assert!(result["violations"].as_array().unwrap().is_empty());
    assert!(result["effects"].as_array().unwrap().is_empty());
    assert_eq!(result["coverage"]["sink_effects"], "NOT_EVALUATED");
}
