use std::collections::BTreeMap;
use std::error::Error;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::path::{Component, Path, PathBuf};
use std::sync::Arc;

use brokk_bifrost_analysis::analyzer::semantic::{SemanticBudget, SemanticRequest};
use brokk_bifrost_analysis::analyzer::usages::{
    CallRelationDiagnostic, CallRelationDiagnosticCode, CallRelationResult,
};
use brokk_bifrost_core::analyzer::project::Project;
use brokk_bifrost_core::analyzer::usages::model::{UsageProof, UsageProofAuthority};
use brokk_bifrost_core::cancellation::CancellationToken;
use rqg_graph::call_semantics::call_return_projection;
use rqg_graph::provenance::{ProviderRun, QueryBudget, QueryTermination};
use rqg_graph::{AnalyzerConfig, FactsAdapter, FilesystemProject, bind_call_sites_with_evidence};
use serde_json::{Value, json};

use crate::entry_coverage::{EntryEvidence, entry_references};
use crate::open_workspace_with_progress;

#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) enum Direction {
    Incoming,
    Outgoing,
}

impl Direction {
    pub(crate) fn parse(value: &str) -> Result<Self, String> {
        match value {
            "incoming" => Ok(Self::Incoming),
            "outgoing" => Ok(Self::Outgoing),
            other => Err(format!(
                "unsupported calls direction: {other} (expected incoming or outgoing)"
            )),
        }
    }

    fn label(self) -> &'static str {
        match self {
            Self::Incoming => "incoming",
            Self::Outgoing => "outgoing",
        }
    }
}

#[derive(Clone)]
pub(crate) struct Arguments {
    pub repository: PathBuf,
    pub direction: Direction,
    pub target_fqn: Option<String>,
    pub target_id: Option<String>,
    pub file: Option<PathBuf>,
    pub max_files: usize,
    pub max_sites: usize,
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

fn resolve_target(
    adapter: &FactsAdapter<'_>,
    analyzer: &dyn brokk_bifrost_analysis::analyzer::IAnalyzer,
    files: &std::collections::BTreeSet<brokk_bifrost_core::analyzer::ProjectFile>,
    arguments: &Arguments,
) -> Result<Vec<brokk_bifrost_core::analyzer::CodeUnit>, Box<dyn Error>> {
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
        .ok_or("calls requires --target-id or --target-fqn")?;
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

fn proof_label(proof: UsageProof) -> &'static str {
    match proof {
        UsageProof::Proven => "proven",
        UsageProof::Unproven => "unproven",
    }
}

fn proof_authority_label(authority: UsageProofAuthority) -> &'static str {
    match authority {
        UsageProofAuthority::Native => "native",
        UsageProofAuthority::Legacy => "legacy",
    }
}

fn inventory_label(result: &CallRelationResult, direction: Direction) -> &'static str {
    if direction == Direction::Outgoing {
        return "not_applicable";
    }
    match result.caller_inventory {
        brokk_bifrost_analysis::analyzer::usages::call_relations::CallerInventoryCoverage::Unknown => "unknown",
        brokk_bifrost_analysis::analyzer::usages::call_relations::CallerInventoryCoverage::Complete => "complete",
        brokk_bifrost_analysis::analyzer::usages::call_relations::CallerInventoryCoverage::Incomplete => "incomplete",
    }
}

fn call_kind_label(
    kind: brokk_bifrost_analysis::analyzer::usages::get_definition::CallSyntaxKind,
) -> &'static str {
    use brokk_bifrost_analysis::analyzer::usages::get_definition::CallSyntaxKind;
    match kind {
        CallSyntaxKind::Function => "function",
        CallSyntaxKind::Method => "method",
        CallSyntaxKind::Constructor => "constructor",
        CallSyntaxKind::Super => "super",
    }
}

fn diagnostic_code_label(code: CallRelationDiagnosticCode) -> &'static str {
    match code {
        CallRelationDiagnosticCode::BudgetExhausted => "budget_exhausted",
        CallRelationDiagnosticCode::ParseFailed => "parse_failed",
        CallRelationDiagnosticCode::CandidatesOmitted => "candidates_omitted",
        CallRelationDiagnosticCode::TargetsAmbiguous => "targets_ambiguous",
        CallRelationDiagnosticCode::CandidateLimit => "candidate_limit",
        CallRelationDiagnosticCode::AnalysisFailed => "analysis_failed",
        CallRelationDiagnosticCode::ExternalBoundary => "external_boundary",
    }
}

