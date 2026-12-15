use std::collections::{BTreeMap, BTreeSet};
use std::error::Error;
use std::path::{Component, Path, PathBuf};
use std::sync::Arc;

use brokk_bifrost_analysis::analyzer::usages::{QueryResult, UsageQueryCompletion};
use brokk_bifrost_core::analyzer::model::CodeUnit;
use brokk_bifrost_core::analyzer::project::Project;
use brokk_bifrost_core::analyzer::usages::model::{
    FuzzyResult, ReferenceKind, UsageAnalysisDiagnostic, UsageHit, UsageProof, UsageProofAuthority,
};
use rqg_graph::provenance::{ProviderRun, QueryBudget, QueryTermination};
use rqg_graph::{AnalyzerConfig, FactsAdapter, FilesystemProject};
use serde_json::{Value, json};

use crate::open_workspace_with_language_scope;

pub(crate) struct Arguments {
    pub repository: PathBuf,
    pub target_fqn: Option<String>,
    pub target_id: Option<String>,
    pub file: Option<PathBuf>,
    pub max_files: usize,
    pub max_usages: usize,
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

fn resolve_targets(
    adapter: &FactsAdapter<'_>,
    analyzer: &dyn brokk_bifrost_analysis::analyzer::IAnalyzer,
    files: &BTreeSet<brokk_bifrost_core::analyzer::ProjectFile>,
    arguments: &Arguments,
) -> Result<Vec<CodeUnit>, Box<dyn Error>> {
    if let Some(target_id) = arguments.target_id.as_deref() {
        let file_path = arguments
            .file
            .as_deref()
            .ok_or("--target-id requires --file with the declaration's relative source path")?;
        validate_relative_path(file_path)?;
        let file = files
            .iter()
            .find(|file| file.rel_path() == file_path)
            .ok_or_else(|| {
                format!(
                    "source file not found in workspace: {}",
                    file_path.display()
                )
            })?;
        let targets = adapter
            .declarations(file)
            .into_iter()
            .filter(|unit| unit.declaration_id().to_string() == target_id)
            .collect::<Vec<_>>();
        if targets.len() != 1 {
            return Err(format!(
                "declaration ID must resolve to exactly one declaration in {} (found {})",
                file_path.display(),
                targets.len()
            )
            .into());
        }
        return Ok(targets);
    }

    let target_fqn = arguments
        .target_fqn
        .as_deref()
        .ok_or("references requires --target-id or --target-fqn")?;
    if target_fqn.trim().is_empty() {
        return Err("--target-fqn must not be empty".into());
    }
    if let Some(file_path) = arguments.file.as_deref() {
        validate_relative_path(file_path)?;
    }

    let mut targets = analyzer.get_definitions(target_fqn);
    if let Some(file_path) = arguments.file.as_deref() {
        targets.retain(|unit| unit.source().rel_path() == file_path);
    }
    targets.sort_by(|left, right| {
        left.source()
            .rel_path()
            .cmp(right.source().rel_path())
            .then_with(|| left.declaration_id().cmp(&right.declaration_id()))
    });
    targets.dedup_by(|left, right| left.declaration_id() == right.declaration_id());
    if targets.is_empty() {
        return Err(
            format!("no exact Bifrost declaration found for qualified name: {target_fqn}").into(),
        );
    }
    Ok(targets)
}

fn reference_kind_label(kind: ReferenceKind) -> &'static str {
    match kind {
        ReferenceKind::MethodCall => "method_call",
        ReferenceKind::ConstructorCall => "constructor_call",
        ReferenceKind::FieldRead => "field_read",
        ReferenceKind::FieldWrite => "field_write",
        ReferenceKind::TypeReference => "type_reference",
        ReferenceKind::SelfTypeAlias => "self_type_alias",
        ReferenceKind::StaticReference => "static_reference",
        ReferenceKind::SuperCall => "super_call",
        ReferenceKind::Inheritance => "inheritance",
    }
}

