use std::collections::BTreeMap;
use std::error::Error;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::path::{Component, Path, PathBuf};
use std::sync::Arc;

use brokk_bifrost_core::analyzer::model::{ImportInfo, ProjectFile, StructuredImportPathKind};
use brokk_bifrost_core::analyzer::project::Project;
use rqg_graph::provenance::{ProviderRun, QueryBudget, QueryTermination};
use rqg_graph::{AnalyzerConfig, FactsAdapter, FilesystemProject};
use serde_json::{Value, json};

use crate::open_workspace_with_language_scope;

pub(crate) struct Arguments {
    pub repository: PathBuf,
    pub file: Option<PathBuf>,
    pub python_only: bool,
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

fn import_path_kind_label(kind: StructuredImportPathKind) -> &'static str {
    match kind {
        StructuredImportPathKind::Namespace => "namespace",
        StructuredImportPathKind::ImportFrom => "import_from",
        StructuredImportPathKind::StaticMember => "static_member",
        StructuredImportPathKind::ExternCrate => "extern_crate",
        StructuredImportPathKind::FileInclude => "file_include",
        StructuredImportPathKind::DynamicInclude => "dynamic_include",
    }
}

fn source_position(source: &[u8], offset: usize) -> Value {
    if offset > source.len() {
        return Value::Null;
    }
    let prefix = &source[..offset];
    let line = prefix.iter().filter(|byte| **byte == b'\n').count() + 1;
    let line_start = prefix
        .iter()
        .rposition(|byte| *byte == b'\n')
        .map_or(0, |index| index + 1);
    json!({
        "byte": offset,
        "line": line,
        "byte_column": offset - line_start + 1,
    })
}

fn unique_source_anchor(source: &[u8], statement: &str) -> Value {
    let needle = statement.as_bytes();
    if needle.is_empty() || needle.len() > source.len() {
        return json!({ "status": "unavailable", "position": Value::Null });
    }
    let mut matches = source
        .windows(needle.len())
        .enumerate()
        .filter_map(|(offset, window)| (window == needle).then_some(offset));
    let Some(offset) = matches.next() else {
        return json!({ "status": "not_found", "position": Value::Null });
    };
    if matches.next().is_some() {
        return json!({ "status": "ambiguous", "position": Value::Null });
    }
    json!({
        "status": "unique_exact_text_match",
        "position": source_position(source, offset),
    })
}

fn raw_statement_record(
    file: &ProjectFile,
    language: &str,
    ordinal: usize,
    statement: &str,
    source: &[u8],
    source_sha256: Option<&str>,
) -> Value {
    json!({
        "ordinal": ordinal,
        "language": language,
        "source_path": file.rel_path().to_string_lossy(),
        "source_sha256": source_sha256,
        "statement": statement,
        "fact_source": "bifrost_import_statements",
        "structured": false,
        "source_anchor": unique_source_anchor(source, statement),
        "resolution": {
            "status": "unsupported",
            "classification": "unknown",
            "certainty": "unknown",
            "target_files": [],
            "diagnostic": "Bifrost exposes only raw import statements for this file; structured path and target resolution facts are unavailable.",
        },
    })
}