fn call_site_record(
    site: &brokk_bifrost_analysis::analyzer::usages::CallSite,
    source_sha256: Option<&str>,
    analyzer: &dyn brokk_bifrost_analysis::analyzer::IAnalyzer,
    authority: UsageProofAuthority,
    binding_evidence: &rqg_graph::CallBindingEvidence,
) -> Value {
    json!({
        "source_path": site.file.rel_path().to_string_lossy(),
        "language": site.file.language().config_label(),
        "source_sha256": source_sha256,
        "call_range": crate::source_range(&site.range),
        "callee_range": crate::source_range(&site.callee_range),
        "call_kind": call_kind_label(site.kind),
        "proof": proof_label(site.proof),
        "proof_authority": proof_authority_label(authority),
        "binding_evidence": binding_evidence,
        "caller": crate::declaration_record(&site.caller, analyzer),
        "callee": crate::declaration_record(&site.callee, analyzer),
        "receiver_range": site.receiver.as_ref().map(crate::source_range),
        "arguments": site.arguments.iter().map(|argument| json!({
            "source_range": crate::source_range(&argument.range),
            "name": argument.name,
            "position": argument.position,
            "formal_index": argument.formal_index,
            "formal_name": argument.formal_name,
            "variadic": argument.variadic,
            "spread": argument.spread,
        })).collect::<Vec<_>>(),
    })
}

fn diagnostic_record(
    diagnostic: &brokk_bifrost_analysis::analyzer::usages::CallRelationDiagnostic,
) -> Value {
    json!({
        "code": diagnostic_code_label(diagnostic.code),
        "message": diagnostic.message,
        "context": diagnostic.context,
        "reason_kind": diagnostic.reason_kind,
        "semantic_count": diagnostic.semantic_count,
    })
}

fn query_termination(
    result: &CallRelationResult,
    direction: Direction,
    workspace_has_gaps: bool,
    provider_panics_present: bool,
) -> QueryTermination {
    if result.cancelled {
        return QueryTermination::Cancelled;
    }
    if result.truncated {
        return QueryTermination::BudgetExhausted("call_relation_limit".to_owned());
    }
    if direction == Direction::Incoming
        && result.caller_inventory
            != brokk_bifrost_analysis::analyzer::usages::call_relations::CallerInventoryCoverage::Complete
    {
        return QueryTermination::Partial("caller_inventory_incomplete_or_unknown".to_owned());
    }
    let native_unproven = result.proof_authority == UsageProofAuthority::Native
        && result
            .sites
            .iter()
            .any(|site| site.proof == UsageProof::Unproven);
    if workspace_has_gaps
        || !result.diagnostics.is_empty()
        || provider_panics_present
        || native_unproven
    {
        let reason = if provider_panics_present {
            "provider_panic"
        } else {
            "call_relation_or_workspace_coverage_incomplete"
        };
        return QueryTermination::Partial(reason.to_owned());
    }
    QueryTermination::Complete
}

pub(crate) fn document(arguments: Arguments) -> Result<Value, Box<dyn Error>> {
    execute(arguments, None, None, None)
}

#[derive(serde::Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Selector {
    target_id: String,
    file: PathBuf,
}

/// Resolve the ordered frontier in one workspace. Failures keep their input slot.
pub(crate) fn batch(
    repository: PathBuf,
    direction: Direction,
    items: Vec<Selector>,
    partitions: Option<Value>,
    plan: Option<Vec<Direction>>,
) -> Result<Value, Box<dyn Error>> {
    execute(
        Arguments {
            repository,
            direction,
            target_id: None,
            target_fqn: None,
            file: None,
            max_files: crate::DEFAULT_MAX_FILES,
            max_sites: crate::DEFAULT_MAX_USAGES,
        },
        Some(items),
        partitions,
        plan,
    )
}