fn usage_hit_record(hit: &UsageHit) -> Value {
    let known = hit
        .reference_kind
        .known()
        .iter()
        .map(reference_kind_label)
        .collect::<Vec<_>>();
    let undecided = hit
        .reference_kind
        .undecided()
        .iter()
        .map(reference_kind_label)
        .collect::<Vec<_>>();
    let proof = match hit.proof {
        UsageProof::Proven => "proven",
        UsageProof::Unproven => "unproven",
    };
    json!({
        "usage_kind": hit.kind.wire_label(),
        "proof": proof,
        "reason_kind": hit.reason_kind,
        "confidence": hit.confidence,
        "snippet": hit.snippet,
        "language": hit.file.language().config_label(),
        "source_path": hit.file.rel_path().to_string_lossy(),
        "source_range": {
            "start_byte": hit.start_offset,
            "end_byte": hit.end_offset,
            "start_line": hit.line,
        },
        "reference_kind": {
            "known": known,
            "undecided": undecided,
        },
        "is_lsp_reference_site": hit.is_lsp_reference_site(),
        "enclosing": {
            "declaration_id": hit.enclosing.declaration_id().to_string(),
            "kind": hit.enclosing.kind().identity_label(),
            "qualified_name": hit.enclosing.fq_name_str(),
            "source_path": hit.enclosing.source().rel_path().to_string_lossy(),
        },
    })
}

fn diagnostic_record(diagnostic: &UsageAnalysisDiagnostic) -> Value {
    json!({
        "qualified_name": diagnostic.fq_name,
        "strategy": diagnostic.strategy,
        "reason_kind": diagnostic.reason_kind,
        "reason": diagnostic.reason,
    })
}

fn result_status(query: &QueryResult, workspace_has_gaps: bool) -> &'static str {
    match query.completion {
        UsageQueryCompletion::Cancelled => "cancelled",
        UsageQueryCompletion::CandidateFilesBudgetExhausted
        | UsageQueryCompletion::SourceBytesBudgetExhausted => "budget_exhausted",
        UsageQueryCompletion::Complete => match &query.result {
            FuzzyResult::Success { .. } => {
                if workspace_has_gaps
                    || query.graph_failure.is_some()
                    || query.candidate_files_truncated
                    || query.source_bytes_truncated
                {
                    "partial"
                } else {
                    "complete"
                }
            }
            FuzzyResult::Incomplete { .. } => "partial",
            FuzzyResult::Failure { .. } => "failed",
            FuzzyResult::TooManyCallsites { .. } => "budget_exhausted",
        },
    }
}

fn query_termination(
    query: &QueryResult,
    workspace_has_gaps: bool,
    provider_panics_present: bool,
) -> QueryTermination {
    match query.completion {
        UsageQueryCompletion::Cancelled => QueryTermination::Cancelled,
        UsageQueryCompletion::CandidateFilesBudgetExhausted => {
            QueryTermination::BudgetExhausted("max_files".to_owned())
        }
        UsageQueryCompletion::SourceBytesBudgetExhausted => {
            QueryTermination::BudgetExhausted("source_bytes".to_owned())
        }
        UsageQueryCompletion::Complete => match &query.result {
            FuzzyResult::Success { .. } => {
                if workspace_has_gaps
                    || query.graph_failure.is_some()
                    || query.candidate_files_truncated
                    || query.source_bytes_truncated
                {
                    QueryTermination::Partial(if provider_panics_present {
                        "provider_panic".to_owned()
                    } else {
                        "coverage_incomplete".to_owned()
                    })
                } else {
                    QueryTermination::Complete
                }
            }
            FuzzyResult::Incomplete { .. } => {
                QueryTermination::Partial("provider_incomplete".to_owned())
            }
            FuzzyResult::Failure {
                reason_kind,
                reason,
                ..
            } => QueryTermination::Failed(format!("{reason_kind}: {reason}")),
            FuzzyResult::TooManyCallsites { limit, .. } => {
                QueryTermination::BudgetExhausted(format!("max_usages:{limit}"))
            }
        },
    }
}

