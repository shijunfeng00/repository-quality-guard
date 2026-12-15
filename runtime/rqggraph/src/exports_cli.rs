use std::collections::BTreeMap;
use std::error::Error;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::path::{Component, Path, PathBuf};
use std::sync::Arc;

use brokk_bifrost_analysis::analyzer::structural::{
    ExportRow, MaterializationAxis, MaterializationCompleteness, MaterializationFileResult,
    MaterializationIncompleteReason,
};
use brokk_bifrost_core::analyzer::project::Project;
use brokk_bifrost_core::analyzer::structural::materialization::SourceExportLocalDefinition;
use rqg_graph::provenance::{ProviderRun, QueryBudget, QueryTermination};
use rqg_graph::{AnalyzerConfig, FactsAdapter, FilesystemProject};
use serde_json::{Value, json};

use crate::open_workspace_with_progress;

pub(crate) struct Arguments {
    pub repository: PathBuf,
    pub file: Option<PathBuf>,
}

fn validate_relative_path(path: &Path) -> Result<(), Box<dyn Error>> {
    if path.as_os_str().is_empty()
        || path.is_absolute()
        || path.components().any(|component| {
            matches!(
                component,
                Component::ParentDir | Component::RootDir | Component::Prefix(_)
            )
        })
    {
        return Err(format!(
            "--file must be a non-empty workspace-relative path: {}",
            path.display()
        )
        .into());
    }
    Ok(())
}

fn incomplete_reason_label(reason: &MaterializationIncompleteReason) -> String {
    match reason {
        MaterializationIncompleteReason::AxisUnsupported(axis) => {
            format!("axis_unsupported:{}", axis.label())
        }
        MaterializationIncompleteReason::NoStructuralAdapter => "no_structural_adapter".to_owned(),
        MaterializationIncompleteReason::FactsUnavailable => "facts_unavailable".to_owned(),
        MaterializationIncompleteReason::DynamicGenerationPresent => {
            "dynamic_generation_present".to_owned()
        }
        MaterializationIncompleteReason::NoActiveConfiguration => {
            "no_active_configuration".to_owned()
        }
        MaterializationIncompleteReason::DynamicExportSurface => {
            "dynamic_export_surface".to_owned()
        }
        MaterializationIncompleteReason::DynamicExportDefinition => {
            "dynamic_export_definition".to_owned()
        }
        MaterializationIncompleteReason::ExportSyntaxUnavailable => {
            "export_syntax_unavailable".to_owned()
        }
    }
}

fn completeness_record(completeness: &MaterializationCompleteness) -> Value {
    match completeness {
        MaterializationCompleteness::Complete => json!({
            "status": "complete",
            "exports_complete": true,
            "unsupported_axes": [],
            "reasons": [],
        }),
        MaterializationCompleteness::Incomplete {
            unsupported_axes,
            reasons,
        } => json!({
            "status": if completeness.covers(MaterializationAxis::Exports) { "complete" } else { "partial" },
            "exports_complete": completeness.covers(MaterializationAxis::Exports),
            "unsupported_axes": unsupported_axes.iter().map(|axis| axis.label()).collect::<Vec<_>>(),
            "reasons": reasons.iter().map(incomplete_reason_label).collect::<Vec<_>>(),
        }),
    }
}

fn local_definition_record(definition: &SourceExportLocalDefinition) -> Value {
    match definition {
        SourceExportLocalDefinition::Defined { binding } => json!({
            "status": "defined",
            "binding": {
                "name": binding.name,
                "kind": binding.kind.label(),
                "source_range": crate::source_range(&binding.range),
            },
        }),
        SourceExportLocalDefinition::Undefined => json!({ "status": "undefined" }),
        SourceExportLocalDefinition::Unknown => json!({ "status": "unknown" }),
    }
}