/// Apply the stable ordering required by the calls.v1 projection.
fn sort_projection_rows(
    call_rows: &mut [Value],
    external_terminal_rows: &mut [Value],
    target_rows: &mut [Value],
) {
    call_rows.sort_by(|left, right| {
        left["source_path"]
            .as_str()
            .cmp(&right["source_path"].as_str())
            .then_with(|| {
                left["call_range"]["start_byte"]
                    .as_u64()
                    .cmp(&right["call_range"]["start_byte"].as_u64())
            })
            .then_with(|| {
                left["caller"]["declaration_id"]
                    .as_str()
                    .cmp(&right["caller"]["declaration_id"].as_str())
            })
            .then_with(|| {
                left["callee"]["declaration_id"]
                    .as_str()
                    .cmp(&right["callee"]["declaration_id"].as_str())
            })
    });
    external_terminal_rows.sort_by(|left, right| {
        left["source_path"]
            .as_str()
            .cmp(&right["source_path"].as_str())
            .then_with(|| {
                left["call_range"]["start_byte"]
                    .as_u64()
                    .cmp(&right["call_range"]["start_byte"].as_u64())
            })
    });
    target_rows.sort_by(|left, right| {
        left["source_path"]
            .as_str()
            .cmp(&right["source_path"].as_str())
            .then_with(|| {
                left["declaration_id"]
                    .as_str()
                    .cmp(&right["declaration_id"].as_str())
            })
    });
}

/// Fold per-target evidence into the public batch counters and termination.
/// A partial target never upgrades to complete when another target succeeds.
#[derive(Default)]
struct CallSummary {
    complete_results: usize,
    partial_results: usize,
    truncated_results: usize,
    cancelled_results: usize,
    scanned_files: usize,
    scanned_source_bytes: usize,
    examined_candidates: usize,
    caller_inventory_complete: usize,
    caller_inventory_incomplete: usize,
    caller_inventory_unknown: usize,
    partial_reasons: std::collections::BTreeSet<String>,
}

impl CallSummary {
    fn record(&mut self, result: &CallRelationResult, inventory: &str, termination: QueryTermination) {
        match inventory {
            "complete" => self.caller_inventory_complete += 1,
            "incomplete" => self.caller_inventory_incomplete += 1,
            "unknown" => self.caller_inventory_unknown += 1,
            _ => {}
        }
        if result.cancelled {
            self.cancelled_results += 1;
        }
        if result.truncated {
            self.truncated_results += 1;
        }
        match termination {
            QueryTermination::Complete => self.complete_results += 1,
            QueryTermination::Cancelled => self.partial_results += 1,
            QueryTermination::Partial(reason)
            | QueryTermination::BudgetExhausted(reason)
            | QueryTermination::Failed(reason) => {
                self.partial_results += 1;
                self.partial_reasons.insert(reason);
            }
        }
        self.scanned_files += result.work.scanned_files;
        self.scanned_source_bytes += result.work.scanned_source_bytes;
        self.examined_candidates += result.work.examined_candidates;
    }

    fn termination(
        &self,
        targets: usize,
        native_failure: Option<QueryTermination>,
        provider_panicked: bool,
    ) -> QueryTermination {
        if let Some(failure) = native_failure {
            return failure;
        }
        if provider_panicked {
            return QueryTermination::Failed("native_call_provider_panicked".to_owned());
        }
        if self.complete_results == targets && self.partial_results == 0 {
            return QueryTermination::Complete;
        }
        if self.cancelled_results > 0 {
            return QueryTermination::Cancelled;
        }
        if self.truncated_results > 0 {
            return QueryTermination::BudgetExhausted("call_relation_limit".to_owned());
        }
        let reason = match (self.partial_reasons.len(), self.partial_reasons.first()) {
            (1, Some(reason)) => reason.clone(),
            _ => "call_relation_or_workspace_coverage_incomplete".to_owned(),
        };
        QueryTermination::Partial(reason)
    }
}