fn query_result_document(query: &QueryResult) -> Value {
    let mut hits = BTreeSet::<UsageHit>::new();
    let mut unproven_hits = BTreeSet::<UsageHit>::new();
    let mut unproven_total = 0usize;
    let mut diagnostics = Vec::new();
    let mut failure = Value::Null;
    let mut sample_hits = Vec::new();

    match &query.result {
        FuzzyResult::Success {
            hits_by_overload,
            unproven_by_overload,
            unproven_total_by_overload,
        } => {
            hits.extend(
                hits_by_overload
                    .values()
                    .flat_map(|items| items.iter().cloned()),
            );
            unproven_hits.extend(
                unproven_by_overload
                    .values()
                    .flat_map(|items| items.iter().cloned()),
            );
            unproven_total = unproven_total_by_overload.values().sum();
        }
        FuzzyResult::Incomplete {
            hits_by_overload,
            unproven_by_overload,
            unproven_total_by_overload,
            diagnostics: provider_diagnostics,
        } => {
            hits.extend(
                hits_by_overload
                    .values()
                    .flat_map(|items| items.iter().cloned()),
            );
            unproven_hits.extend(
                unproven_by_overload
                    .values()
                    .flat_map(|items| items.iter().cloned()),
            );
            unproven_total = unproven_total_by_overload.values().sum();
            diagnostics.extend(provider_diagnostics.iter().map(diagnostic_record));
        }
        FuzzyResult::Failure {
            fq_name,
            reason_kind,
            reason,
        } => {
            failure = json!({
                "kind": "provider_failure",
                "qualified_name": fq_name,
                "reason_kind": reason_kind,
                "reason": reason,
            });
        }
        FuzzyResult::TooManyCallsites {
            short_name,
            total_callsites,
            limit,
            sample_hits: samples,
        } => {
            sample_hits.extend(samples.iter().map(usage_hit_record));
            failure = json!({
                "kind": "too_many_callsites",
                "short_name": short_name,
                "total_callsites": total_callsites,
                "limit": limit,
            });
        }
    }

    let graph_failure = query.graph_failure.as_ref().map(diagnostic_record);
    if let Some(diagnostic) = graph_failure.as_ref() {
        diagnostics.push(diagnostic.clone());
    }

    json!({
        "status": result_status(query, false),
        "proof_authority": match query.proof_authority {
            UsageProofAuthority::Native => "native",
            UsageProofAuthority::Legacy => "legacy",
        },
        "proof_authority_certified": query.proof_authority == UsageProofAuthority::Native,
        "hits": hits.iter().map(usage_hit_record).collect::<Vec<_>>(),
        "unproven_hits": unproven_hits.iter().map(usage_hit_record).collect::<Vec<_>>(),
        "unproven_total": unproven_total,
        "sample_hits": sample_hits,
        "diagnostics": diagnostics,
        "failure": failure,
    })
}

fn query_completion_label(completion: UsageQueryCompletion) -> &'static str {
    match completion {
        UsageQueryCompletion::Complete => "complete",
        UsageQueryCompletion::Cancelled => "cancelled",
        UsageQueryCompletion::CandidateFilesBudgetExhausted => "candidate_files_budget_exhausted",
        UsageQueryCompletion::SourceBytesBudgetExhausted => "source_bytes_budget_exhausted",
    }
}

fn candidate_file_paths(files: impl IntoIterator<Item = impl AsRef<Path>>) -> Vec<String> {
    let mut paths = files
        .into_iter()
        .map(|file| file.as_ref().to_string_lossy().into_owned())
        .collect::<Vec<_>>();
    paths.sort();
    paths.dedup();
    paths
}

