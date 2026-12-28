use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::sync::Arc;

use brokk_bifrost_analysis::analyzer::IAnalyzer;
use brokk_bifrost_analysis::analyzer::usages::call_binding::{
    CallBindingKind, CallBindingReport, CallBindingTarget, CallReceiverBinding, call_binding_report,
};
use brokk_bifrost_analysis::analyzer::usages::call_relations::{
    CallBindingCache, CallBindingStatus, CallRelationResult, CallRelationWork,
    CallerInventoryCoverage, bind_call_site_arguments, formal_owner_for_callee,
    python_first_formal_is_bound,
};
use brokk_bifrost_analysis::analyzer::usages::call_shape::{CallShapeReport, call_shapes_in_file};
use brokk_bifrost_analysis::analyzer::usages::get_definition::{
    call_sites::{call_reference_ranges_in_tree, call_site_syntax_for_reference},
    parse_tree_for_language,
};
use brokk_bifrost_analysis::analyzer::usages::{
    CallRelationDiagnostic, CallRelationDiagnosticCode, CallSite, UsageProof, UsageProofAuthority,
};
use brokk_bifrost_core::analyzer::{CodeUnit, ProjectFile, Range};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

use crate::facts::FactsAdapter;
use crate::provenance::{EvidenceEnvelope, ProviderRun, SourceSnapshot};

#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum CallDirection {
    Outgoing,
    Incoming,
}

#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum CallTargetCertainty {
    Must,
    May,
}

#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum CallUsageProof {
    Proven,
    Unproven,
}

#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum CallProofAuthority {
    Native,
    Legacy,
}

#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum CallCallerInventoryCoverage {
    Unknown,
    Complete,
    Incomplete,
}

#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum ArgumentBindingStatus {
    Complete,
    Unavailable,
}

#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq)]
pub struct CallSourceRange {
    pub start_byte: usize,
    pub end_byte: usize,
    pub start_line: usize,
    pub end_line: usize,
}