fn resolve_batch(
    arguments: &Arguments,
    items: Vec<Selector>,
    resolve: impl Fn(&Arguments) -> Result<Vec<brokk_bifrost_core::analyzer::CodeUnit>, Box<dyn Error>>,
) -> (Vec<Value>, Vec<brokk_bifrost_core::analyzer::CodeUnit>, Vec<usize>) {
    let mut rows = Vec::with_capacity(items.len());
    let mut targets = Vec::with_capacity(items.len());
    let mut slots = Vec::new();
    for (index, item) in items.into_iter().enumerate() {
        let mut row = json!({"index": index, "target_id": item.target_id, "file": item.file});
        let request = Arguments {
            target_id: Some(item.target_id),
            file: Some(item.file),
            ..arguments.clone()
        };
        match resolve(&request) {
            Ok(mut units) if units.len() == 1 => {
                slots.push(index);
                targets.push(units.remove(0));
            }
            Ok(_) => row["error"] = json!("ambiguous declaration"),
            Err(error) => row["error"] = json!(error.to_string()),
        }
        rows.push(row);
    }
    (rows, targets, slots)
}

fn batch_document(rows: Vec<Value>, snapshot: &str) -> Result<Value, Box<dyn Error>> {
    let mut models = rows
        .iter()
        .filter_map(|row| row.get("result"))
        .map(|doc| &doc["provider_run"]["semantic_model_sha256"]);
    let model = models.next().cloned().unwrap_or(Value::Null);
    if models.any(|next| next != &model) {
        return Err("inconsistent call batch models".into());
    }
    Ok(
        json!({"schema":"rqg.graph.calls_batch.v1","sha256":snapshot,
        "provider_run":{"semantic_model_sha256":model},"items":rows}),
    )
}