pub(crate) fn document(arguments: Arguments) -> Result<Value, Box<dyn Error>> {
    let project = FilesystemProject::new(arguments.repository.clone())?;
    let source_snapshot = crate::source_snapshot_for_query(&project)?;
    let (files, omissions) = project.all_files_with_omissions()?;
    let store = crate::query_store(project.root());
    let project: Arc<dyn Project> = Arc::new(project);
    let workspace = open_workspace_with_language_scope(
        Arc::clone(&project),
        AnalyzerConfig::default(),
        arguments.python_only,
    )?;
    let analyzer = workspace.analyzer();
    let adapter = FactsAdapter::new(analyzer);
    let mut analyzed_files = 0usize;
    let mut partial_files = 0usize;
    let mut unsupported_files = 0usize;
    for file in files.iter() {
        if analyzer.is_analyzed(file) {
            analyzed_files += 1;
            if adapter.parse_completeness(file).label() == "partial" {
                partial_files += 1;
            }
        } else {
            unsupported_files += 1;
        }
    }
    let workspace_coverage_has_gaps =
        partial_files > 0 || unsupported_files > 0 || !omissions.is_empty();
    let targets = resolve_targets(&adapter, analyzer, &files, &arguments)?;
    let query_scope = if let Some(target_id) = arguments.target_id.as_deref() {
        format!(
            "references:id:{target_id}@{}",
            arguments
                .file
                .as_deref()
                .map(|path| path.display().to_string())
                .unwrap_or_default()
        )
    } else {
        let target_fqn = arguments.target_fqn.as_deref().unwrap_or_default();
        match arguments.file.as_deref() {
            Some(file) => format!("references:fqn:{target_fqn}@{}", file.display()),
            None => format!("references:fqn:{target_fqn}"),
        }
    };
    if arguments.python_only && targets.iter().any(|unit| {
        unit.source().language() != brokk_bifrost_core::analyzer::Language::Python
    }) {
        return Err("Python analysis scope requires a Python declaration target".into());
    }
    let query_scope = if arguments.python_only {
        format!("{query_scope}:language:python")
    } else {
        query_scope
    };
    let query = adapter.references(&targets, arguments.max_files, arguments.max_usages);
    let provider_panics = crate::provider_panic_diagnostics();
    let workspace_has_gaps = workspace_coverage_has_gaps || !provider_panics.is_empty();

    let mut budget = BTreeMap::new();
    budget.insert("max_files".to_owned(), arguments.max_files as u64);
    budget.insert("max_usages".to_owned(), arguments.max_usages as u64);
    let provider_run = ProviderRun::capture(
        project.as_ref(),
        &AnalyzerConfig::default(),
        store,
        query_scope,
        QueryBudget { limits: budget },
        query_termination(&query, workspace_has_gaps, !provider_panics.is_empty()),
        None,
        None,
    ).with_semantic_models(&workspace);

    let mut targets = targets;
    targets.sort_by(|left, right| {
        left.source()
            .rel_path()
            .cmp(right.source().rel_path())
            .then_with(|| left.declaration_id().cmp(&right.declaration_id()))
    });
    let target_rows = targets
        .iter()
        .map(|target| {
            json!({
                "declaration_id": target.declaration_id().to_string(),
                "kind": target.kind().identity_label(),
                "qualified_name": target.fq_name_str(),
                "signature": target.signature(),
                "source_path": target.source().rel_path().to_string_lossy(),
            })
        })
        .collect::<Vec<_>>();

    let mut candidate_paths = query
        .candidate_files
        .iter()
        .map(|file| file.rel_path().to_path_buf())
        .collect::<Vec<_>>();
    candidate_paths.sort();
    let candidate_sample = query.candidate_files_sample.as_ref().map(|sample| {
        json!({
            "scanned": candidate_file_paths(sample.scanned.iter().map(|file| file.rel_path())),
            "omitted": candidate_file_paths(sample.omitted.iter().map(|file| file.rel_path())),
            "omitted_count": sample.omitted_count,
        })
    });
    let omission_rows = omissions
        .iter()
        .map(|omission| {
            json!({
                "path": omission.path.to_string_lossy(),
                "reason": format!("{:?}", omission.reason),
            })
        })
        .collect::<Vec<_>>();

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
        "schema": "rqg.graph.references.v1",
        "provider": "bifrost-native",
        "provider_version": rqg_graph::provenance::BIFROST_VERSION,
        "provider_commit": rqg_graph::provenance::BIFROST_COMMIT,
        "status": result_status(&query, workspace_has_gaps),
        "targets": target_rows,
        "workspace": {
            "files_total": files.len(),
            "files_analyzed": analyzed_files,
            "files_partial": partial_files,
            "files_unsupported": unsupported_files,
            "files_omitted": omission_rows.len(),
            "provider_panics": provider_panics.len(),
            "status": if workspace_has_gaps { "partial" } else { "complete" },
        },
        "query": {
            "completion": query_completion_label(query.completion),
            "candidate_files": candidate_paths.iter().map(|path| path.to_string_lossy()).collect::<Vec<_>>(),
            "candidate_files_count": candidate_paths.len(),
            "candidate_files_truncated": query.candidate_files_truncated,
            "source_bytes_truncated": query.source_bytes_truncated,
            "scanned_source_bytes": query.scanned_source_bytes,
            "candidate_files_sample": candidate_sample,
        },
        "result": query_result_document(&query),
        "provider_run": provider_run,
        "source_snapshot": source_snapshot_record,
        "provider_panics": provider_panics,
        "omissions": omission_rows,
    }))
}