impl From<Range> for CallSourceRange {
    fn from(range: Range) -> Self {
        Self {
            start_byte: range.start_byte,
            end_byte: range.end_byte,
            start_line: range.start_line,
            end_line: range.end_line,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct ArgumentBindingWitness {
    pub range: CallSourceRange,
    pub name: Option<String>,
    pub position: Option<usize>,
    pub formal_index: Option<usize>,
    pub formal_name: Option<String>,
    pub variadic: bool,
    pub spread: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct FormalBindingWitness {
    pub file: String,
    pub formal_index: usize,
    pub formal_name: Option<String>,
    pub range: CallSourceRange,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct CallBindingIssueWitness {
    pub kind: Option<String>,
    pub mapping: String,
    pub reason: Option<String>,
    pub range: CallSourceRange,
    pub actual_index: Option<usize>,
    pub actual_name: Option<String>,
    pub formal_index: Option<usize>,
    pub formal_name: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct ReceiverBindingWitness {
    pub kind: String,
    pub mapping: String,
    pub formal_name: Option<String>,
    pub range: CallSourceRange,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct CallBindingEvidence {
    pub status: ArgumentBindingStatus,
    pub coverage: String,
    pub actual_count: usize,
    pub bound_count: usize,
    pub defaulted_formals: Vec<FormalBindingWitness>,
    pub missing_required_formals: Vec<FormalBindingWitness>,
    pub receiver: Option<ReceiverBindingWitness>,
    pub issues: Vec<CallBindingIssueWitness>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct CallWitness {
    pub call_site_id: String,
    pub file: String,
    pub range: CallSourceRange,
    pub callee_range: CallSourceRange,
    pub receiver: Option<CallSourceRange>,
    pub caller_id: String,
    pub caller_symbol: String,
    pub caller_signature: Option<String>,
    pub callee_id: String,
    pub callee_symbol: String,
    pub callee_signature: Option<String>,
    pub syntax_kind: String,
    pub proof: CallUsageProof,
    pub target_certainty: CallTargetCertainty,
    pub argument_binding: ArgumentBindingStatus,
    pub arguments: Vec<ArgumentBindingWitness>,
    pub binding_evidence: CallBindingEvidence,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct CallSourceAnchor {
    pub file: String,
    pub range: CallSourceRange,
    pub reason: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct CallFrontier {
    pub argument_shape: Option<String>,
    pub call_site_id: String,
    pub callee: String,
    pub callee_range: CallSourceRange,
    pub caller_id: String,
    pub caller_symbol: String,
    pub candidate_count: usize,
    pub file: String,
    pub kind: String,
    pub range: CallSourceRange,
    pub reason: String,
    pub receiver: Option<CallSourceRange>,
    pub syntax_kind: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct CallDiagnostic {
    pub code: String,
    pub message: String,
    pub context: String,
    pub reason_kind: Option<String>,
    pub semantic_count: Option<usize>,
}

#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq)]
pub struct CallAnalysisWork {
    pub scanned_files: usize,
    pub scanned_source_bytes: usize,
    pub examined_candidates: usize,
}

impl From<CallRelationWork> for CallAnalysisWork {
    fn from(work: CallRelationWork) -> Self {
        Self {
            scanned_files: work.scanned_files,
            scanned_source_bytes: work.scanned_source_bytes,
            examined_candidates: work.examined_candidates,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct CallSemanticsEvidence {
    pub direction: CallDirection,
    pub witnesses: Vec<CallWitness>,
    pub frontiers: Vec<CallFrontier>,
    pub frontier_diagnostics: Vec<CallDiagnostic>,
    pub callsite_inventory_complete: bool,
    pub external_terminal_sites: Vec<CallSourceAnchor>,
    pub diagnostics: Vec<CallDiagnostic>,
    pub caller_inventory: CallCallerInventoryCoverage,
    pub proof_authority: CallProofAuthority,
    pub truncated: bool,
    pub cancelled: bool,
    pub work: CallAnalysisWork,
}

/// Project native binding evidence into the existing calls.v1 diagnostic
/// vocabulary. This keeps the CLI schema stable while exposing defaulted and
/// missing-required formal witnesses plus explicit incomplete/unknown reasons.
pub fn call_binding_diagnostics(
    file: &str,
    callee: &str,
    call_range: CallSourceRange,
    evidence: &CallBindingEvidence,
) -> Vec<CallDiagnostic> {
    let mut diagnostics = Vec::new();
    if matches!(evidence.coverage.as_str(), "unknown" | "unsupported") {
        diagnostics.push(CallDiagnostic {
            code: "argument_binding_unavailable".to_owned(),
            message: "The actual-to-formal argument binding could not be proven.".to_owned(),
            context: format!(
                "{file}:{}-{} -> {callee}",
                call_range.start_line, call_range.end_line
            ),
            reason_kind: evidence
                .issues
                .first()
                .and_then(|issue| issue.reason.clone())
                .or_else(|| Some("argument_binding_unavailable".to_owned())),
            semantic_count: None,
        });
    } else if evidence.coverage != "exhaustive" {
        if evidence.issues.is_empty() {
            diagnostics.push(CallDiagnostic {
                code: "argument_binding_incomplete".to_owned(),
                message: "The call's actual/formal binding partition is incomplete.".to_owned(),
                context: format!(
                    "{file}:{}-{} -> {callee}",
                    call_range.start_line, call_range.end_line
                ),
                reason_kind: Some("binding_coverage_incomplete".to_owned()),
                semantic_count: None,
            });
        } else {
            diagnostics.extend(evidence.issues.iter().map(|issue| {
                CallDiagnostic {
                    code: "argument_binding_incomplete".to_owned(),
                    message:
                        "One or more call arguments could not be mapped to a formal parameter."
                            .to_owned(),
                    context: format!(
                        "{file}:{}-{} -> {callee}",
                        issue.range.start_line, issue.range.end_line
                    ),
                    reason_kind: issue.reason.clone(),
                    semantic_count: None,
                }
            }));
        }
    }
    diagnostics.extend(
        evidence
            .defaulted_formals
            .iter()
            .map(|formal| CallDiagnostic {
                code: "defaulted_formal_witness".to_owned(),
                message: "A formal parameter is satisfied by its declared default expression."
                    .to_owned(),
                context: format!(
                    "{file}:{}-{} -> {callee}.{} (formal_index={}); default at {}:{}-{}",
                    call_range.start_line,
                    call_range.end_line,
                    formal.formal_name.as_deref().unwrap_or("<unnamed>"),
                    formal.formal_index,
                    formal.file,
                    formal.range.start_line,
                    formal.range.end_line,
                ),
                reason_kind: Some("default_argument".to_owned()),
                semantic_count: None,
            }),
    );
    diagnostics.extend(
        evidence
            .missing_required_formals
            .iter()
            .map(|formal| CallDiagnostic {
                code: "missing_required_argument".to_owned(),
                message: "A required formal parameter has no supplied actual argument.".to_owned(),
                context: format!(
                    "{file}:{}-{} -> {callee}.{} (formal_index={})",
                    formal.range.start_line,
                    formal.range.end_line,
                    formal.formal_name.as_deref().unwrap_or("<unnamed>"),
                    formal.formal_index,
                ),
                reason_kind: Some("missing_required_formal".to_owned()),
                semantic_count: None,
            }),
    );
    diagnostics
}

/// Query Bifrost's native call-relation provider and retain its proof tiers.
/// A target is MUST only for a unique, proven Native result; Legacy,
/// unproven, ambiguous, truncated and cancelled answers never become MUST.
pub fn outgoing_call_witnesses(
    analyzer: &dyn IAnalyzer,
    caller: &CodeUnit,
    max_sites: usize,
    source_snapshot: SourceSnapshot,
    provider_run: ProviderRun,
) -> EvidenceEnvelope<CallSemanticsEvidence> {
    let result = FactsAdapter::new(analyzer).outgoing_calls(caller, max_sites);
    build_call_evidence(
        analyzer,
        result,
        CallDirection::Outgoing,
        Some(caller),
        max_sites,
        source_snapshot,
        provider_run,
    )
}

/// Query Bifrost's native incoming-call provider without treating an
/// incomplete caller inventory as proof that no other callers exist.
pub fn incoming_call_witnesses(
    analyzer: &dyn IAnalyzer,
    target: &CodeUnit,
    max_files: usize,
    max_sites: usize,
    source_snapshot: SourceSnapshot,
    provider_run: ProviderRun,
) -> EvidenceEnvelope<CallSemanticsEvidence> {
    let result = FactsAdapter::new(analyzer).incoming_calls(target, max_files, max_sites);
    build_call_evidence(
        analyzer,
        result,
        CallDirection::Incoming,
        None,
        max_sites,
        source_snapshot,
        provider_run,
    )
}

/// Bind the actual arguments of an existing call-relation result in place.
///
/// The public `calls` CLI and the richer call-witness API share this exact
/// operation, so serialized call rows cannot silently omit bindings that the
/// semantic witness layer already knows how to establish.
pub fn bind_call_sites(analyzer: &dyn IAnalyzer, sites: &mut [CallSite]) -> Vec<CallBindingStatus> {
    bind_call_sites_with_evidence(analyzer, sites)
        .into_iter()
        .map(|evidence| match evidence.status {
            ArgumentBindingStatus::Complete => CallBindingStatus::Complete,
            ArgumentBindingStatus::Unavailable => CallBindingStatus::Unavailable,
        })
        .collect()
}

/// Bind actuals and retain the complete call-binding report for each site.
/// The report is produced by Bifrost's shared CallBindingReport pipeline, so
/// defaulted formals, required omissions, receivers and spread uncertainty use
/// the same formal-slot matcher as the native call relation.
pub fn bind_call_sites_with_evidence(
    analyzer: &dyn IAnalyzer,
    sites: &mut [CallSite],
) -> Vec<CallBindingEvidence> {
    let mut cache = CallBindingCache::default();
    let mut shapes_by_file = BTreeMap::<String, Vec<CallShapeReport>>::new();
    sites
        .iter_mut()
        .map(|site| {
            let status = bind_call_site_arguments(analyzer, site, &mut cache);
            let report =
                call_binding_report_for_site(analyzer, site, &mut cache, &mut shapes_by_file);
            report.map_or_else(
                || unavailable_binding_evidence(status, site),
                |report| binding_evidence_from_report(status, report),
            )
        })
        .collect()
}

fn call_binding_report_for_site(
    analyzer: &dyn IAnalyzer,
    site: &CallSite,
    cache: &mut CallBindingCache,
    shapes_by_file: &mut BTreeMap<String, Vec<CallShapeReport>>,
) -> Option<CallBindingReport> {
    let path = relative_path(&site.file);
    if !shapes_by_file.contains_key(&path) {
        let shapes = analyzer
            .structural_fact_providers()
            .into_iter()
            .find(|provider| provider.structural_language() == site.file.language())
            .and_then(|provider| provider.structural_facts(&site.file))
            .map(|facts| call_shapes_in_file(&facts, &site.file, facts.nodes().len()))
            .unwrap_or_default();
        shapes_by_file.insert(path.clone(), shapes);
    }
    let shape = shapes_by_file
        .get(&path)?
        .iter()
        .find(|shape| shape.outcome.range == site.range)?
        .clone();

    let target = match formal_owner_for_callee(analyzer, &site.callee) {
        None => CallBindingTarget::Unresolved,
        Some((formal_owner, constructor_binding)) => {
            let Some(layout) = cache.formal_layout(analyzer, &formal_owner, shape.arguments.len())
            else {
                return Some(call_binding_report(
                    analyzer,
                    &site.file,
                    &shape,
                    CallBindingTarget::FormalsUnrecorded { unit: formal_owner },
                    None,
                ));
            };
            let Some(bind_first) = python_first_formal_is_bound(
                analyzer,
                &site.file,
                site.receiver,
                &formal_owner,
                &layout,
                cache,
                constructor_binding,
            ) else {
                return Some(call_binding_report(
                    analyzer,
                    &site.file,
                    &shape,
                    CallBindingTarget::ReceiverBindingUnsupported { unit: formal_owner },
                    None,
                ));
            };
            let receiver = if constructor_binding {
                CallReceiverBinding::Implicit {
                    declared_first_ordinary: true,
                }
            } else if let Some(range) = site.receiver {
                if site.file.language() == brokk_bifrost_core::analyzer::Language::Python
                    && !bind_first
                {
                    CallReceiverBinding::Absent
                } else {
                    let declared_first_ordinary = site.file.language()
                        == brokk_bifrost_core::analyzer::Language::Python
                        && bind_first
                        && !layout.slots.iter().any(|slot| slot.receiver);
                    CallReceiverBinding::Actual {
                        range,
                        declared_first_ordinary,
                    }
                }
            } else {
                CallReceiverBinding::Absent
            };
            if site.proof == UsageProof::Unproven {
                CallBindingTarget::ResolvedIncomplete {
                    unit: formal_owner,
                    layout,
                    receiver,
                }
            } else {
                CallBindingTarget::Resolved {
                    unit: formal_owner,
                    layout,
                    receiver,
                }
            }
        }
    };
    Some(call_binding_report(
        analyzer, &site.file, &shape, target, None,
    ))
}

/// Project Bifrost's candidate-specific normal-return bindings into the
/// existing calls.v1 diagnostic vocabulary. A return source is emitted only
/// when dispatch, the call-binding relation, and the callee return-flow row
/// are all proven and complete; every unavailable edge remains explicit.
#[derive(Debug, Clone, Serialize)]
pub struct CallReturnSourceWitness {
    pub caller_path: String,
    pub caller_sha256: String,
    pub call_range: CallSourceRange,
    pub caller_id: String,
    pub relation_callee_id: String,
    pub callee_procedure_id: u32,
    pub callee_declaration_segments: Vec<String>,
    pub callee_path: String,
    pub callee_sha256: String,
    pub port: String,
    pub result_range: CallSourceRange,
    pub return_range: CallSourceRange,
    pub source_range: CallSourceRange,
    pub dispatch_open: bool,
    pub evidence_id: u32,
}

pub fn call_return_diagnostics(
    workspace: &brokk_bifrost_analysis::analyzer::WorkspaceAnalyzer,
    sites: &[CallSite],
) -> Vec<CallDiagnostic> {
    call_return_projection(workspace, sites).0
}

pub fn call_return_projection(
    workspace: &brokk_bifrost_analysis::analyzer::WorkspaceAnalyzer,
    sites: &[CallSite],
) -> (Vec<CallDiagnostic>, Vec<CallReturnSourceWitness>) {
    use brokk_bifrost_analysis::CancellationToken;
    use brokk_bifrost_analysis::analyzer::WorkspaceAnalyzer;
    use brokk_bifrost_analysis::analyzer::semantic::ir::{
        EvidenceCompleteness, ProofStatus, SemanticEffect, ValueFlowKind,
    };
    use brokk_bifrost_analysis::analyzer::semantic::oracle::call::CallBinding;
    use brokk_bifrost_analysis::analyzer::semantic::oracle::model::{
        OracleCallContext, ProcedurePortKind,
    };
    use brokk_bifrost_analysis::analyzer::semantic::oracle::{DispatchOracle, ValueFlowOracle};
    use brokk_bifrost_analysis::analyzer::semantic::{SemanticBudget, SemanticRequest};
    use brokk_bifrost_analysis::analyzer::usages::get_definition::CallSyntaxKind;

    fn range_from_span(
        span: brokk_bifrost_analysis::analyzer::semantic::SourceSpan,
    ) -> CallSourceRange {
        CallSourceRange {
            start_byte: span.start_byte() as usize,
            end_byte: span.end_byte() as usize,
            start_line: span.start().line() as usize + 1,
            end_line: span.end().line() as usize + 1,
        }
    }

    fn unavailable(site: &CallSite, reason: &str) -> CallDiagnostic {
        CallDiagnostic {
            code: "return_source_unavailable".to_owned(),
            message: "The call result has no complete, proven callee return-source witness."
                .to_owned(),
            context: format!(
                "{}:{}-{} -> {}",
                relative_path(&site.file),
                site.range.start_line,
                site.range.end_line,
                site.callee.fq_name(),
            ),
            reason_kind: Some(reason.to_owned()),
            semantic_count: None,
        }
    }

    let workspace: &WorkspaceAnalyzer = workspace;
    let cancellation = CancellationToken::default();
    let source_evidence = crate::semantic_source::SemanticSourceEvidence::new(workspace, &cancellation);
    let oracle = workspace.semantic_oracle_provider();
    let mut artifacts =
        HashMap::<String, Arc<brokk_bifrost_analysis::analyzer::semantic::SemanticArtifact>>::new();
    let mut diagnostics = Vec::new();
    let mut witnesses = Vec::new();

    for site in sites {
        // A constructor result is an allocation/initialization result, not a
        // callee's ordinary return value. Super calls remain ordinary calls.
        if site.kind == CallSyntaxKind::Constructor {
            continue;
        }

        let file = relative_path(&site.file);
        let artifact = if let Some(artifact) = artifacts.get(&file) {
            Arc::clone(artifact)
        } else {
            let mut budget = SemanticBudget::default();
            let timing = brokk_bifrost_core::profiling::scope_with(|| "rqg.returns.materialize".to_owned());
            let outcome = workspace.materialize_program_semantics(
                &site.file,
                &mut SemanticRequest::new(&mut budget, &cancellation),
            );
            drop(timing);
            let Ok(outcome) = outcome else {
                diagnostics.push(unavailable(site, "caller_artifact_materialization_failed"));
                continue;
            };
            let Some(artifact) = outcome.available_value().cloned() else {
                diagnostics.push(unavailable(site, "caller_artifact_unavailable"));
                continue;
            };
            artifacts.insert(file.clone(), Arc::clone(&artifact));
            artifact
        };

        let mut matched_call = None;
        let mut ambiguous_call = false;
        for procedure in artifact.procedures() {
            let procedure_handle = artifact
                .procedure_handle(procedure.id())
                .expect("a materialized procedure has a scoped handle");
            for semantic_call in procedure.call_sites() {
                let Some(mapping) = procedure.source_mapping(semantic_call.source) else {
                    continue;
                };
                let span = mapping.locator.anchor().span();
                if span.start_byte() as usize != site.range.start_byte
                    || span.end_byte() as usize != site.range.end_byte
                {
                    continue;
                }
                if matched_call.is_some() {
                    ambiguous_call = true;
                    break;
                }
                matched_call = Some((
                    procedure_handle
                        .call_site_handle(semantic_call.id)
                        .expect("semantic call row has a scoped handle"),
                    semantic_call.result.is_some() || !semantic_call.normal_results.is_empty(),
                ));
            }
            if ambiguous_call {
                break;
            }
        }
        if ambiguous_call {
            diagnostics.push(unavailable(site, "caller_call_site_ambiguous"));
            continue;
        }
        let Some((call_handle, has_normal_result)) = matched_call else {
            diagnostics.push(unavailable(site, "caller_call_site_not_materialized"));
            continue;
        };
        if !has_normal_result {
            continue;
        }

        let mut budget = SemanticBudget::default();
        let timing = brokk_bifrost_core::profiling::scope_with(|| "rqg.returns.dispatch".to_owned());
        let dispatch_outcome = DispatchOracle::resolve_call(
            &oracle,
            &call_handle,
            &mut SemanticRequest::new(&mut budget, &cancellation),
        );
        drop(timing);
        let Ok(dispatch_outcome) = dispatch_outcome else {
            diagnostics.push(unavailable(site, "dispatch_query_failed"));
            continue;
        };
        let Some(dispatch) = dispatch_outcome.available_value() else {
            diagnostics.push(unavailable(site, "dispatch_answer_unavailable"));
            continue;
        };
        if dispatch.candidates().len() != 1 {
            diagnostics.push(unavailable(site, "dispatch_not_unique"));
            continue;
        }
        // A proven candidate can still have an open dispatch frontier. Its
        // return binding is retained as MAY, while the open frontier is also
        // published as UNKNOWN below; never promote that candidate to MUST.
        let dispatch_open =
            !dispatch.coverage().is_exhaustive() || !dispatch.boundaries().is_empty();
        let candidate = &dispatch.candidates()[0];
        if candidate.proof() != &ProofStatus::Proven
            || candidate.completeness() != &EvidenceCompleteness::Complete
        {
            diagnostics.push(unavailable(site, "dispatch_candidate_unproven"));
            continue;
        }

        let timing = brokk_bifrost_core::profiling::scope_with(|| "rqg.returns.binding".to_owned());
        let bindings_outcome = ValueFlowOracle::call_bindings(
            &oracle,
            &call_handle,
            candidate,
            &OracleCallContext::default(),
            &mut SemanticRequest::new(&mut budget, &cancellation),
        );
        drop(timing);
        let Ok(bindings_outcome) = bindings_outcome else {
            diagnostics.push(unavailable(site, "call_binding_query_failed"));
            continue;
        };
        let Some(bindings) = bindings_outcome.available_value() else {
            diagnostics.push(unavailable(site, "call_binding_answer_unavailable"));
            continue;
        };
        if !bindings.coverage().is_exhaustive() {
            diagnostics.push(unavailable(site, "call_binding_coverage_incomplete"));
            continue;
        }

        let Some(caller_sha256) = source_evidence.sha256(call_handle.procedure().artifact()) else {
            diagnostics.push(unavailable(site, "caller_source_identity_unverified"));
            continue;
        };
        let Some(callee_sha256) = source_evidence.sha256(candidate.target().artifact()) else {
            diagnostics.push(unavailable(site, "callee_source_identity_unverified"));
            continue;
        };
        let mut found_return_binding = false;
        let mut found_return_source = false;
        let mut source_incomplete = dispatch_open;
        for binding in bindings.bindings() {
            let CallBinding::NormalReturn {
                relation,
                formal,
                result,
            } = binding
            else {
                continue;
            };
            let return_port = formal.kind();
            let ordinal = match return_port {
                ProcedurePortKind::NormalReturn => None,
                ProcedurePortKind::IndexedNormalReturn { ordinal } => Some(ordinal),
                _ => continue,
            };
            found_return_binding = true;
            if !relation.record().is_proven_complete() {
                source_incomplete = true;
                continue;
            }

            let result_semantics = result.procedure().semantics();
            let Some(result_value) = result_semantics.value(result.id()) else {
                source_incomplete = true;
                continue;
            };
            let Some(result_mapping) = result_semantics.source_mapping(result_value.source) else {
                source_incomplete = true;
                continue;
            };
            let result_range = range_from_span(result_mapping.locator.anchor().span());
            let callee = candidate.target();
            let callee_semantics = callee.semantics();
            let callee_file = callee.artifact().key().path().as_str();

            let mut binding_has_source = false;
            for point in callee_semantics.points() {
                for event in point.events.iter() {
                    let SemanticEffect::ValueFlow { kind, source, .. } = &event.effect else {
                        continue;
                    };
                    let matches_port = match (kind, ordinal) {
                        (ValueFlowKind::Return, None) => true,
                        (ValueFlowKind::IndexedReturn { ordinal: 0 }, None) => true,
                        (ValueFlowKind::IndexedReturn { ordinal: actual }, Some(expected)) => {
                            *actual == expected
                        }
                        _ => false,
                    };
                    if !matches_port {
                        continue;
                    }
                    let Some(return_mapping) = callee_semantics.source_mapping(point.source) else {
                        source_incomplete = true;
                        continue;
                    };
                    let return_range = range_from_span(return_mapping.locator.anchor().span());
                    let Some(evidence) = callee_semantics.evidence_row(event.evidence) else {
                        source_incomplete = true;
                        continue;
                    };
                    if evidence.proof != ProofStatus::Proven
                        || evidence.completeness != EvidenceCompleteness::Complete
                    {
                        source_incomplete = true;
                        continue;
                    }
                    let Some(source_value) = callee_semantics.value(*source) else {
                        source_incomplete = true;
                        continue;
                    };
                    let Some(source_mapping) = callee_semantics.source_mapping(source_value.source)
                    else {
                        source_incomplete = true;
                        continue;
                    };
                    let source_range = range_from_span(source_mapping.locator.anchor().span());
                    let port_label = match return_port {
                        ProcedurePortKind::NormalReturn => "normal_return".to_owned(),
                        ProcedurePortKind::IndexedNormalReturn { ordinal } => {
                            format!("indexed_normal_return:{ordinal}")
                        }
                        _ => unreachable!("return port was filtered above"),
                    };
                    witnesses.push(CallReturnSourceWitness {
                        caller_path: file.clone(),
                        caller_sha256: caller_sha256.clone(),
                        call_range: site.range.into(),
                        caller_id: site.caller.declaration_id().to_string(),
                        relation_callee_id: site.callee.declaration_id().to_string(),
                        callee_procedure_id: callee.id().get(),
                        callee_declaration_segments: callee.semantics().locator().declaration().segments().iter()
                            .filter_map(|segment| segment.name().map(str::to_owned)).collect(),
                        callee_path: callee_file.to_owned(),
                        callee_sha256: callee_sha256.clone(),
                        port: port_label.clone(),
                        result_range: result_range.clone(),
                        return_range: return_range.clone(),
                        source_range: source_range.clone(),
                        dispatch_open,
                        evidence_id: event.evidence.get(),
                    });
                    diagnostics.push(CallDiagnostic {
                        code: "return_source_witness".to_owned(),
                        message: "The call result is bound to a proven callee normal-return source."
                            .to_owned(),
                        context: format!(
                            "{}:{}-{} -> {}; port={}; result={}:{}-{}; return_site={}:{}-{}; source={}:{}-{}",
                            file,
                            site.range.start_line,
                            site.range.end_line,
                            site.callee.fq_name(),
                            port_label,
                            file,
                            result_range.start_line,
                            result_range.end_line,
                            callee_file,
                            return_range.start_line,
                            return_range.end_line,
                            callee_file,
                            source_range.start_line,
                            source_range.end_line,
                        ),
                        reason_kind: Some(if dispatch_open {
                            format!("may_{port_label}")
                        } else {
                            port_label
                        }),
                        semantic_count: None,
                    });
                    found_return_source = true;
                    binding_has_source = true;
                }
            }
            if !binding_has_source {
                source_incomplete = true;
            }
        }
        if !found_return_binding {
            diagnostics.push(unavailable(site, "normal_return_binding_missing"));
        } else if !found_return_source || source_incomplete {
            diagnostics.push(unavailable(
                site,
                if dispatch_open {
                    "dispatch_frontier_open"
                } else {
                    "normal_return_source_unproven_or_missing"
                },
            ));
        }
    }

    (diagnostics, witnesses)
}

fn unavailable_binding_evidence(
    _status: CallBindingStatus,
    site: &CallSite,
) -> CallBindingEvidence {
    CallBindingEvidence {
        status: ArgumentBindingStatus::Unavailable,
        coverage: "unknown".to_owned(),
        actual_count: 0,
        bound_count: 0,
        defaulted_formals: Vec::new(),
        missing_required_formals: Vec::new(),
        receiver: None,
        issues: vec![CallBindingIssueWitness {
            kind: None,
            mapping: "unknown".to_owned(),
            reason: Some("call_shape_or_binding_report_unavailable".to_owned()),
            range: site.range.into(),
            actual_index: None,
            actual_name: None,
            formal_index: None,
            formal_name: None,
        }],
    }
}

fn binding_evidence_from_report(
    status: CallBindingStatus,
    report: CallBindingReport,
) -> CallBindingEvidence {
    let formal_file = report
        .target
        .as_ref()
        .map(|target| relative_path(&target.source()))
        .unwrap_or_else(|| relative_path(&report.file));
    let defaulted_formals = report
        .rows
        .iter()
        .filter(|row| row.binding_kind == Some(CallBindingKind::Defaulted))
        .filter_map(|row| {
            Some(FormalBindingWitness {
                file: formal_file.clone(),
                formal_index: row.formal_index?,
                formal_name: row.formal_name.clone(),
                range: row.range.into(),
            })
        })
        .collect();
    let missing_required_formals = report
        .rows
        .iter()
        .filter(|row| row.binding_kind == Some(CallBindingKind::MissingRequired))
        .filter_map(|row| {
            Some(FormalBindingWitness {
                file: relative_path(&report.file),
                formal_index: row.formal_index?,
                formal_name: row.formal_name.clone(),
                range: row.range.into(),
            })
        })
        .collect();
    let receiver = report
        .rows
        .iter()
        .find(|row| {
            matches!(
                row.binding_kind,
                Some(CallBindingKind::Receiver | CallBindingKind::Implicit)
            )
        })
        .map(|row| ReceiverBindingWitness {
            kind: row
                .binding_kind
                .expect("matched receiver kind")
                .label()
                .to_owned(),
            mapping: row.mapping.label().to_owned(),
            formal_name: row.formal_name.clone(),
            range: row.range.into(),
        });
    let issues = report
        .rows
        .iter()
        .filter(|row| row.mapping.label() != "exact")
        .map(|row| CallBindingIssueWitness {
            kind: row.binding_kind.map(|kind| kind.label().to_owned()),
            mapping: row.mapping.label().to_owned(),
            reason: row.reason.map(|reason| reason.label().to_owned()),
            range: row.range.into(),
            actual_index: row.actual_index,
            actual_name: row.actual_name.clone(),
            formal_index: row.formal_index,
            formal_name: row.formal_name.clone(),
        })
        .collect();
    let status = if status == CallBindingStatus::Complete && report.coverage.label() == "exhaustive"
    {
        ArgumentBindingStatus::Complete
    } else {
        ArgumentBindingStatus::Unavailable
    };
    CallBindingEvidence {
        status,
        coverage: report.coverage.label().to_owned(),
        actual_count: report.actual_count,
        bound_count: report.bound_count,
        defaulted_formals,
        missing_required_formals,
        receiver,
        issues,
    }
}

fn build_call_evidence(
    analyzer: &dyn IAnalyzer,
    mut result: CallRelationResult,
    direction: CallDirection,
    frontier_caller: Option<&CodeUnit>,
    max_frontier_sites: usize,
    source_snapshot: SourceSnapshot,
    provider_run: ProviderRun,
) -> EvidenceEnvelope<CallSemanticsEvidence> {
    let candidate_counts = call_site_candidate_counts(&result.sites);
    let proof_authority = map_proof_authority(result.proof_authority);
    // Legacy 查询只提供候选，不拥有完整调用点清单；即使没有诊断也必须保留未解析前沿。
    let query_closed =
        proof_authority == CallProofAuthority::Native && call_query_is_closed(&result);
    let binding_evidence = bind_call_sites_with_evidence(analyzer, &mut result.sites);
    let mut witnesses = result
        .sites
        .iter()
        .zip(binding_evidence)
        .map(|(site, binding_evidence)| {
            build_call_witness(
                site,
                binding_evidence,
                proof_authority,
                candidate_counts
                    .get(&call_site_key(site))
                    .copied()
                    .unwrap_or_default(),
                query_closed,
                &source_snapshot,
                &provider_run,
            )
        })
        .collect::<Vec<_>>();
    witnesses.sort_by(|left, right| {
        left.file
            .cmp(&right.file)
            .then_with(|| left.range.start_byte.cmp(&right.range.start_byte))
            .then_with(|| left.caller_id.cmp(&right.caller_id))
            .then_with(|| left.callee_id.cmp(&right.callee_id))
    });
    let (frontiers, frontier_diagnostics, callsite_inventory_complete) = build_callsite_frontiers(
        analyzer,
        frontier_caller,
        &result,
        &candidate_counts,
        query_closed,
        max_frontier_sites,
        &source_snapshot,
        &provider_run,
    );

    let external_terminal_sites = result
        .external_terminal_sites
        .iter()
        .map(|(file, range)| CallSourceAnchor {
            file: relative_path(file),
            range: (*range).into(),
            reason: "external_terminal".to_owned(),
        })
        .collect();
    let diagnostics = result.diagnostics.drain(..).map(map_diagnostic).collect();
    let evidence = CallSemanticsEvidence {
        direction,
        witnesses,
        frontiers,
        frontier_diagnostics,
        callsite_inventory_complete,
        external_terminal_sites,
        diagnostics,
        caller_inventory: map_caller_inventory(result.caller_inventory),
        proof_authority,
        truncated: result.truncated,
        cancelled: result.cancelled,
        work: result.work.into(),
    };
    EvidenceEnvelope::new(source_snapshot, provider_run, evidence, Vec::new())
}

/// 判断 Bifrost 调用关系查询是否足以支持 MUST 目标证明。
///
/// 查询中存在候选遗漏、歧义、失败或预算限制时，不得将唯一返回候选视为闭合目标。
/// 外部边界作为独立前沿保留，不影响其他已证明的工作区调用点。
fn build_callsite_frontiers(
    analyzer: &dyn IAnalyzer,
    caller: Option<&CodeUnit>,
    result: &CallRelationResult,
    candidate_counts: &BTreeMap<CallSiteKey, usize>,
    query_closed: bool,
    max_sites: usize,
    source_snapshot: &SourceSnapshot,
    provider_run: &ProviderRun,
) -> (Vec<CallFrontier>, Vec<CallDiagnostic>, bool) {
    let Some(caller) = caller else {
        return (Vec::new(), Vec::new(), false);
    };
    if query_closed {
        return (Vec::new(), Vec::new(), true);
    }
    if max_sites == 0 {
        return (
            Vec::new(),
            vec![frontier_diagnostic(
                "callsite_inventory_truncated",
                "callsite inventory limit is zero".to_owned(),
                caller.fq_name(),
            )],
            false,
        );
    }

    let file = caller.source().clone();
    let providers = analyzer.structural_fact_providers();
    let Some(provider) = providers
        .into_iter()
        .find(|provider| provider.structural_language() == file.language())
    else {
        return (
            Vec::new(),
            vec![frontier_diagnostic(
                "structural_provider_unavailable",
                "the caller language has no structural facts provider".to_owned(),
                caller.fq_name(),
            )],
            false,
        );
    };
    let Some(facts) = provider.structural_facts(&file) else {
        return (
            Vec::new(),
            vec![frontier_diagnostic(
                "structural_facts_unavailable",
                "the caller source has no structural facts snapshot".to_owned(),
                caller.fq_name(),
            )],
            false,
        );
    };
    let source = facts.source();
    let Some(tree) = parse_tree_for_language(&file, file.language(), source) else {
        return (
            Vec::new(),
            vec![frontier_diagnostic(
                "parse_failed",
                "the caller source could not be parsed for callsite inventory".to_owned(),
                caller.fq_name(),
            )],
            false,
        );
    };

    let resolved = result
        .sites
        .iter()
        .map(call_site_key)
        .collect::<BTreeSet<_>>();
    let external = result
        .external_terminal_sites
        .iter()
        .map(|(file, range)| (relative_path(file), range.start_byte, range.end_byte))
        .collect::<BTreeSet<_>>();
    let caller_id = caller.declaration_id().to_string();
    let caller_ranges = analyzer.ranges(caller);
    if caller_ranges.is_empty() {
        return (
            Vec::new(),
            vec![frontier_diagnostic(
                "caller_range_unavailable",
                "the caller has no indexed source range".to_owned(),
                caller.fq_name(),
            )],
            false,
        );
    }
    let mut frontiers = Vec::new();
    let mut diagnostics = Vec::new();
    let mut remaining = max_sites;
    let mut complete = true;
    let mut seen = BTreeSet::new();

    for caller_range in caller_ranges {
        if remaining == 0 {
            complete = false;
            diagnostics.push(frontier_diagnostic(
                "callsite_inventory_truncated",
                format!("callsite inventory exceeded the {max_sites} site limit"),
                caller.fq_name(),
            ));
            break;
        }
        let references = call_reference_ranges_in_tree(
            &tree,
            file.language(),
            &caller_range,
            remaining.saturating_add(1),
        );
        if references.len() > remaining {
            complete = false;
            diagnostics.push(frontier_diagnostic(
                "callsite_inventory_truncated",
                format!("callsite inventory exceeded the {max_sites} site limit"),
                caller.fq_name(),
            ));
        }
        let retained = references.len().min(remaining);
        remaining = remaining.saturating_sub(retained);
        for reference in references.into_iter().take(retained) {
            let Some(syntax) = call_site_syntax_for_reference(
                facts.as_ref(),
                reference.start_byte,
                reference.end_byte,
            ) else {
                complete = false;
                diagnostics.push(frontier_diagnostic(
                    "callsite_syntax_unavailable",
                    "a call reference has no matching structural callsite shape".to_owned(),
                    caller.fq_name(),
                ));
                continue;
            };
            let Some(owner) = analyzer.enclosing_code_unit(&file, &syntax.range) else {
                continue;
            };
            if owner.declaration_id().to_string() != caller_id {
                continue;
            }
            let key = (
                relative_path(&file),
                syntax.range.start_byte,
                syntax.range.end_byte,
                caller_id.clone(),
            );
            if !seen.insert(key.clone()) || resolved.contains(&key) {
                continue;
            }
            if external.contains(&(
                relative_path(&file),
                syntax.range.start_byte,
                syntax.range.end_byte,
            )) {
                continue;
            }
            let Some(callee) =
                source.get(syntax.callee_range.start_byte..syntax.callee_range.end_byte)
            else {
                complete = false;
                diagnostics.push(frontier_diagnostic(
                    "callee_range_unavailable",
                    "a callsite callee range is outside the selected source snapshot".to_owned(),
                    caller.fq_name(),
                ));
                continue;
            };
            let file_name = relative_path(&file);
            frontiers.push(CallFrontier {
                argument_shape: None,
                call_site_id: frontier_call_site_identity(
                    &source_snapshot.sha256,
                    &provider_run.sha256,
                    &file_name,
                    syntax.range,
                    &caller_id,
                    callee,
                ),
                callee: callee.to_owned(),
                callee_range: syntax.callee_range.into(),
                caller_id: caller_id.clone(),
                caller_symbol: caller.fq_name(),
                candidate_count: candidate_counts.get(&key).copied().unwrap_or_default(),
                file: file_name,
                kind: "unresolved".to_owned(),
                range: syntax.range.into(),
                reason: "call_relation_incomplete".to_owned(),
                receiver: syntax.receiver.map(Into::into),
                syntax_kind: None,
            });
        }
    }
    frontiers.sort_by(|left, right| {
        left.file
            .cmp(&right.file)
            .then_with(|| left.range.start_byte.cmp(&right.range.start_byte))
            .then_with(|| left.caller_id.cmp(&right.caller_id))
            .then_with(|| left.call_site_id.cmp(&right.call_site_id))
    });
    (frontiers, diagnostics, complete)
}

fn frontier_diagnostic(code: &str, message: String, context: String) -> CallDiagnostic {
    CallDiagnostic {
        code: code.to_owned(),
        message,
        context,
        reason_kind: None,
        semantic_count: None,
    }
}

fn frontier_call_site_identity(
    snapshot_sha256: &str,
    provider_run_sha256: &str,
    file: &str,
    range: Range,
    caller_id: &str,
    callee: &str,
) -> String {
    let material = format!(
        "frontier\n{snapshot_sha256}\n{provider_run_sha256}\n{file}\n{}:{}\n{}:{}\n{caller_id}\n{callee}",
        range.start_byte, range.end_byte, range.start_line, range.end_line,
    );
    let digest = Sha256::digest(material.as_bytes());
    let mut output = String::from("sha256:");
    for byte in digest {
        use std::fmt::Write as _;
        write!(&mut output, "{byte:02x}").expect("writing to String cannot fail");
    }
    output
}

fn call_query_is_closed(result: &CallRelationResult) -> bool {
    !result.truncated
        && !result.cancelled
        && result.diagnostics.iter().all(|diagnostic| {
            !matches!(
                diagnostic.code,
                CallRelationDiagnosticCode::BudgetExhausted
                    | CallRelationDiagnosticCode::ParseFailed
                    | CallRelationDiagnosticCode::CandidatesOmitted
                    | CallRelationDiagnosticCode::TargetsAmbiguous
                    | CallRelationDiagnosticCode::CandidateLimit
                    | CallRelationDiagnosticCode::AnalysisFailed
            )
        })
}

fn call_site_candidate_counts(sites: &[CallSite]) -> BTreeMap<CallSiteKey, usize> {
    let mut candidates = BTreeMap::<CallSiteKey, BTreeSet<String>>::new();
    for site in sites {
        candidates
            .entry(call_site_key(site))
            .or_default()
            .insert(site.callee.declaration_id().to_string());
    }
    candidates
        .into_iter()
        .map(|(key, callees)| (key, callees.len()))
        .collect()
}

type CallSiteKey = (String, usize, usize, String);

fn call_site_key(site: &CallSite) -> CallSiteKey {
    (
        relative_path(&site.file),
        site.range.start_byte,
        site.range.end_byte,
        site.caller.declaration_id().to_string(),
    )
}

fn build_call_witness(
    site: &CallSite,
    binding_evidence: CallBindingEvidence,
    proof_authority: CallProofAuthority,
    candidate_count: usize,
    query_closed: bool,
    source_snapshot: &SourceSnapshot,
    provider_run: &ProviderRun,
) -> CallWitness {
    let caller_id = site.caller.declaration_id().to_string();
    let callee_id = site.callee.declaration_id().to_string();
    let file = relative_path(&site.file);
    let proof = match site.proof {
        UsageProof::Proven => CallUsageProof::Proven,
        UsageProof::Unproven => CallUsageProof::Unproven,
    };
    let target_certainty = classify_target(proof_authority, proof, candidate_count, query_closed);
    let arguments = site
        .arguments
        .iter()
        .map(|argument| ArgumentBindingWitness {
            range: argument.range.into(),
            name: argument.name.clone(),
            position: argument.position,
            formal_index: argument.formal_index,
            formal_name: argument.formal_name.clone(),
            variadic: argument.variadic,
            spread: argument.spread,
        })
        .collect();
    CallWitness {
        call_site_id: call_site_identity(
            &source_snapshot.sha256,
            &provider_run.sha256,
            &file,
            site.range,
            &caller_id,
            &callee_id,
        ),
        file,
        range: site.range.into(),
        callee_range: site.callee_range.into(),
        receiver: site.receiver.map(Into::into),
        caller_id,
        caller_symbol: site.caller.fq_name(),
        caller_signature: site.caller.signature().map(str::to_owned),
        callee_id,
        callee_symbol: site.callee.fq_name(),
        callee_signature: site.callee.signature().map(str::to_owned),
        syntax_kind: format!("{:?}", site.kind),
        proof,
        target_certainty,
        argument_binding: binding_evidence.status,
        arguments,
        binding_evidence,
    }
}

fn classify_target(
    proof_authority: CallProofAuthority,
    proof: CallUsageProof,
    candidate_count: usize,
    query_closed: bool,
) -> CallTargetCertainty {
    if proof_authority == CallProofAuthority::Native
        && proof == CallUsageProof::Proven
        && candidate_count == 1
        && query_closed
    {
        CallTargetCertainty::Must
    } else {
        CallTargetCertainty::May
    }
}

fn call_site_identity(
    snapshot_sha256: &str,
    provider_run_sha256: &str,
    file: &str,
    range: Range,
    caller_id: &str,
    callee_id: &str,
) -> String {
    let material = format!(
        "{snapshot_sha256}\n{provider_run_sha256}\n{file}\n{}:{}\n{}:{}\n{caller_id}\n{callee_id}",
        range.start_byte, range.end_byte, range.start_line, range.end_line,
    );
    let digest = Sha256::digest(material.as_bytes());
    let mut output = String::from("sha256:");
    for byte in digest {
        use std::fmt::Write as _;
        write!(&mut output, "{byte:02x}").expect("writing to String cannot fail");
    }
    output
}

fn relative_path(file: &ProjectFile) -> String {
    file.rel_path().to_string_lossy().replace('\\', "/")
}

fn map_proof_authority(authority: UsageProofAuthority) -> CallProofAuthority {
    match authority {
        UsageProofAuthority::Native => CallProofAuthority::Native,
        UsageProofAuthority::Legacy => CallProofAuthority::Legacy,
    }
}

fn map_caller_inventory(coverage: CallerInventoryCoverage) -> CallCallerInventoryCoverage {
    match coverage {
        CallerInventoryCoverage::Unknown => CallCallerInventoryCoverage::Unknown,
        CallerInventoryCoverage::Complete => CallCallerInventoryCoverage::Complete,
        CallerInventoryCoverage::Incomplete => CallCallerInventoryCoverage::Incomplete,
    }
}

fn map_diagnostic(diagnostic: CallRelationDiagnostic) -> CallDiagnostic {
    CallDiagnostic {
        code: diagnostic_code(diagnostic.code).to_owned(),
        message: diagnostic.message,
        context: diagnostic.context,
        reason_kind: diagnostic.reason_kind,
        semantic_count: diagnostic.semantic_count,
    }
}

fn diagnostic_code(code: CallRelationDiagnosticCode) -> &'static str {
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_a_unique_closed_native_proof_is_must() {
        assert_eq!(
            classify_target(CallProofAuthority::Native, CallUsageProof::Proven, 1, true,),
            CallTargetCertainty::Must
        );
    }

    #[test]
    fn incomplete_call_relation_diagnostics_never_close_the_query() {
        let incomplete_codes = [
            CallRelationDiagnosticCode::BudgetExhausted,
            CallRelationDiagnosticCode::ParseFailed,
            CallRelationDiagnosticCode::CandidatesOmitted,
            CallRelationDiagnosticCode::TargetsAmbiguous,
            CallRelationDiagnosticCode::CandidateLimit,
            CallRelationDiagnosticCode::AnalysisFailed,
        ];
        for code in incomplete_codes {
            let result = CallRelationResult {
                diagnostics: vec![CallRelationDiagnostic {
                    code,
                    message: String::new(),
                    context: String::new(),
                    reason_kind: None,
                    semantic_count: None,
                }],
                ..CallRelationResult::default()
            };
            assert!(
                !call_query_is_closed(&result),
                "{code:?} must keep the query open"
            );
        }
    }

    #[test]
    fn external_boundary_is_a_separate_frontier_not_a_missing_candidate() {
        let result = CallRelationResult {
            diagnostics: vec![CallRelationDiagnostic {
                code: CallRelationDiagnosticCode::ExternalBoundary,
                message: String::new(),
                context: String::new(),
                reason_kind: None,
                semantic_count: None,
            }],
            ..CallRelationResult::default()
        };
        assert!(call_query_is_closed(&result));
    }

    #[test]
    fn legacy_unproven_ambiguous_and_open_answers_remain_may() {
        let cases = [
            (CallProofAuthority::Legacy, CallUsageProof::Proven, 1, true),
            (
                CallProofAuthority::Native,
                CallUsageProof::Unproven,
                1,
                true,
            ),
            (CallProofAuthority::Native, CallUsageProof::Proven, 2, true),
            (CallProofAuthority::Native, CallUsageProof::Proven, 1, false),
        ];
        for (authority, proof, candidates, closed) in cases {
            assert_eq!(
                classify_target(authority, proof, candidates, closed),
                CallTargetCertainty::May
            );
        }
    }
}