fn execute(
    arguments: Arguments, batch: Option<Vec<Selector>>, mut partitions: Option<Value>,
    plan: Option<Vec<Direction>>,
) -> Result<Value, Box<dyn Error>> {
    if let Some(file) = arguments.file.as_deref() {
        validate_relative_path(file)?;
    }

    let project = FilesystemProject::new(arguments.repository.clone())?;
    let (files, omissions) = project.all_files_with_omissions()?;
    let store = crate::query_store(project.root());
    let project: Arc<dyn Project> = Arc::new(project);
    let workspace = open_workspace_with_progress(Arc::clone(&project), AnalyzerConfig::default())?;
    let analyzer = workspace.analyzer();
    let adapter = FactsAdapter::new(analyzer);
    let resolve = |request: &Arguments| resolve_target(&adapter, analyzer, &files, request);
    let source_snapshot = crate::source_snapshot_for_query(project.as_ref())?;
    let source_hashes = source_snapshot
        .files
        .iter()
        .map(|file| (file.path.clone(), file.sha256.clone()))
        .collect::<BTreeMap<_, _>>();

    let serial = |direction: Direction, targets: &[brokk_bifrost_core::analyzer::CodeUnit]| {
        let mut results = Vec::with_capacity(targets.len());
        for target in targets {
            let result = catch_unwind(AssertUnwindSafe(|| match direction {
                Direction::Incoming => {
                    adapter.incoming_calls(target, arguments.max_files, arguments.max_sites)
                }
                Direction::Outgoing => adapter.outgoing_calls(target, arguments.max_sites),
            }));
            match result {
                Ok(result) => results.push(result),
                Err(_) => results.push(CallRelationResult {
                    diagnostics: vec![CallRelationDiagnostic::analysis_failed(
                        format!(
                            "Bifrost call relation provider panicked for {}",
                            target.fq_name()
                        ),
                        target.fq_name().to_string(),
                        "provider_panic".to_owned(),
                    )],
                    ..CallRelationResult::default()
                }),
            }
        }

        results
    };

    let coverage = crate::interactive_reads::session_workspace_coverage(
        &workspace, &adapter, &source_snapshot, &files, !omissions.is_empty(),
    )?;
    let unsupported_files = coverage.unsupported;
    let workspace_has_gaps = !omissions.is_empty() || unsupported_files > 0 || coverage.partial;
    let render = |direction: Direction, targets: &[brokk_bifrost_core::analyzer::CodeUnit],
                  facts: Vec<CallRelationResult>,
                  mut shared: Option<Option<crate::entry_coverage::EntryReferences>>|
     -> Result<Value, Box<dyn Error>> {
        let mut results: Vec<_> = targets.iter().zip(facts).collect();
        let relation_panics = crate::provider_panic_diagnostics();
        let mut budget = BTreeMap::new();
        if direction == Direction::Incoming {
            budget.insert("max_files".to_owned(), arguments.max_files as u64);
        } else {
            budget.insert("max_files".to_owned(), 1);
        }
        budget.insert("max_sites".to_owned(), arguments.max_sites as u64);

        let mut target_rows = Vec::with_capacity(targets.len());
        let mut target_coverage = Vec::with_capacity(targets.len());
        let mut entry_coverage = Vec::with_capacity(targets.len());
        let mut return_sources = Vec::new();
        let mut call_rows = Vec::new();
        let mut external_terminal_rows = Vec::new();
        let mut diagnostic_rows = Vec::new();
        let mut summary = CallSummary::default();
        let mut proven_sites = 0usize;
        let mut unproven_sites = 0usize;

        let entry_cancellation = CancellationToken::default();
        let entries = EntryEvidence::new(&workspace, &source_snapshot, &entry_cancellation);
        let mut entry_budget = SemanticBudget::default();
        let mut entry_request = SemanticRequest::new(&mut entry_budget, &entry_cancellation);
        for (target, result) in &mut results {
            // Populate the existing formal binding fields before serialization.
            // The same binder powers call_semantics witnesses; this keeps the
            // native calls.v1 rows and semantic witnesses on one algorithm.
            let binding_evidence = bind_call_sites_with_evidence(analyzer, &mut result.sites);
            let (return_diagnostics, witnesses) = {
                let _scope = brokk_bifrost_core::profiling::scope("rqg.calls.return_projection");
                call_return_projection(&workspace, &result.sites)
            };
            for witness in witnesses {
                let snapshot_match = source_hashes.get(&witness.caller_path)
                    == Some(&witness.caller_sha256)
                    && source_hashes.get(&witness.callee_path) == Some(&witness.callee_sha256);
                let mut row = serde_json::to_value(witness)?;
                row["snapshot_match"] = json!(snapshot_match);
                return_sources.push(row);
            }
            // Return-source MAY/UNKNOWN stays in diagnostics without downgrading
            // the call-relation query. Relation-path consumers reason over the
            // call frontier, not the independent normal-return value-flow frontier.
            let target_record = crate::declaration_record(target, analyzer);
            target_rows.push(target_record);
            let inventory = inventory_label(result, direction);
            let termination = query_termination(
                result,
                direction,
                workspace_has_gaps,
                !relation_panics.is_empty(),
            );
            let written_caller_complete = inventory == "complete"
                && termination == QueryTermination::Complete
                && result.proof_authority == UsageProofAuthority::Native;
            let references = if direction == Direction::Incoming
                && !written_caller_complete
                && target.is_callable()
            {
                shared.take().unwrap_or_else(|| {
                    entry_references(analyzer, target, arguments.max_files, arguments.max_sites)
                })
            } else {
                None
            };
            let (entry, _) = entries.coverage(
                target,
                inventory,
                written_caller_complete,
                references.as_ref(),
                &mut entry_request,
            );
            entry_coverage.push(entry);
            target_coverage.push(json!({
                "target_id": target.declaration_id().to_string(),
                "proof_authority": proof_authority_label(result.proof_authority),
                "caller_inventory": inventory,
                "termination": &termination,
                "truncated": result.truncated,
                "cancelled": result.cancelled,
            }));
            summary.record(result, inventory, termination);
            for (site, binding) in result.sites.iter().zip(&binding_evidence) {
                match site.proof {
                    UsageProof::Proven => proven_sites += 1,
                    UsageProof::Unproven => unproven_sites += 1,
                }
                let path = site.file.rel_path().to_string_lossy().into_owned();
                call_rows.push(call_site_record(
                    site,
                    source_hashes.get(&path).map(String::as_str),
                    analyzer,
                    result.proof_authority,
                    binding,
                ));
            }
            for (file, range) in &result.external_terminal_sites {
                let path = file.rel_path().to_string_lossy().into_owned();
                external_terminal_rows.push(json!({
                    "source_path": path,
                    "source_sha256": source_hashes.get(&path),
                    "language": file.language().config_label(),
                    "call_range": crate::source_range(range),
                    "target_status": "external_terminal_without_workspace_declaration",
                }));
            }
            diagnostic_rows.extend(result.diagnostics.iter().map(diagnostic_record));
            diagnostic_rows.extend(return_diagnostics.into_iter().map(|diagnostic| {
                serde_json::to_value(diagnostic)
                    .expect("CallDiagnostic always serializes to the frozen schema")
            }));
            for (site, evidence) in result.sites.iter().zip(&binding_evidence) {
                diagnostic_rows.extend(
                    rqg_graph::call_binding_diagnostics(
                        &site.file.rel_path().to_string_lossy(),
                        &site.callee.fq_name(),
                        site.range.into(),
                        evidence,
                    )
                    .into_iter()
                    .map(|diagnostic| {
                        serde_json::to_value(diagnostic)
                            .expect("CallDiagnostic always serializes to the frozen schema")
                    }),
                );
            }
        }

        sort_projection_rows(&mut call_rows, &mut external_terminal_rows, &mut target_rows);

        // 已解析的唯一 caller 自带真实文件；FQN 查询无需额外文件开关。
        let native_semantics: Option<Value> = if direction == Direction::Outgoing {
            let _scope = brokk_bifrost_core::profiling::scope("rqg.calls.native_projection");
            #[cfg(feature = "flow")]
            {
                Some(match targets {
                    [target] => crate::native_semantics_cli::query_projection(
                        &workspace,
                        target.source(),
                        &source_snapshot,
                        Some((target, arguments.max_sites)),
                    ),
                    _ => json!({"outcome":"ambiguous_caller_declaration", "procedures":[]}),
                })
            }
            #[cfg(not(feature = "flow"))]
            return Err("outgoing calls requires the Graph 'flow' feature".into());
        } else {
            None
        };
        #[cfg(feature = "flow")]
        let native_failure = native_semantics
            .as_ref()
            .and_then(crate::native_semantics_cli::query_failure);
        #[cfg(not(feature = "flow"))]
        let native_failure: Option<QueryTermination> = None;
        let provider_panics = crate::provider_panic_diagnostics();
        let query_termination = summary.termination(
            results.len(),
            native_failure,
            !provider_panics.is_empty(),
        );
        let status = match &query_termination {
            QueryTermination::Complete => "complete",
            QueryTermination::BudgetExhausted(_) => "partial",
            QueryTermination::Cancelled => "partial",
            QueryTermination::Partial(_) => "partial",
            QueryTermination::Failed(_) => "failed",
        };
        let query_scope = format!(
            "calls:{}:{}",
            direction.label(),
            targets
                .iter()
                .map(|target| target.declaration_id().to_string())
                .collect::<Vec<_>>()
                .join(","),
        );
        let provider_run = ProviderRun::capture(
            project.as_ref(),
            &AnalyzerConfig::default(),
            store.clone(),
            query_scope,
            QueryBudget { limits: budget },
            query_termination,
            None,
            None,
        )
        .with_semantic_models(&workspace);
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

        let mut document = json!({
            "schema": "rqg.graph.calls.v1",
            "provider": "bifrost-native-call-relations",
            "provider_version": rqg_graph::provenance::BIFROST_VERSION,
            "provider_commit": rqg_graph::provenance::BIFROST_COMMIT,
            "status": status,
            "direction": direction.label(),
            "proof_authority": results.iter().map(|(_, result)| proof_authority_label(result.proof_authority)).collect::<std::collections::BTreeSet<_>>(),
            "targets": target_rows,
            "target_coverage": target_coverage,
            "entry_coverage": entry_coverage,
            "return_sources": return_sources,
            "workspace": {
                "files_total": files.len(),
                "files_omitted": omission_rows.len(),
                "files_unsupported": unsupported_files,
                "has_coverage_gaps": workspace_has_gaps,
                "provider_panics": provider_panics.len(),
            },
            "query": {
                "completion": status,
                "targets_queried": results.len(),
                "targets_complete": summary.complete_results,
                "targets_partial": summary.partial_results,
                "targets_truncated": summary.truncated_results,
                "targets_cancelled": summary.cancelled_results,
                "caller_inventory": {
                    "complete": summary.caller_inventory_complete,
                    "incomplete": summary.caller_inventory_incomplete,
                    "unknown": summary.caller_inventory_unknown,
                    "not_applicable": direction == Direction::Outgoing,
                },
                "scanned_files": summary.scanned_files,
                "scanned_source_bytes": summary.scanned_source_bytes,
                "examined_candidates": summary.examined_candidates,
            },
            "workspace_calls": {
                "call_sites": call_rows.len(),
                "proven": proven_sites,
                "unproven": unproven_sites,
                "external_terminal_sites": external_terminal_rows.len(),
            },
            "calls": call_rows,
            "external_terminal_sites": external_terminal_rows,
            "diagnostics": diagnostic_rows,
            "provider_run": provider_run,
            "source_snapshot": source_snapshot_record,
            "provider_panics": provider_panics,
            "omissions": omission_rows,
        });
        if let Some(native_semantics) = native_semantics {
            document["native_semantics"] = native_semantics;
        }
        Ok(document)
    };
    let Some(items) = batch else {
        let targets = resolve(&arguments)?;
        return render(arguments.direction, &targets, serial(arguments.direction, &targets), None);
    };
    let (mut rows, targets, slots) = resolve_batch(&arguments, items, resolve);
    let scope = partitions.as_ref().and_then(|request| request["scope"].as_str()).map(str::to_owned);
    let partition_scope = scope.as_deref();
    let opaque = partitions.as_ref().is_some_and(|request| request["encoding"] == "opaque-json-v1");
    let mut prior = partitions.as_mut().and_then(|request| request["items"].as_array_mut())
        .filter(|prior| prior.len() == rows.len());
    let read_context = if prior.is_some() && partition_scope.is_some()
        && crate::plain_source_session(project.root())?
        && source_snapshot.coverage.listing_complete
    {
        let mut context = crate::interactive_reads::Context::new(project.root(), &source_snapshot, &workspace, &coverage);
        context.opaque = opaque;
        Some(context)
    } else {
        None
    };
    let direction_at = |slot: usize| plan.as_ref().map_or(arguments.direction, |dirs| dirs[slot]);
    let selectors = slots.iter().map(|&index| json!(["outgoing", rows[index]["file"], rows[index]["target_id"]]))
        .collect::<Vec<_>>();
    let recording = brokk_bifrost_analysis::analyzer::i_analyzer::read_attribution_records_reads(
        || analyzer.read_ledger_attached(),
    );
    let pending = slots.iter().zip(&selectors).map(|(&index, selector)| {
        let old = prior.as_deref_mut()?.get_mut(index)?.take();
        if old.is_null() || recording {
            return None;
        }
        let expected = (direction_at(index) == Direction::Outgoing).then_some(selector);
        read_context.as_ref()?.prepare(expected, partition_scope?, old)
    }).collect::<Vec<_>>();
    let capture_partitions = read_context.as_ref().is_some_and(|context| context.committed_tree.is_some());
    let outgoing = |index: usize| {
        if let Some(item) = &pending[index]
            && let Some(context) = &read_context
            && let Some(document) = context.replay_outgoing(&selectors[index], item)
        {
            return Ok(document);
        }
        let target = std::slice::from_ref(&targets[index]);
        let execute = || render(Direction::Outgoing, target, serial(Direction::Outgoing, target), None);
        if let Some(context) = &read_context && let Some(scope) = partition_scope {
            context.capture(selectors[index].clone(), scope, "outgoing_partition", execute, true)
        } else {
            execute()
        }
    };
    #[cfg(feature = "flow")]
    let concurrent = if !capture_partitions
        && ((plan.is_none() && arguments.direction == Direction::Outgoing) || read_context.is_some())
        && let Some(memo) = crate::dependency_frontier::active_memo()
    {
        let mut order: Vec<_> = (0..targets.len()).collect();
        if plan.is_some() {
            order.sort_by_key(|&index| {
                // Admission still runs for all incoming requests, even with
                // a valid receipt. Do not postpone it behind cheap replays.
                let incoming = direction_at(slots[index]) == Direction::Incoming;
                let reads = pending[index].as_ref().map_or(usize::MAX, |p| p.key_count);
                std::cmp::Reverse((incoming, reads))
            });
        }
        let answers = crate::dependency_frontier::map(targets.len(), analyzer, memo, read_context.is_some(), |task| {
            let index = order[task];
            if direction_at(slots[index]) == Direction::Outgoing {
                return outgoing(index).map_err(|error| error.to_string());
            }
            let target = std::slice::from_ref(&targets[index]);
            let mut incoming = crate::interactive_reads::Incoming::new(
                read_context.as_ref().zip(partition_scope), target, std::slice::from_ref(&pending[index]),
                arguments.max_files, arguments.max_sites,
            );
            let facts = adapter.incoming_with_evidence(
                target, arguments.max_files, arguments.max_sites, Some(&mut incoming),
            );
            if facts.len() != 1 {
                return Err("incomplete incoming call".to_owned());
            }
            // A semantic omission is a finished, partial projection. Keep
            // its original status. Retry operational failures as a batch.
            if facts[0].cancelled || facts[0].diagnostics.iter().any(|d| !matches!(d.code,
                CallRelationDiagnosticCode::CandidatesOmitted | CallRelationDiagnosticCode::TargetsAmbiguous))
            {
                return Err("incoming query requires batch fallback".to_owned());
            }
            let (references, _) = incoming.take(0);
            render(Direction::Incoming, target, facts, references).map_err(|error| error.to_string())
        });
        answers.map(|documents| {
            let mut result = order.into_iter().zip(documents).collect::<Vec<_>>();
            result.sort_unstable_by_key(|(index, _)| *index);
            result.into_iter().map(|(_, doc)| doc).collect::<Vec<_>>()
        })
    } else {
        None
    };
    #[cfg(not(feature = "flow"))]
    let concurrent: Option<Vec<Result<Value, String>>> = None;

    if plan.is_some() && concurrent.is_none() {
        // Speculation cannot replace the ordinary fallback on cancellation,
        // incomplete work or when the caller needs newly captured receipts.
        if !crate::provider_panic_diagnostics().is_empty() {
            return Err("provider panic in trace schedule".into());
        }
        return Ok(json!({"schema":"rqg.graph.calls_batch.v1","sha256":source_snapshot.sha256,
            "deferred":true,"items":[]}));
    }
    if let Some(documents) = concurrent {
        for (index, document) in slots.into_iter().zip(documents) {
            match document {
                Ok(document) => rows[index]["result"] = document,
                Err(error) => rows[index]["error"] = json!(error),
            }
        }
    } else if read_context.is_some() && arguments.direction == Direction::Outgoing {
        for (position, index) in slots.into_iter().enumerate() {
            match outgoing(position) {
                Ok(document) => rows[index]["result"] = document,
                Err(error) => rows[index]["error"] = json!(error.to_string()),
            }
        }
    } else {
        let mut incoming = crate::interactive_reads::Incoming::new(
            read_context.as_ref().zip(partition_scope), &targets, &pending,
            arguments.max_files, arguments.max_sites,
        );
        let facts = match arguments.direction {
            Direction::Incoming if !targets.is_empty() => catch_unwind(AssertUnwindSafe(|| {
                adapter.incoming_with_evidence(
                    &targets, arguments.max_files, arguments.max_sites, Some(&mut incoming),
                )
            }))
            .unwrap_or_else(|_| {
                incoming.clear();
                serial(arguments.direction, &targets)
            }),
            _ => serial(arguments.direction, &targets),
        };
        if facts.len() != targets.len() {
            return Err("incomplete call batch".into());
        }
        for (position, ((&index, target), fact)) in slots.iter().zip(&targets).zip(facts).enumerate() {
            let (references, receipt) = incoming.take(position);
            let mut document = match render(arguments.direction, std::slice::from_ref(target), vec![fact], references) {
                Ok(document) => document,
                Err(error) => {
                    rows[index]["error"] = json!(error.to_string());
                    continue;
                }
            };
            if let Some(receipt) = receipt && crate::provider_panic_diagnostics().is_empty() {
                document["rqg_interactive_read_receipt"] = receipt;
            }
            rows[index]["result"] = document;
        }
    }
    batch_document(rows, &source_snapshot.sha256)
}