fn import_record(
    file: &ProjectFile,
    language: &str,
    ordinal: usize,
    import: &ImportInfo,
    source: &[u8],
    source_sha256: Option<&str>,
    provider: &dyn brokk_bifrost_core::analyzer::capabilities::ImportAnalysisProvider,
) -> (Value, &'static str) {
    let resolution = catch_unwind(AssertUnwindSafe(|| {
        provider.imported_files_from_infos(file, std::slice::from_ref(import))
    }));
    let (resolution_status, certainty, target_files, diagnostic, classification) = match resolution
    {
        Ok(Some(targets)) => {
            let mut paths = targets
                .iter()
                .map(|target| target.rel_path().to_string_lossy().into_owned())
                .collect::<Vec<_>>();
            paths.sort();
            paths.dedup();
            if paths.is_empty() {
                (
                    "not_resolved_to_workspace",
                    "unknown",
                    paths,
                    Some(
                        "Bifrost returned no workspace-file target; this API does not distinguish external dependencies from unresolved imports.",
                    ),
                    "unknown",
                )
            } else {
                ("local", "proven", paths, None, "local")
            }
        }
        Ok(None) => (
            "unsupported",
            "unknown",
            Vec::new(),
            Some("Bifrost import provider does not expose file-target resolution for this import."),
            "unsupported",
        ),
        Err(_) => (
            "provider_error",
            "unknown",
            Vec::new(),
            Some("Bifrost import provider panicked while resolving this import."),
            "unsupported",
        ),
    };

    let path = import.path.as_ref();
    let declaration_start = path.map(|path| path.declaration_start_byte);
    let binder_span = import.binder_span;
    let anchor_byte = declaration_start.or_else(|| binder_span.map(|span| span.start_byte));
    let source_anchor = anchor_byte.map(|offset| source_position(source, offset));
    let binder_range = binder_span.map(|span| {
        json!({
            "start_byte": span.start_byte,
            "end_byte": span.end_byte,
            "start": source_position(source, span.start_byte),
            "end": source_position(source, span.end_byte),
        })
    });

    let path_record = path.map(|path| {
        json!({
            "kind": path.kind.map(import_path_kind_label),
            "segments": path.segments,
            "lexical_prefixes": path.lexical_prefixes,
            "lexical_scopes": path.lexical_scopes.iter().map(|scope| json!({
                "start_byte": scope.start_byte,
                "end_byte": scope.end_byte,
            })).collect::<Vec<_>>(),
            "declaration_start_byte": path.declaration_start_byte,
        })
    });

    (
        json!({
            "ordinal": ordinal,
            "language": language,
            "source_path": file.rel_path().to_string_lossy(),
            "source_sha256": source_sha256,
            "fact_source": "bifrost_import_info",
            "structured": true,
            "statement": import.raw_snippet,
            "identifier": import.identifier,
            "alias": import.alias,
            "local_name": import.local_name(),
            "wildcard": import.is_wildcard,
            "global": import.is_global,
            "path": path_record,
            "source_anchor": source_anchor,
            "binder_range": binder_range,
            "resolution": {
                "status": resolution_status,
                "classification": classification,
                "certainty": certainty,
                "target_files": target_files,
                "diagnostic": diagnostic,
            },
        }),
        classification,
    )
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
            (!arguments.python_only || file.language().config_label() == "python")
                && arguments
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
    let workspace = open_workspace_with_language_scope(
        Arc::clone(&project),
        AnalyzerConfig::default(),
        arguments.python_only,
    )?;
    let analyzer = workspace.analyzer();
    let adapter = FactsAdapter::new(analyzer);
    let source_snapshot = crate::source_snapshot_for_query(project.as_ref())?;
    let source_hashes = source_snapshot
        .files
        .iter()
        .map(|file| (file.path.clone(), file.sha256.clone()))
        .collect::<BTreeMap<_, _>>();

    let mut import_rows = Vec::new();
    let mut file_rows = Vec::new();
    let mut analyzed_files = 0usize;
    let mut partial_files = 0usize;
    let mut partial_import_files = 0usize;
    let mut unsupported_files = 0usize;
    let mut local_imports = 0usize;
    let mut unresolved_or_external_imports = 0usize;
    let mut unsupported_resolution_imports = 0usize;

    for file in &selected_files {
        let path = file.rel_path().to_string_lossy().into_owned();
        let language = file.language().config_label();
        if !analyzer.is_analyzed(file) {
            unsupported_files += 1;
            file_rows.push(json!({
                "path": path,
                "language": language,
                "status": "unsupported",
                "imports": 0,
                "diagnostic": "Bifrost did not analyze this file.",
            }));
            continue;
        }

        analyzed_files += 1;
        let completeness = adapter.parse_completeness(file).label();
        if completeness == "partial" {
            partial_files += 1;
        }
        let Some(imports) = adapter.imports(file) else {
            let raw_statements = analyzer.import_statements_of(file);
            if raw_statements.is_empty() {
                unsupported_files += 1;
                file_rows.push(json!({
                    "path": path,
                    "language": language,
                    "status": "unsupported",
                    "imports": 0,
                    "parse_completeness": completeness,
                    "diagnostic": "Bifrost structured import facts and raw import statements are unavailable for this file.",
                }));
                continue;
            }
            let snapshot = project.read_file_snapshot(file)?;
            let source = snapshot.bytes();
            let source_sha256 = source_hashes.get(&path).map(String::as_str);
            let first_import = import_rows.len();
            for (ordinal, statement) in raw_statements.iter().enumerate() {
                import_rows.push(raw_statement_record(
                    file,
                    language,
                    ordinal,
                    statement,
                    source,
                    source_sha256,
                ));
                unsupported_resolution_imports += 1;
            }
            partial_import_files += 1;
            file_rows.push(json!({
                "path": path,
                "language": language,
                "status": "partial",
                "parse_completeness": completeness,
                "resolution_status": "unsupported",
                "imports": import_rows.len() - first_import,
                "structured_imports": 0,
                "raw_import_statements": raw_statements.len(),
            }));
            continue;
        };
        let Some(provider) = adapter.import_provider(file) else {
            unsupported_files += 1;
            file_rows.push(json!({
                "path": path,
                "language": language,
                "status": "unsupported",
                "imports": 0,
                "parse_completeness": completeness,
                "diagnostic": "Bifrost import facts were returned without a matching import provider.",
            }));
            continue;
        };
        let snapshot = project.read_file_snapshot(file)?;
        let source = snapshot.bytes();
        let source_sha256 = source_hashes.get(&path).map(String::as_str);
        let first_import = import_rows.len();
        let unknown_before = unresolved_or_external_imports;
        let unsupported_before = unsupported_resolution_imports;
        for (ordinal, import) in imports.iter().enumerate() {
            let (row, classification) = import_record(
                file,
                language,
                ordinal,
                import,
                source,
                source_sha256,
                provider,
            );
            match classification {
                "local" => local_imports += 1,
                "unknown" => unresolved_or_external_imports += 1,
                _ => unsupported_resolution_imports += 1,
            }
            import_rows.push(row);
        }
        let file_resolution_partial = unresolved_or_external_imports > unknown_before
            || unsupported_resolution_imports > unsupported_before;
        if file_resolution_partial {
            partial_import_files += 1;
        }
        file_rows.push(json!({
            "path": path,
            "language": language,
            "status": if completeness == "partial" || file_resolution_partial { "partial" } else { "complete" },
            "parse_completeness": completeness,
            "resolution_status": if file_resolution_partial { "partial" } else { "complete" },
            "imports": import_rows.len() - first_import,
            "structured_imports": imports.len(),
            "raw_import_statements": 0,
        }));
    }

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
    let has_resolution_gaps = unresolved_or_external_imports > 0
        || unsupported_resolution_imports > 0
        || !provider_panics.is_empty();
    let has_workspace_gaps = partial_files > 0
        || partial_import_files > 0
        || unsupported_files > 0
        || !omission_rows.is_empty();
    let status = if has_resolution_gaps || has_workspace_gaps {
        "partial"
    } else {
        "complete"
    };
    let query_scope = match (arguments.python_only, arguments.file.as_ref()) {
        (true, Some(file)) => format!("imports:language:python:file:{}", file.display()),
        (true, None) => "imports:language:python".to_owned(),
        (false, Some(file)) => format!("imports:file:{}", file.display()),
        (false, None) => "imports:workspace".to_owned(),
    };
    let provider_run = ProviderRun::capture(
        project.as_ref(),
        &AnalyzerConfig::default(),
        store,
        query_scope,
        QueryBudget::default(),
        if status == "complete" {
            QueryTermination::Complete
        } else {
            QueryTermination::Partial(
                "import_resolution_or_workspace_coverage_incomplete".to_owned(),
            )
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

    let mut document = json!({
        "schema": "rqg.graph.imports.v1",
        "provider": "bifrost-native",
        "provider_version": rqg_graph::provenance::BIFROST_VERSION,
        "provider_commit": rqg_graph::provenance::BIFROST_COMMIT,
        "status": status,
        "workspace": {
            "files_total": all_files.len(),
            "files_queried": selected_files.len(),
            "files_analyzed": analyzed_files,
            "files_partial": partial_files,
            "files_imports_partial": partial_import_files,
            "files_unsupported": unsupported_files,
            "files_omitted": omission_rows.len(),
            "imports": import_rows.len(),
            "imports_structured": import_rows.iter().filter(|row| row["structured"] != false).count(),
            "imports_raw_statements": import_rows.iter().filter(|row| row["structured"] == false).count(),
            "imports_local": local_imports,
            "imports_external_or_unresolved_unknown": unresolved_or_external_imports,
            "imports_resolution_unsupported": unsupported_resolution_imports,
            "provider_panics": provider_panics.len(),
        },
        "files": file_rows,
        "imports": import_rows,
        "resolution_contract": {
            "local": "A Bifrost import-provider result with one or more workspace source-file targets.",
            "outside_workspace": "No workspace-file target was returned. The generic Bifrost import API does not distinguish an external dependency from an unresolved import; classification remains UNKNOWN.",
            "unsupported": "The import provider did not expose the requested file-target resolution.",
        },
        "source_snapshot": source_snapshot_record,
        "provider_run": provider_run,
        "provider_panics": provider_panics,
        "omissions": omission_rows,
    });
    if arguments.python_only {
        document["workspace"]["language_scope"] = json!("python");
    }
    Ok(document)
}