fn export_record(
    export: &ExportRow,
    source_sha256: Option<&str>,
    analyzer: &dyn brokk_bifrost_analysis::analyzer::IAnalyzer,
) -> Value {
    json!({
        "source_path": export.file.rel_path().to_string_lossy(),
        "source_sha256": source_sha256,
        "content_identity": export.content_identity.to_string(),
        "source_fact": {
            "node": export.node,
            "range": crate::source_range(&export.range),
        },
        "form": export.form.label(),
        "exported_name": export.exported_name,
        "target": export.target.as_ref().map(|target| crate::declaration_record(target, analyzer)),
        "target_status": if export.target.is_some() { "native_target" } else { "not_materialized_by_provider" },
        "local_definition": export.local_definition.as_ref().map(local_definition_record),
    })
}

fn file_result_record(
    file: &brokk_bifrost_core::analyzer::model::ProjectFile,
    result: &MaterializationFileResult,
    source_sha256: Option<&str>,
    analyzer: &dyn brokk_bifrost_analysis::analyzer::IAnalyzer,
) -> (Value, Vec<Value>, bool) {
    let completeness = completeness_record(&result.completeness);
    let exports = result
        .exports
        .iter()
        .map(|export| export_record(export, source_sha256, analyzer))
        .collect::<Vec<_>>();
    let exports_complete = result.completeness.covers(MaterializationAxis::Exports);
    let row = json!({
        "path": file.rel_path().to_string_lossy(),
        "language": file.language().config_label(),
        "status": if exports_complete { "complete" } else { "partial" },
        "completeness": completeness,
        "exports": exports.len(),
        "exports_with_native_target": exports.iter().filter(|export| export["target_status"] == "native_target").count(),
    });
    (row, exports, exports_complete)
}

