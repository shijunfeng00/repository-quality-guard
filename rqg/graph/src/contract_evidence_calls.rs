//! Projects native call-target facts without assigning API-specific effects.
//!
//! RQG consumes Bifrost's resolved call candidates and dispatch coverage. It
//! deliberately does not maintain Queue/Stack/Tree registries, infer operation
//! lifecycle from method names, or classify runtime effects.

use std::collections::BTreeMap;

use brokk_bifrost_analysis::analyzer::WorkspaceAnalyzer;
use brokk_bifrost_analysis::analyzer::semantic::{
    CandidateCoverage, DispatchOracle, EvidenceCompleteness, ProcedureHandle, ProofStatus,
    SemanticBudget, SemanticOutcome, SemanticRequest,
};
use brokk_bifrost_core::cancellation::CancellationToken;
use brokk_bifrost_flow::dataflow::SemanticInputStatus;
use rqg_graph::QueryTermination;

use crate::contract_evidence_flow::{artifact_matches_snapshot, semantic_query_termination};

#[derive(Debug)]
pub(crate) struct CallEvidence {
    pub start_byte: u32,
    pub end_byte: u32,
    pub candidates: Vec<(String, &'static str)>,
    pub dispatch_open: bool,
    pub reason: Option<&'static str>,
    pub query_termination: Option<QueryTermination>,
}

pub(crate) fn collect_call_evidence(
    workspace: &WorkspaceAnalyzer,
    procedure: &ProcedureHandle,
    semantic_budget: &mut SemanticBudget,
    cancellation: &CancellationToken,
    source_hashes: &BTreeMap<&str, &str>,
) -> Vec<CallEvidence> {
    let semantics = procedure.semantics();
    let oracle = workspace.semantic_oracle_provider();
    let mut rows = Vec::new();

    for call in semantics.call_sites() {
        let Some(mapping) = semantics.source_mapping(call.source) else {
            continue;
        };
        let span = mapping.locator.anchor().span();
        let Some(handle) = procedure.call_site_handle(call.id) else {
            rows.push(CallEvidence {
                start_byte: span.start_byte(),
                end_byte: span.end_byte(),
                candidates: Vec::new(),
                dispatch_open: true,
                reason: Some("call_handle_unavailable"),
                query_termination: Some(QueryTermination::Failed("native call handle unavailable".to_owned())),
            });
            continue;
        };

        let dispatch = oracle.resolve_call(
            &handle,
            &mut SemanticRequest::new(semantic_budget, cancellation),
        );
        let query_termination = match &dispatch {
            Ok(outcome) => semantic_query_termination(SemanticInputStatus::from_outcome(outcome)),
            Err(error) => Some(QueryTermination::Failed(error.to_string())),
        };
        let Some(answer) = dispatch
            .as_ref()
            .ok()
            .and_then(SemanticOutcome::available_value)
        else {
            rows.push(CallEvidence {
                start_byte: span.start_byte(),
                end_byte: span.end_byte(),
                candidates: Vec::new(),
                dispatch_open: true,
                reason: Some("dispatch_unavailable"),
                query_termination,
            });
            continue;
        };

        let mut dispatch_open = !matches!(dispatch, Ok(SemanticOutcome::Complete { .. }))
            || answer.coverage() != CandidateCoverage::Exhaustive;
        let mut candidates = Vec::new();

        for candidate in answer.candidates() {
            let target = candidate.target();
            let anchored = artifact_matches_snapshot(target.artifact(), source_hashes);
            let proven = anchored && *candidate.proof() == ProofStatus::Proven;
            dispatch_open |= !proven || *candidate.completeness() != EvidenceCompleteness::Complete;
            candidates.push((workspace_target(target), proof_label(proven)));
        }

        for boundary in answer.boundaries() {
            let proven = boundary.proof == ProofStatus::Proven;
            dispatch_open |= !proven;
            if let Some(identity) = boundary.external_callee_identity() {
                candidates.push((
                    format!("{}.{}", identity.owner_fqn(), identity.member()),
                    proof_label(proven),
                ));
            } else {
                dispatch_open = true;
            }
        }

        rows.push(CallEvidence {
            start_byte: span.start_byte(),
            end_byte: span.end_byte(),
            candidates,
            dispatch_open,
            reason: None,
            query_termination,
        });
    }

    rows
}

pub(crate) fn proof_label(proven: bool) -> &'static str {
    if proven { "proven" } else { "unproven" }
}

fn workspace_target(procedure: &ProcedureHandle) -> String {
    let locator = procedure.semantics().locator();
    let name = locator
        .declaration()
        .segments()
        .iter()
        .filter_map(|segment| segment.name())
        .collect::<Vec<_>>()
        .join(".");
    format!(
        "{}:{}:{} {name}",
        locator.path().as_str(),
        locator.anchor().span().start().line() + 1,
        locator.anchor().span().start().byte_column() + 1,
    )
}