pub(crate) fn document(arguments: Arguments) -> Result<Value, Box<dyn Error>> {
    if let Some(file) = arguments.file.as_deref() {
        validate_relative_path(file)?;
    }

    let project = FilesystemProject::new(arguments.repository.clone())?;
    let (all_files, omissions) = project.all_files_with_omissions()?;
    let selected_files = all_files
        .iter()
        .filter(|file| {
            arguments
                .file
                .as_deref()
                .is_none_or(|path| file.rel_path() == path)
        })
        .cloned()
        .collect::<Vec<_>>();
    if let Some(file) = arguments.file.as_deref()
        && selected_files.is_empty()
    {
        return Err(format!("source file not found in workspace: {}", file.display()).into());
    }

    let store = crate::query_store(project.root());
    let project: Arc<dyn Project> = Arc::new(project);
    let workspace = open_workspace_with_progress(Arc::clone(&project), AnalyzerConfig::default())?;
    let analyzer = workspace.analyzer();
    let adapter = FactsAdapter::new(analyzer);
    let source_snapshot = crate::source_snapshot_for_query(project.as_ref())?;
    let source_hashes = source_snapshot
        .files
        .iter()
        .map(|file| (file.path.clone(), file.sha256.clone()))
        .collect::<BTreeMap<_, _>>();

    let mut file_rows = Vec::new();
    let mut export_rows = Vec::new();
    let mut analyzed_files = 0usize;
    let mut partial_files = 0usize;
    let mut unsupported_files = 0usize;
    let mut files_without_complete_export_surface = 0usize;

    for file in &selected_files {
        if !analyzer.is_analyzed(file) {
            unsupported_files += 1;
            files_without_complete_export_surface += 1;
            file_rows.push(json!({
                "path": file.rel_path().to_string_lossy(),
                "language": file.language().config_label(),
                "status": "unsupported",
                "exports": 0,
                "diagnostic": "Bifrost did not analyze this file.",
            }));
            continue;
        }
        analyzed_files += 1;
        let result = catch_unwind(AssertUnwindSafe(|| adapter.exports(file)));
        let result = match result {
            Ok(result) => result,
            Err(_) => {
                partial_files += 1;
                files_without_complete_export_surface += 1;
                file_rows.push(json!({
                    "path": file.rel_path().to_string_lossy(),
                    "language": file.language().config_label(),
                    "status": "error",
                    "exports": 0,
                    "diagnostic": "Bifrost materialization provider panicked while reading exports.",
                }));
                continue;
            }
        };
        let path = file.rel_path().to_string_lossy().into_owned();
        let source_sha256 = source_hashes.get(&path).map(String::as_str);
        let (file_row, exports, exports_complete) =
            file_result_record(file, &result, source_sha256, analyzer);
        if !exports_complete {
            partial_files += 1;
            files_without_complete_export_surface += 1;
        }
        file_rows.push(file_row);
        export_rows.extend(exports);
    }

    export_rows.sort_by(|left, right| {
        left["source_path"]
            .as_str()
            .cmp(&right["source_path"].as_str())
            .then_with(|| {
                left["source_fact"]["range"]["start_byte"]
                    .as_u64()
                    .cmp(&right["source_fact"]["range"]["start_byte"].as_u64())
            })
            .then_with(|| {
                left["exported_name"]
                    .as_str()
                    .cmp(&right["exported_name"].as_str())
            })
    });

    let provider_panics = crate::provider_panic_diagnostics();
    let omission_rows = omissions
        .iter()
        .map(|omission| {
            json!({
                "path": omission.path.to_string_lossy(),
                "reason": format!("{:?}", omission.reason),
            })
        })
        .collect::<Vec<_>>();
    let status = if partial_files > 0
        || unsupported_files > 0
        || !omission_rows.is_empty()
        || !provider_panics.is_empty()
    {
        "partial"
    } else {
        "complete"
    };
    let query_scope = arguments.file.as_ref().map_or_else(
        || "exports:workspace".to_owned(),
        |file| format!("exports:file:{}", file.display()),
    );
    let provider_run = ProviderRun::capture(
        project.as_ref(),
        &AnalyzerConfig::default(),
        store,
        query_scope,
        QueryBudget::default(),
        if status == "complete" {
            QueryTermination::Complete
        } else {
            QueryTermination::Partial("export_axis_or_workspace_coverage_incomplete".to_owned())
        },
        None,
        None,
    ).with_semantic_models(&workspace);
    let source_snapshot_record = json!({
        "sha256": source_snapshot.sha256,
        "root_kind": source_snapshot.root_kind,
        "git_head": source_snapshot.git_head,
        "git_tree": source_snapshot.git_tree,
        "analysis_generation": source_snapshot.analysis_generation,
        "files": source_snapshot.files.len(),
        "coverage": source_snapshot.coverage,
    });

    Ok(json!({
        "schema": "rqg.graph.exports.v1",
        "provider": "bifrost-native-materialization",
        "provider_version": rqg_graph::provenance::BIFROST_VERSION,
        "provider_commit": rqg_graph::provenance::BIFROST_COMMIT,
        "status": status,
        "workspace": {
            "files_total": all_files.len(),
            "files_queried": selected_files.len(),
            "files_analyzed": analyzed_files,
            "files_partial": partial_files,
            "files_unsupported": unsupported_files,
            "files_without_complete_export_surface": files_without_complete_export_surface,
            "files_omitted": omission_rows.len(),
            "exports": export_rows.len(),
            "exports_with_native_target": export_rows.iter().filter(|export| export["target_status"] == "native_target").count(),
            "exports_without_native_target": export_rows.iter().filter(|export| export["target_status"] != "native_target").count(),
            "exports_python_all": export_rows.iter().filter(|export| export["form"] == "python_all").count(),
            "provider_panics": provider_panics.len(),
        },
        "files": file_rows,
        "exports": export_rows,
        "source_snapshot": source_snapshot_record,
        "provider_run": provider_run,
        "provider_panics": provider_panics,
        "omissions": omission_rows,
    }))
}
