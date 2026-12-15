//! Bounded usage certificates after a native Producer-to-Consumer delivery.
//!
//! A certificate is conditional on the exact incoming value and invocation
//! recorded by Bifrost. It never promotes a retained MAY route to an
//! unconditional, whole-program MUST. The native solver owns propagation and
//! negative reachability; FlowState and the native CFG algorithms own identity,
//! dominance, observation enumeration and control coverage.

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::sync::Arc;

use brokk_bifrost_analysis::analyzer::semantic::{
    CallInvocationMode, CallSiteId, CandidateCoverage, ControlEdgeId,
    EvidenceCompleteness, ExecutionTiming, IcfgEdgeKind, ProcedureHandle, ProgramPointId,
    ProofStatus, SemanticEffect, SemanticGap, SemanticValueKind, ValueFlowKind, ValueHandle, ValueId,
};
use brokk_bifrost_core::cancellation::CancellationToken;
use brokk_bifrost_flow::analyzer::semantic::cfg_algorithms::{
    CfgAlgorithmBudget, CfgAlgorithmRequest, DenseBidirectionalGraph, FeasibleSuccessors,
    forward_reachability, forward_reachability_avoiding, loop_regions, postdominators,
};
use brokk_bifrost_flow::dataflow::{
    SemanticInputStatus, SummaryWitnessStepKind, WitnessReconstructionLimits,
};
use brokk_bifrost_flow::flow_state::{
    FlowStateDerivation, FlowSubject, ProcedureContinuationProjection, StateEventClass,
    entry_control_reachability, has_runtime_execution_obligation, normal_completion_exception_edges,
    procedure_continuation_projection, procedure_normal_completion_projection, procedure_wire_id,
    runtime_execution_is_region_scoped, ProvenCallInputs,
};
use brokk_bifrost_flow::value_flow::{
    BindingCoverage, DiscoveredClosure, DispatchStatus, ValueFlowCarrier, ValueFlowMayStatus,
    ValueFlowObservationPhase, ValueFlowPlan, ValueFlowSinkId, ValueFlowSourceId,
    ValueFlowSourceSpec, ValueFlowSummaryResult,
};
use brokk_bifrost_analysis::analyzer::semantic::workspace_oracle::call_target_refinement_call;
use serde_json::{Value, json};
use rqg_graph::QueryTermination;

use crate::contract_evidence_flow::{artifact_matches_snapshot, point_anchor, request_is_active};
use crate::contract_evidence_observations::ProcedureObservationInventory;
use crate::contract_evidence_flow::returns::{
    ProducerReturnCoverage, combine_return_certificates, dispatch_is_closed,
};

/// Every handle must belong to the same plan and exact materialized artifact.
/// `discovered` may have had its snapshots/bindings moved into `plan`; its
/// procedure, dispatch, boundary and truncation ledgers must remain intact.
pub(crate) struct ConsumerClosureInput<'a> {
    pub workspace: &'a brokk_bifrost_analysis::analyzer::WorkspaceAnalyzer,
    pub source_snapshot_sha256: &'a str,
    pub source_hashes: &'a BTreeMap<&'a str, &'a str>,
    pub plan: &'a ValueFlowPlan,
    pub result: &'a ValueFlowSummaryResult,
    pub discovered: &'a DiscoveredClosure,
    pub evaluation_inputs: &'a ProvenCallInputs,
    pub inventory: &'a ProcedureObservationInventory,
    pub derivation: Option<&'a FlowStateDerivation>,
    pub continuations: Option<&'a ProcedureContinuationProjection>,
    pub formal: &'a ValueHandle,
    pub formal_sink: ValueFlowSinkId,
    pub binding_index: usize,
    pub schema_id: &'a str,
    pub producer_returns: &'a [ProducerReturnCoverage],
    pub cancellation: &'a CancellationToken,
}

fn is_native_return_source(source: &ValueFlowSourceSpec) -> bool {
    let ValueFlowCarrier::Value(value) = source.carrier() else {
        return false;
    };
    let procedure = source.point().procedure();
    source.phase() == ValueFlowObservationPhase::BeforeEffects
        && source.proof() == &ProofStatus::Proven
        && source.completeness() == &EvidenceCompleteness::Complete
        && value.procedure() == procedure
        && procedure
            .semantics()
            .point(source.point().id())
            .is_some_and(|point| {
                point.events.iter().any(|event| {
                    matches!(event.effect, SemanticEffect::ValueFlow {
                    kind: ValueFlowKind::Return | ValueFlowKind::IndexedReturn { ordinal: 0 },
                    source: returned, ..
                } if returned == value.id())
                        && procedure
                            .semantics()
                            .evidence_row(event.evidence)
                            .is_some_and(|evidence| {
                                evidence.proof == ProofStatus::Proven
                                    && evidence.completeness == EvidenceCompleteness::Complete
                            })
                })
            })
}

/// Retain the native caller prefix as well as the source-to-formal suffix.
/// A formal entry seeded as a source is deliberately insufficient here.
fn delivery_witness(input: &ConsumerClosureInput<'_>, source: ValueFlowSourceId) -> Option<Value> {
    for meeting in input.result.meetings().iter().filter(|meeting| {
        meeting.source() == source
            && meeting.sink() == input.formal_sink
            && meeting.may_status() == ValueFlowMayStatus::Proven
    }) {
        let quality = meeting
            .path_qualities()
            .iter()
            .find(|quality| quality.is_proven() && quality.is_complete());
        let Some(quality) = quality else { continue };
        let Ok(witness) = input.result.source_witness_for_meeting(
            meeting,
            quality,
            WitnessReconstructionLimits::default(),
        ) else {
            continue;
        };
        if witness.truncation_cause().is_some()
            || witness.steps().is_empty()
            || !witness.quality().is_proven()
            || !witness.quality().is_complete()
        {
            continue;
        }
        let mut returned = false;
        let mut entered = false;
        let mut steps = Vec::new();
        let mut closed = true;
        for step in witness.steps() {
            closed &= step.proof() == &ProofStatus::Proven
                && step.completeness() == &EvidenceCompleteness::Complete
                && artifact_matches_snapshot(
                    step.source().procedure().artifact(),
                    input.source_hashes,
                );
            if let Some(target) = step.target() {
                closed &=
                    artifact_matches_snapshot(target.procedure().artifact(), input.source_hashes);
            }
            if matches!(
                step.kind(),
                SummaryWitnessStepKind::Edge(IcfgEdgeKind::Call | IcfgEdgeKind::NormalReturn)
            ) {
                returned |= step.kind() == SummaryWitnessStepKind::Edge(IcfgEdgeKind::NormalReturn);
                entered |= step.kind() == SummaryWitnessStepKind::Edge(IcfgEdgeKind::Call);
                closed &= step
                    .origin()
                    .and_then(|call| input.discovered.coverage.get(&call.durable_key()))
                    .is_some_and(dispatch_is_closed);
            }
            let Some(source_anchor) = point_anchor(step.source(), input.source_hashes) else {
                closed = false;
                break;
            };
            let target_anchor = match step.target() {
                Some(target) => match point_anchor(target, input.source_hashes) {
                    Some(anchor) => Some(anchor),
                    None => {
                        closed = false;
                        break;
                    }
                },
                None => None,
            };
            steps.push(json!({"kind": format!("{:?}", step.kind()), "source": source_anchor,
                              "target": target_anchor, "proof": "Proven", "completeness": "Complete"}));
        }
        if closed && returned && entered {
            return Some(
                json!({"source_id": source.get(), "formal_sink_id": input.formal_sink.get(),
                               "proof": "NATIVE_PROVEN_COMPLETE_ROUTE", "steps": steps}),
            );
        }
    }
    None
}

/// Project native exact read identity; do not implement alias propagation.
pub(crate) fn exact_incoming_reads(
    procedure: &ProcedureHandle,
    derivation: &FlowStateDerivation,
    formal: ValueId,
) -> BTreeSet<ValueId> {
    let semantics = procedure.semantics();
    let roots = derivation
        .events
        .iter()
        .filter(|event| {
            event.event_class == StateEventClass::Establish
                && event.point == semantics.entry_point()
                && event.subject == FlowSubject::Binding { value: formal }
                && event.value == formal
        })
        .map(|event| event.event)
        .collect::<Vec<_>>();
    if roots.len() == 1 {
        let aliases = derivation.exact_local_value_alias_closure(procedure, &roots);
        if aliases.proof_open {
            return BTreeSet::new();
        }
        return aliases
            .reads
            .iter()
            .filter(|event| {
                derivation.exact_local_alias_read_identity_is_closed(procedure, &aliases, **event)
            })
            .map(|event| derivation.events[*event].value)
            .collect();
    }
    // Boundary parameters need not have an Establish event. Native Parameter
    // flow plus the native escape/observation account proves their direct loads
    // only when no establishment/kill can replace the incoming binding.
    if !roots.is_empty()
        || !derivation.result_observations_are_complete(
            procedure,
            &[semantics.entry_point()],
            &[formal],
        )
        || derivation.events.iter().any(|event| {
            event.subject == FlowSubject::Binding { value: formal }
                && matches!(
                    event.event_class,
                    StateEventClass::Establish | StateEventClass::Kill
                )
        })
    {
        return BTreeSet::new();
    }
    let mut reads = BTreeSet::from([formal]);
    for point in semantics.points() {
        for event in &point.events {
            if let SemanticEffect::ValueFlow {
                kind: ValueFlowKind::Parameter,
                source,
                target,
            } = event.effect
                && source == formal
                && semantics
                    .evidence_row(event.evidence)
                    .is_some_and(|evidence| {
                        evidence.proof == ProofStatus::Proven
                            && evidence.completeness == EvidenceCompleteness::Complete
                    })
            {
                reads.insert(target);
            }
        }
    }
    reads
}

fn carrier_is_exact_read(
    carrier: &ValueFlowCarrier,
    formal: &ValueHandle,
    reads: &BTreeSet<ValueId>,
) -> bool {
    match carrier {
        ValueFlowCarrier::Value(value) => {
            value.procedure() == formal.procedure()
                && Arc::ptr_eq(value.procedure().artifact(), formal.procedure().artifact())
                && reads.contains(&value.id())
        }
        ValueFlowCarrier::Port(port) => {
            Arc::ptr_eq(port.procedure().artifact(), formal.procedure().artifact())
                && reads.contains(&formal.id())
                && carrier == &ValueFlowCarrier::for_value(formal.clone())
        }
        ValueFlowCarrier::Location(_) => false,
    }
}

fn runtime_gap_evidence(gap: &SemanticGap) -> Value {
    json!({
        "gap_id": gap.id.get(), "point": gap.point.get(),
        "subject": format!("{:?}", gap.subject),
        "capability": gap.capability.label(),
        "discharge": format!("{:?}", gap.discharge),
        "detail": gap.detail,
    })
}

/// 统一复用 Flow owner 的基础证书；本层只核对当前源码快照。
pub(crate) fn callee_body_normal_completion(
    p: &ProcedureHandle,
    hashes: &BTreeMap<&str, &str>,
    cancel: &CancellationToken,
) -> bool {
    artifact_matches_snapshot(p.artifact(), hashes)
        && brokk_bifrost_flow::flow_state::inert_body_normal_completion(
            p, &mut CfgAlgorithmBudget::default(), cancel,
        ).is_proven()
}

fn callee_completion_rows(p: &ProcedureHandle, discovered: &DiscoveredClosure, hashes: &BTreeMap<&str, &str>, cancel: &CancellationToken) -> Vec<Value> {
    use brokk_bifrost_analysis::analyzer::semantic::{CallInvocationMode, ExecutionTiming};
    p.semantics().call_sites().iter().filter_map(|call| {
        let handle = p.call_site_handle(call.id)?;
        let coverage = discovered.coverage.get(&handle.durable_key())?;
        if call.invocation_mode != CallInvocationMode::Ordinary || call.execution_timing != ExecutionTiming::SameEvaluation
            || coverage.has_uncovered_boundary || coverage.truncated || coverage.entered.len() != 1
            || !matches!(coverage.dispatch, DispatchStatus::Resolved { status: SemanticInputStatus::Complete, coverage: CandidateCoverage::Exhaustive })
            || coverage.bindings.as_slice() != [BindingCoverage::Answered { status: SemanticInputStatus::Complete }] { return None; }
        let target = &coverage.entered[0];
        if !discovered.procedures.iter().any(|p| p == target) || !callee_body_normal_completion(target, hashes, cancel) { return None; }
        Some(json!({"call_site_id": call.id.get(), "callee": procedure_wire_id(target), "callee_body_normal_completion": "PROVEN", "scope": "CALLEE_BODY_AFTER_ENTRY_ONLY", "caller_evaluation_and_exceptional_continuation": "OPEN"}))
    }).collect()
}

/// Retain individually exact nested call links and the terminal body proof.
/// Each link remains conditional on the runtime invocation reaching and entering
/// that call. This bounded witness inventory is not an exhaustive call closure.
fn callee_completion_chains(
    root: &ProcedureHandle,
    discovered: &DiscoveredClosure,
    hashes: &BTreeMap<&str, &str>,
    cancel: &CancellationToken,
) -> Vec<Value> {
    use brokk_bifrost_analysis::analyzer::semantic::{CallInvocationMode, ExecutionTiming};
    let mut pending = vec![(root.clone(), Vec::<Value>::new(), vec![root.clone()])];
    let mut rows = Vec::new();
    let mut visited = 0usize;
    while let Some((caller, chain, ancestors)) = pending.pop() {
        if !request_is_active(cancel) || visited >= 64 { break; }
        visited += 1;
        if chain.len() >= 8 || !artifact_matches_snapshot(caller.artifact(), hashes) { continue; }
        let sem = caller.semantics();
        let mut budget = CfgAlgorithmBudget::default();
        let mut req = CfgAlgorithmRequest::new(&mut budget, cancel);
        let Ok((reachable, closed)) = entry_control_reachability(&caller, &mut req) else { continue; };
        if !closed { continue; }
        for call in sem.call_sites() {
            if !reachable.contains(sem, call.point) || call.invocation_mode != CallInvocationMode::Ordinary
                || call.execution_timing != ExecutionTiming::SameEvaluation
                || !sem.evidence_row(call.evidence).is_some_and(|e| e.proof == ProofStatus::Proven && e.completeness == EvidenceCompleteness::Complete)
            { continue; }
            let Some(handle) = caller.call_site_handle(call.id) else { continue; };
            let Some(coverage) = discovered.coverage.get(&handle.durable_key()) else { continue; };
            if coverage.has_uncovered_boundary || coverage.truncated || coverage.entered.len() != 1
                || !matches!(coverage.dispatch, DispatchStatus::Resolved { status: SemanticInputStatus::Complete, coverage: CandidateCoverage::Exhaustive })
                || coverage.bindings.as_slice() != [BindingCoverage::Answered { status: SemanticInputStatus::Complete }]
            { continue; }
            let target = &coverage.entered[0];
            if ancestors.contains(target) || !discovered.procedures.iter().any(|p| p == target)
                || !artifact_matches_snapshot(target.artifact(), hashes) { continue; }
            let Some(anchor) = caller.point_handle(call.point).and_then(|point| point_anchor(&point, hashes)) else { continue; };
            let mut next_chain = chain.clone();
            next_chain.push(json!({"caller": procedure_wire_id(&caller), "call_site_id": call.id.get(),
                "call_point": anchor, "callee": procedure_wire_id(target),
                "dispatch": "EXHAUSTIVE_COMPLETE_SINGLE_TARGET",
                "binding": "COMPLETE", "entry_condition": "IF_CALL_REACHED_AND_CALLEE_ENTERED"}));
            if callee_body_normal_completion(target, hashes, cancel) {
                rows.push(json!({"call_chain": next_chain, "callee": procedure_wire_id(target),
                    "callee_body_normal_completion": "PROVEN",
                    "scope": "TERMINAL_CALLEE_BODY_AFTER_ENTRY_ONLY",
                    "caller_evaluation_and_exceptional_continuation": "OPEN"}));
                continue;
            }
            let mut next_ancestors = ancestors.clone();
            next_ancestors.push(target.clone());
            pending.push((target.clone(), next_chain, next_ancestors));
        }
    }
    rows
}

/// A native explicit throw may reach this callee's exceptional exit.  This
/// does not prove which exception object or type reaches the caller.
fn explicit_throw_to_exceptional_exit(
    procedure: &ProcedureHandle,
    hashes: &BTreeMap<&str, &str>,
    budget: &mut CfgAlgorithmBudget,
    cancel: &CancellationToken,
) -> Option<Value> {
    let sem = procedure.semantics();
    let props = sem.properties();
    if !request_is_active(cancel) || props.is_async || props.is_generator
        || !artifact_matches_snapshot(procedure.artifact(), hashes)
        || !sem.call_sites().is_empty() || !sem.gaps().is_empty() { return None; }
    let mut req = CfgAlgorithmRequest::new(budget, cancel);
    let (reachable, closed) = entry_control_reachability(procedure, &mut req).ok()?;
    if !closed || !reachable.contains(sem, sem.exceptional_exit_point()) { return None; }
    for point in sem.points().iter().filter(|p| reachable.contains(sem, p.id)) {
        if !point.events.iter().any(|event| matches!(event.effect, SemanticEffect::Throw { .. })
            && sem.evidence_row(event.evidence).is_some_and(|e| e.proof == ProofStatus::Proven && e.completeness == EvidenceCompleteness::Complete)) { continue; }
        let Ok(after_throw) = forward_reachability_avoiding(sem, point.id, |_| false, &mut req) else { return None; };
        if after_throw.contains(sem, sem.exceptional_exit_point()) {
            return procedure.point_handle(point.id).and_then(|p| point_anchor(&p, hashes));
        }
    }
    None
}

/// 原生调用证书分开记录求值、正常完成和不返回，不能由唯一派发推断完成。
#[derive(Default)]
struct CallCompletionEvidence {
    matched_returns: Vec<Value>,
    evaluations: BTreeSet<CallSiteId>,
    normal_completions: BTreeSet<CallSiteId>,
    nonreturning: BTreeSet<CallSiteId>,
    calls: Vec<Value>,
    query_termination: Option<QueryTermination>,
}

/// 只组合已穷尽的原生 transfers、精确 callee body 和 matched-return 证书。
/// caller 求值证明从已经到达本 CallSite 的时刻开始，不覆盖入口到此之前的求值。
fn call_completion_evidence(
    workspace: &brokk_bifrost_analysis::analyzer::WorkspaceAnalyzer,
    caller: &ProcedureHandle,
    discovered: &DiscoveredClosure,
    evaluation_inputs: &ProvenCallInputs,
    hashes: &BTreeMap<&str, &str>,
    cancel: &CancellationToken,
) -> CallCompletionEvidence {
    use brokk_bifrost_analysis::analyzer::semantic::{
        IcfgProvider, MatchedReturnProjection, SemanticBudget, SemanticOutcome, SemanticRequest,
    };
    let provider = workspace.icfg_provider();
    let mut budget = SemanticBudget::default();
    let mut cfg_budget = CfgAlgorithmBudget::default();
    let mut evidence = CallCompletionEvidence::default();
    let normal_projection = procedure_normal_completion_projection(
        workspace, &provider, discovered, evaluation_inputs, &mut budget, &mut cfg_budget, cancel,
    );
    if let Some(reason) = normal_projection.query_failure() {
        use brokk_bifrost_flow::flow_state::NormalCompletionOpenReason;
        evidence.query_termination = Some(match reason {
            NormalCompletionOpenReason::Cancelled => QueryTermination::Cancelled,
            NormalCompletionOpenReason::ProviderFailed { detail, .. } | NormalCompletionOpenReason::ExitProfileFailed { detail } => QueryTermination::Failed(detail.clone()),
            NormalCompletionOpenReason::ControlNodeUnavailable { .. } => QueryTermination::Failed(format!("{reason:?}")),
            _ => QueryTermination::BudgetExhausted(format!("{reason:?}")),
        });
        return evidence;
    }
    let projection_snapshot_matches = discovered.procedures.iter()
        .all(|procedure| artifact_matches_snapshot(procedure.artifact(), hashes));
    // ProcedureHandle 包含材料化 Arc 身份，显示用 wire id 不能替代证明缓存键。
    let mut body_cache = HashMap::<ProcedureHandle, (bool, bool, Option<Value>)>::new();
    for call in caller.semantics().call_sites() {
        let mut row = json!({
            "call_site_id": call.id.get(), "scope": "AT_THIS_NATIVE_CALL_POINT",
            "caller_evaluation": "OPEN", "normal_completion": "OPEN",
            "normal_return_absent": "NOT_PROVEN",
            "targets": [], "open_reasons": [],
        });
        let mut reasons = Vec::new();
        let Some(handle) = caller.call_site_handle(call.id) else { continue };
        let Some(coverage) = discovered.coverage.get(&handle.durable_key()) else {
            row["open_reasons"] = json!(["native dispatch coverage unavailable"]);
            evidence.calls.push(row);
            continue;
        };
        let dispatch_closed = call.invocation_mode == CallInvocationMode::Ordinary
            && call.execution_timing == ExecutionTiming::SameEvaluation
            && artifact_matches_snapshot(caller.artifact(), hashes)
            && caller.semantics().evidence_row(call.evidence).is_some_and(|proof| {
                proof.proof == ProofStatus::Proven
                    && proof.completeness == EvidenceCompleteness::Complete
            })
            && !coverage.has_uncovered_boundary
            && !coverage.truncated
            && !coverage.entered.is_empty()
            && coverage.bindings.len() == coverage.entered.len()
            && (coverage.bindings.iter().all(|binding| matches!(binding,
                BindingCoverage::Answered { status: SemanticInputStatus::Complete }))
                || coverage.entered.iter().all(|target| {
                    evaluation_inputs.contains(&(handle.clone(), target.clone()))
                }))
            && matches!(coverage.dispatch, DispatchStatus::Resolved {
                status: SemanticInputStatus::Complete, coverage: CandidateCoverage::Exhaustive,
            });
        if !request_is_active(cancel) || !dispatch_closed {
            row["open_reasons"] = json!(["call timing, dispatch, binding or request coverage is open"]);
            evidence.calls.push(row);
            continue;
        }
        let transfer_outcome = provider.call_transfers(
            caller, call.id, &mut SemanticRequest::new(&mut budget, cancel),
        );
        match &transfer_outcome {
            Err(error) => { evidence.query_termination = Some(QueryTermination::Failed(error.to_string())); }
            Ok(outcome) => {
                if let Some(termination) = crate::contract_evidence_flow::semantic_query_termination(
                    SemanticInputStatus::from_outcome(outcome),
                ) { evidence.query_termination = Some(termination); }
            }
        }
        let Ok(SemanticOutcome::Complete { value: transfers, .. }) = transfer_outcome else {
            row["open_reasons"] = json!(["native caller evaluation/transfers are incomplete"]);
            evidence.calls.push(row);
            continue;
        };
        let transfer_closed = transfers.coverage == CandidateCoverage::Exhaustive
            && transfers.boundaries.is_empty()
            && !transfers.caller_conversion_may_run_user_code
            && transfers.transfers.len() == coverage.entered.len()
            && transfers.transfers.iter().all(|transfer| {
                transfer.origin == handle
                    && transfer.proof == ProofStatus::Proven
                    && transfer.completeness == EvidenceCompleteness::Complete
                    && artifact_matches_snapshot(transfer.callee.artifact(), hashes)
                    && coverage.entered.contains(&transfer.callee)
                    && discovered.procedures.contains(&transfer.callee)
            })
            && coverage.entered.iter().all(|target| {
                transfers.transfers.iter().filter(|transfer| &transfer.callee == target).count() == 1
            });
        if !transfer_closed {
            row["open_reasons"] = json!(["native caller conversion or exhaustive transfer identity remains open"]);
            evidence.calls.push(row);
            continue;
        }
        evidence.evaluations.insert(call.id);
        row["caller_evaluation"] = json!("PROVEN_AT_CALL_POINT");
        let mut all_normal = true;
        let mut all_nonreturning = true;
        let mut targets = Vec::new();
        for transfer in &transfers.transfers {
            let target = &transfer.callee;
            let identity = procedure_wire_id(target);
            let (normal_body, no_normal_return, throw_point) = body_cache.entry(target.clone())
                .or_insert_with(|| {
                    let normal_body = projection_snapshot_matches && normal_projection.is_proven(target);
                    let no_normal_return = !normal_body && procedure_continuation_projection(
                        &provider, target, &mut budget, &mut cfg_budget, cancel,
                    ).normal_return_is_absent();
                    let throw_point = (!normal_body).then(|| {
                        explicit_throw_to_exceptional_exit(target, hashes, &mut cfg_budget, cancel)
                    }).flatten();
                    (normal_body, no_normal_return, throw_point)
                }).clone();
            all_nonreturning &= no_normal_return;
            let candidate_exit = if normal_body {
                Some((IcfgEdgeKind::NormalReturn, target.semantics().normal_exit_point()))
            } else if throw_point.is_some() {
                Some((IcfgEdgeKind::ExceptionalReturn, target.semantics().exceptional_exit_point()))
            } else { None };
            let mut normal_matched = false;
            let mut exceptional_matched = false;
            if let Some((kind, exit_id)) = candidate_exit
                && let Some(exit) = target.point_handle(exit_id)
            {
                let profile = if kind == IcfgEdgeKind::NormalReturn {
                    normal_projection.normal_exit_profile(target).cloned()
                } else {
                    match provider.exit_profile(
                        &transfer.callee_entry, &exit,
                        &mut SemanticRequest::new(&mut budget, cancel),
                    ) {
                        Ok(SemanticOutcome::Complete { value, .. }) => Some(value),
                        Ok(outcome) => {
                            if let Some(termination) = crate::contract_evidence_flow::semantic_query_termination(
                                SemanticInputStatus::from_outcome(&outcome),
                            ) { evidence.query_termination = Some(termination); }
                            None
                        }
                        Err(error) => {
                            evidence.query_termination = Some(QueryTermination::Failed(error.to_string()));
                            None
                        }
                    }
                };
                if let Some(profile) = profile
                    && let Ok(MatchedReturnProjection::Edge { edge, .. }) = profile.project_matched_return(transfer)
                    && edge.kind == kind
                    && edge.proof == ProofStatus::Proven
                    && edge.completeness == EvidenceCompleteness::Complete
                    && edge.origin.as_ref() == Some(&handle)
                    && edge.source == exit
                    && edge.target.procedure() == caller
                    && artifact_matches_snapshot(edge.target.procedure().artifact(), hashes)
                    && let (Some(call_point), Some(callee_exit), Some(continuation)) = (
                        caller.point_handle(call.point).and_then(|point| point_anchor(&point, hashes)),
                        point_anchor(&edge.source, hashes), point_anchor(&edge.target, hashes),
                    )
                {
                    normal_matched = kind == IcfgEdgeKind::NormalReturn;
                    exceptional_matched = kind == IcfgEdgeKind::ExceptionalReturn;
                    evidence.matched_returns.push(json!({
                        "kind": if normal_matched { "NORMAL_RETURN" } else { "EXCEPTIONAL_RETURN" },
                        "proof": "PROVEN_COMPLETE_MATCHED_RETURN", "call_site_id": call.id.get(),
                        "call_point": call_point, "callee_exit": callee_exit,
                        "caller_continuation": continuation, "callee": identity,
                        "scope": if normal_matched { "IF_EXACT_CALLEE_ENTERED" }
                            else { "IF_EXACT_CALLEE_EXITS_EXCEPTIONALLY" },
                        "caller_evaluation": "PROVEN_AT_CALL_POINT",
                        "caller_evaluation_scope": "ONLY_THIS_CALL_POINT_NOT_ITS_PRECEDING_EVALUATIONS",
                        "caller_exceptional_continuation": if normal_matched { "UNREACHABLE_AFTER_THIS_CALL_POINT" } else { "MATCHED" },
                        "caller_conversion_may_run_user_code": transfers.caller_conversion_may_run_user_code,
                        "throw_point": throw_point, "exception_identity": "OPEN", "catch_matching": "OPEN",
                        "native_basis": ["IcfgProvider.call_transfers", "IcfgProvider.exit_profile",
                            "IcfgExitProfile.project_matched_return"],
                    }));
                }
            }
            all_normal &= normal_body && normal_matched;
            if !normal_body || !normal_matched {
                reasons.push(format!("callee {identity} has no all-normal-completion certificate"));
            }
            targets.push(json!({
                "callee": identity,
                "callee_body_normal_completion": if normal_body { "PROVEN" } else { "OPEN" },
                "normal_completion_basis": "FlowState.procedure_normal_completion_projection",
                "normal_completion_source_snapshot_matches": projection_snapshot_matches,
                "normal_completion_open_reasons": normal_projection.answer(target)
                    .map(|answer| answer.open_reasons().iter().map(|reason| format!("{reason:?}")).collect::<Vec<_>>())
                    .unwrap_or_else(|| vec!["procedure absent from native closure".to_owned()]),
                "normal_matched_return": normal_matched,
                "exceptional_matched_return": exceptional_matched,
                "normal_return_absent": if no_normal_return { "PROVEN" } else { "NOT_PROVEN" },
            }));
        }
        if request_is_active(cancel) && all_normal {
            evidence.normal_completions.insert(call.id);
            row["normal_completion"] = json!("PROVEN");
        }
        if request_is_active(cancel) && all_nonreturning {
            evidence.nonreturning.insert(call.id);
            row["normal_return_absent"] = json!("PROVEN");
        }
        row["targets"] = json!(targets);
        row["open_reasons"] = json!(reasons);
        evidence.calls.push(row);
    }
    if !request_is_active(cancel) || budget.first_refusal().is_some() || cfg_budget.refusal_count() > 0
        || evidence.query_termination.is_some()
    {
        // 请求中止必须撤回整个组合账本；前面已写入的局部结果不能留下 PROVEN。
        let reason = if !request_is_active(cancel) {
            "native call-completion request was cancelled or reached its soft deadline"
        } else {
            "native call-completion request failed or exhausted its budget"
        };
        if evidence.query_termination.is_none() {
            evidence.query_termination = Some(if cancel.is_cancelled() { QueryTermination::Cancelled } else {
                QueryTermination::BudgetExhausted(reason.to_owned())
            });
        }
        evidence.evaluations.clear();
        evidence.normal_completions.clear();
        evidence.nonreturning.clear();
        evidence.matched_returns.clear();
        for row in &mut evidence.calls {
            row["caller_evaluation"] = json!("OPEN");
            row["normal_completion"] = json!("OPEN");
            row["normal_return_absent"] = json!("NOT_PROVEN");
            if let Some(reasons) = row["open_reasons"].as_array_mut() {
                reasons.push(json!(reason));
            }
            if let Some(targets) = row["targets"].as_array_mut() {
                for target in targets {
                    target["callee_body_normal_completion"] = json!("OPEN");
                    target["normal_return_absent"] = json!("NOT_PROVEN");
                    target["normal_matched_return"] = json!(false);
                    target["exceptional_matched_return"] = json!(false);
                    if let Some(reasons) = target["normal_completion_open_reasons"].as_array_mut() {
                        reasons.push(json!(reason));
                    }
                }
            }
        }
    }
    evidence
}

/// Native all-path composition over a finite, explicitly delimited consumer.
/// The collective-cut check uses Bifrost's budgeted walker; no RQG graph walk
/// or custom graph representation is introduced.
fn control_certificate(
    procedure: &ProcedureHandle,
    derivation: &FlowStateDerivation,
    observations: &BTreeSet<ProgramPointId>,
    before_effect_observations: &BTreeSet<ProgramPointId>,
    continuations: Option<&ProcedureContinuationProjection>,
    completion: &CallCompletionEvidence,
    discovered: &DiscoveredClosure,
    source_hashes: &BTreeMap<&str, &str>,
    cancellation: &CancellationToken,
) -> Value {
    let mut budget = CfgAlgorithmBudget::default();
    let excluded = match normal_completion_exception_edges(
        procedure, &completion.normal_completions,
        &mut CfgAlgorithmRequest::new(&mut budget, cancellation),
    ) {
        Ok(excluded) => excluded,
        Err(reason) => return json!({
            "normal_return_must": "OPEN", "all_local_paths_must": "OPEN",
            "request_interrupted": !request_is_active(cancellation) || budget.refusal_count() > 0,
            "reasons": [format!("native call-exception projection remains open: {reason:?}")],
        }),
    };
    if let Some(continuations) = continuations {
        let native_graph = continuations.graph();
        let graph = FeasibleSuccessors::new(&native_graph, excluded);
        control_certificate_over_graph(procedure, derivation, observations, before_effect_observations,
            continuations.normal_return_is_absent(), completion, discovered, source_hashes,
            cancellation, &mut budget, &graph)
    } else {
        let graph = FeasibleSuccessors::new(procedure.semantics(), excluded);
        control_certificate_over_graph(procedure, derivation, observations, before_effect_observations,
            false, completion, discovered, source_hashes, cancellation, &mut budget, &graph)
    }
}

/// Reachability、循环和 postdominance 始终在相同原生可行视图上查询。
fn control_certificate_over_graph<G>(
    procedure: &ProcedureHandle,
    derivation: &FlowStateDerivation,
    observations: &BTreeSet<ProgramPointId>,
    before_effect_observations: &BTreeSet<ProgramPointId>,
    native_normal_return_absent: bool,
    completion: &CallCompletionEvidence,
    discovered: &DiscoveredClosure,
    source_hashes: &BTreeMap<&str, &str>,
    cancellation: &CancellationToken,
    budget: &mut CfgAlgorithmBudget,
    graph: &G,
) -> Value
where G: DenseBidirectionalGraph<Node = ProgramPointId, Edge = ControlEdgeId>,
{
    let semantics = procedure.semantics();
    let mut reasons = BTreeSet::new();
    let mut request = CfgAlgorithmRequest::new(budget, cancellation);
    let reachability = entry_control_reachability(procedure, &mut request);
    let Ok((_, control_closed)) = reachability else {
        return json!({"normal_return_must": "OPEN", "all_local_paths_must": "OPEN",
                      "request_interrupted": !request_is_active(cancellation) || request.budget.refusal_count() > 0,
                      "reasons": ["native entry reachability unavailable or budget exhausted"]});
    };
    let Ok(reachable) = forward_reachability(graph, semantics.entry_point(), &mut request) else {
        return json!({"normal_return_must": "OPEN", "all_local_paths_must": "OPEN",
                      "request_interrupted": !request_is_active(cancellation) || request.budget.refusal_count() > 0,
                      "reasons": ["native projected reachability unavailable or budget exhausted"]});
    };
    let entry = semantics.entry_point();
    let normal_exit = semantics.normal_exit_point();
    let exceptional_exit = semantics.exceptional_exit_point();
    let candidates = observations
        .iter()
        .copied()
        .filter(|point| *point != entry && reachable.contains(graph, *point))
        .collect::<Vec<_>>();
    if native_normal_return_absent {
        reasons.insert("Bifrost workspace continuation projection proves no normal return");
    }
    let normal_live = reachable.contains(graph, normal_exit) && !native_normal_return_absent;
    let exceptional_live = reachable.contains(graph, exceptional_exit);
    let dominance =
        derivation.any_candidate_dominates_targets(procedure, &candidates, &[normal_exit]);
    let mut normal_must =
        normal_live && !candidates.is_empty() && dominance.as_deref() == Some(&[true][..]);
    let bypass = forward_reachability_avoiding(
        graph,
        entry,
        |point| candidates.contains(&point),
        &mut request,
    );
    let Ok(bypass) = bypass else {
        return json!({"normal_return_must": "OPEN", "all_local_paths_must": "OPEN",
                      "normal_exit_reachable": normal_live, "request_interrupted": true,
                      "reasons": ["native observation-avoiding reachability unavailable"]});
    };
    if control_closed && normal_live && !candidates.is_empty() {
        normal_must |= !bypass.contains(graph, normal_exit);
    }
    let loops = loop_regions(graph, &mut request);
    let postdominance = postdominators(
        graph,
        entry,
        normal_exit,
        exceptional_exit,
        &mut request,
    );
    let cycle_before_observation = match loops {
        Ok(loops) => loops.regions.iter().any(|region| {
            region
                .members
                .iter()
                .any(|point| bypass.contains(graph, *point))
        }),
        Err(_) => {
            reasons.insert("native cycle coverage unavailable");
            true
        }
    };
    let nonreturn_before_observation = match postdominance {
        Ok(postdominance) => postdominance.non_exiting_regions.iter().any(|region| {
            region
                .members
                .iter()
                .any(|point| bypass.contains(graph, *point))
        }),
        Err(_) => {
            reasons.insert("native non-exiting-region coverage unavailable");
            true
        }
    };
    // A resolved call may still diverge inside its callee. This adapter does
    // not silently equate dispatch closure with a termination proof.
    let call_before_observation = semantics.call_sites().iter().any(|call| {
        !completion.normal_completions.contains(&call.id)
            && (bypass.contains(graph, call.point)
                || (candidates.contains(&call.point)
                    && !before_effect_observations.contains(&call.point)))
    });
    let runtime_gaps_before_observation = semantics
        .gaps()
        .iter()
        .filter(|gap| has_runtime_execution_obligation(gap))
        .filter(|gap| !call_target_refinement_call(semantics, gap)
            .is_some_and(|call| completion.evaluations.contains(&call)))
        .filter(|gap| {
            runtime_execution_is_region_scoped(gap)
                || bypass.contains(graph, gap.point)
                // An AfterEffects endpoint cannot hide a possibly divergent
                // execution within its own point. A BeforeEffects endpoint
                // has already observed the incoming value before that work.
                || (candidates.contains(&gap.point)
                    && !before_effect_observations.contains(&gap.point))
        })
        .map(runtime_gap_evidence)
        .collect::<Vec<_>>();
    let normal_bypass = normal_live && bypass.contains(graph, normal_exit);
    let exceptional_bypass = exceptional_live && bypass.contains(graph, exceptional_exit);
    if !control_closed {
        reasons.insert("consumer entry/control coverage remains open");
    }
    if candidates.is_empty() {
        reasons.insert("no source-bound exact observation candidate");
    }
    if !normal_live {
        reasons.insert("no reachable normal exit; no vacuous normal-return proof");
    }
    if normal_bypass {
        reasons.insert("native CFG retains a normal-exit path bypassing observations");
    }
    if exceptional_bypass {
        reasons.insert("native CFG retains an exceptional-exit bypass");
    }
    if cycle_before_observation {
        reasons.insert("a native cyclic region is reachable before an observation");
    }
    if nonreturn_before_observation {
        reasons.insert("a native non-exiting region is reachable before an observation");
    }
    if call_before_observation {
        reasons.insert("a pre-observation callee has no all-path completion certificate");
    }
    if !runtime_gaps_before_observation.is_empty() {
        reasons.insert(
            "pre-observation implicit/runtime execution has no all-path completion certificate",
        );
    }
    let interrupted = !request_is_active(cancellation) || request.budget.refusal_count() > 0;
    if interrupted {
        reasons.insert("native control request was cancelled, reached its deadline or exhausted its budget");
        normal_must = false;
    }
    let all_local = !interrupted
        && control_closed
        && !candidates.is_empty()
        && (normal_live || exceptional_live)
        && !normal_bypass
        && !exceptional_bypass
        && !cycle_before_observation
        && !nonreturn_before_observation
        && !call_before_observation
        && runtime_gaps_before_observation.is_empty();
    json!({
        "scope": "AFTER_EXACT_NATIVE_DELIVERY_IN_THIS_CONSUMER_INVOCATION",
        "normal_return_must": if normal_must { "PROVEN" } else { "NOT_PROVEN" },
        "all_local_paths_must": if all_local { "PROVEN" } else { "OPEN" },
        "normal_exit_reachable": normal_live, "exceptional_exit_reachable": exceptional_live,
        "normal_exit_bypass": normal_bypass, "exceptional_exit_bypass": exceptional_bypass,
        "control_inventory_closed": control_closed,
        "request_interrupted": interrupted,
        "cycle_before_observation": cycle_before_observation,
        "nonreturn_before_observation": nonreturn_before_observation,
        "callee_body_completion": callee_completion_rows(procedure, discovered, source_hashes, cancellation),
        "matched_return_edges": completion.matched_returns,
        "call_completion": completion.calls,
        "callee_body_completion_chains": callee_completion_chains(procedure, discovered, source_hashes, cancellation),
        "pre_observation_call_completion_open": call_before_observation,
        "pre_observation_runtime_execution_open": !runtime_gaps_before_observation.is_empty(),
        "runtime_execution_gaps_before_observation": runtime_gaps_before_observation,
        "observation_points": candidates.iter().map(|point| point.get()).collect::<Vec<_>>(),
        "normal_exit_point": normal_exit.get(), "exceptional_exit_point": exceptional_exit.get(),
        "native_basis": ["FlowState.any_candidate_dominates_targets", "entry_control_reachability",
                         "ProcedureContinuationProjection.graph", "FeasibleSuccessors",
                         "forward_reachability_avoiding", "loop_regions", "postdominators",
                         "IcfgProvider.call_transfers", "call_target_refinement_call",
                         "procedure_normal_completion_projection"],
        "reasons": reasons,
    })
}

pub(crate) fn certify_consumer_usage(input: ConsumerClosureInput<'_>) -> (Value, Option<QueryTermination>) {
    let procedure = &input.inventory.procedure;
    let semantics = procedure.semantics();
    let formal_carrier = ValueFlowCarrier::for_value(input.formal.clone());
    let formal_valid = input.formal.procedure() == procedure
        && Arc::ptr_eq(input.formal.procedure().artifact(), procedure.artifact())
        && matches!(
            semantics.value(input.formal.id()).map(|value| &value.kind),
            Some(SemanticValueKind::Parameter { .. })
        )
        && input.plan.sink(input.formal_sink).is_some_and(|sink| {
            sink.point().procedure() == procedure
                && Arc::ptr_eq(sink.point().procedure().artifact(), procedure.artifact())
                && sink.point().id() == semantics.entry_point()
                && sink.carrier() == &formal_carrier
                && sink.proof() == &ProofStatus::Proven
                && sink.completeness() == &EvidenceCompleteness::Complete
        });
    let state = input
        .derivation
        .filter(|state| state.result_observation_account_is_available(procedure));
    let anchored = artifact_matches_snapshot(procedure.artifact(), input.source_hashes)
        && input
            .plan
            .mounted_procedures()
            .all(|mounted| artifact_matches_snapshot(mounted.artifact(), input.source_hashes));
    let projection_complete = input.inventory.complete
        && input.inventory.open_reasons.is_empty()
        && input.inventory.observations.iter().all(|observation| {
            observation.kind != "FORMAL_ENTRY"
                && observation.sink.point().procedure() == procedure
                && Arc::ptr_eq(
                    observation.sink.point().procedure().artifact(),
                    procedure.artifact(),
                )
                && observation.sink.proof() == &ProofStatus::Proven
                && observation.sink.completeness() == &EvidenceCompleteness::Complete
                && input.plan.sinks().any(|(_, sink)| {
                    sink.key() == observation.sink.key()
                        && sink.carrier() == observation.sink.carrier()
                        && sink.point() == observation.sink.point()
                        && sink.phase() == observation.sink.phase()
                })
        });
    let observation_account_closed = formal_valid
        && anchored
        && state.is_some_and(|state| {
            state.result_observations_are_complete(
                procedure,
                &[semantics.entry_point()],
                &[input.formal.id()],
            )
        });
    let exact_reads = state
        .filter(|_| formal_valid && anchored)
        .map(|state| exact_incoming_reads(procedure, state, input.formal.id()))
        .unwrap_or_default();
    let discovery_closed = !input.discovered.truncated
        && input.discovered.skipped.is_empty()
        && input.discovered.boundaries.is_empty()
        && input.discovered.summary_cuts.is_empty()
        && input.plan.discovery_complete()
        && !input.plan.has_ambiguous_dispatch();
    let runtime_execution_gaps = semantics
        .gaps()
        .iter()
        .filter(|gap| has_runtime_execution_obligation(gap))
        .map(runtime_gap_evidence)
        .collect::<Vec<_>>();
    let completion = call_completion_evidence(
        input.workspace, procedure, input.discovered, input.evaluation_inputs, input.source_hashes, input.cancellation,
    );
    let mut query_termination = completion.query_termination.clone();
    let mut runtime_budget = CfgAlgorithmBudget::default();
    let runtime_reachability = {
        let mut request = CfgAlgorithmRequest::new(&mut runtime_budget, input.cancellation);
        entry_control_reachability(procedure, &mut request).ok().and_then(|(_, closed)| {
            let excluded = normal_completion_exception_edges(
                procedure, &completion.normal_completions, &mut request,
            ).ok()?;
            let graph = FeasibleSuccessors::new(semantics, excluded);
            forward_reachability(&graph, semantics.entry_point(), &mut request).ok()
                .map(|reachable| (reachable, closed))
        })
    };
    // 完整原生入口可达性才能排除死语句；区域义务即使标记点不可达也不能删除。
    let runtime_execution_closed = runtime_reachability.as_ref().is_some_and(|(reachable, closed)| {
        *closed
            && request_is_active(input.cancellation)
            && semantics.call_sites().iter()
                .filter(|call| reachable.contains(semantics, call.point))
                .all(|call| completion.normal_completions.contains(&call.id))
            && semantics.gaps().iter()
                .filter(|gap| has_runtime_execution_obligation(gap))
                .filter(|gap| runtime_execution_is_region_scoped(gap)
                    || reachable.contains(semantics, gap.point))
                .all(|gap| call_target_refinement_call(semantics, gap)
                    .is_some_and(|call| completion.evaluations.contains(&call)))
    });
    let mut certificates = Vec::new();
    for (source_id, source) in input.plan.sources() {
        let native_return =
            is_native_return_source(source) && source.point().procedure() != procedure;
        let delivery = (native_return && formal_valid && anchored)
            .then(|| delivery_witness(&input, source_id))
            .flatten();
        let formal_meeting_present = input.result.meetings().iter().any(|meeting| {
            meeting.source() == source_id && meeting.sink() == input.formal_sink
        });
        let formal_delivery = if delivery.is_some() { "PROVEN" }
            else if !formal_meeting_present && input.result.is_complete() && discovery_closed
                && formal_valid && anchored && request_is_active(input.cancellation) {
                "NOT_REACHED_IN_THIS_PLAN"
            } else { "OPEN" };
        let mut reached_any = false;
        let mut proven_observations = Vec::new();
        let mut exact_points = BTreeSet::new();
        let mut before_effect_points = BTreeSet::new();
        for observation in &input.inventory.observations {
            let Some((sink_id, sink)) = input
                .plan
                .sinks()
                .find(|(_, sink)| sink.key() == observation.sink.key())
            else {
                continue;
            };
            let meetings = input
                .result
                .meetings()
                .iter()
                .filter(|meeting| meeting.source() == source_id && meeting.sink() == sink_id)
                .collect::<Vec<_>>();
            reached_any |= !meetings.is_empty(); // Unproven is never a negative.
            if meetings
                .iter()
                .any(|meeting| meeting.may_status() == ValueFlowMayStatus::Proven)
            {
                let exact =
                    carrier_is_exact_read(observation.sink.carrier(), input.formal, &exact_reads)
                        && observation.sink.point().procedure() == procedure
                        && Arc::ptr_eq(
                            observation.sink.point().procedure().artifact(),
                            procedure.artifact(),
                        )
                        && sink.carrier() == observation.sink.carrier()
                        && sink.point() == observation.sink.point()
                        && sink.phase() == observation.sink.phase()
                        && observation.sink.proof() == &ProofStatus::Proven
                        && observation.sink.completeness() == &EvidenceCompleteness::Complete;
                if exact {
                    exact_points.insert(observation.sink.point().id());
                    if observation.sink.phase() == ValueFlowObservationPhase::BeforeEffects {
                        before_effect_points.insert(observation.sink.point().id());
                    }
                }
                proven_observations.push(
                    json!({"sink_id": sink_id.get(), "kind": observation.kind,
                    "source": observation.source, "point": observation.sink.point().id().get(),
                    "incoming_identity_closed": exact, "native_may": "Proven"}),
                );
            }
        }
        let control = match (state, delivery.as_ref()) {
            (Some(state), Some(_)) => control_certificate(
                procedure,
                state,
                &exact_points,
                &before_effect_points,
                input.continuations,
                &completion,
                input.discovered,
                input.source_hashes,
                input.cancellation,
            ),
            _ => json!({"normal_return_must": "OPEN", "all_local_paths_must": "OPEN",
                        "matched_return_edges": completion.matched_returns,
                        "call_completion": completion.calls,
                        "matched_return_edges_scope": "INDEPENDENT_OF_PRODUCER_DELIVERY",
                        "reasons": ["complete native producer delivery or exact FlowState unavailable"]}),
        };
        if query_termination.is_none() && control["request_interrupted"] == true {
            query_termination = Some(if input.cancellation.is_cancelled() { QueryTermination::Cancelled } else {
                QueryTermination::BudgetExhausted("native consumer control query stopped".to_owned())
            });
        }
        let negative_closed = delivery.is_some()
            && observation_account_closed
            && projection_complete
            && discovery_closed
            && input.result.is_complete()
            && request_is_active(input.cancellation)
            && runtime_execution_closed
            && !reached_any;
        // The plan's meetings also include observations reached via other
        // formals. Keep those records without claiming a usage of this binding.
        let observed_after_delivery = delivery.is_some() && !exact_points.is_empty();
        certificates.push(json!({
            "source_id": source_id.get(), "source": point_anchor(source.point(), input.source_hashes),
            "native_return_source": native_return, "delivery": delivery,
            "formal_delivery": formal_delivery,
            "observation": if negative_closed { "UNUSED_IN_THIS_CONSUMER_INVOCATION" }
                else if observed_after_delivery { "SOURCE_BOUND_MAY" } else { "UNKNOWN" },
            "observations": proven_observations, "control": control,
            "negative_certificate": {
                "status": if negative_closed { "CLOSED" } else { "OPEN" },
                "scope": "ONLY_THIS_SELECTED_CONSUMER_BODY_AFTER_PROVEN_DELIVERY",
                "claim": if negative_closed {
                    "The delivered producer value has no represented or omitted observation in this consumer body; the prior call-argument delivery is still usage outside this scope."
                } else { "No negative claim is established for this consumer body." },
                "native_delivery_proven": delivery.is_some(),
                "formal_identity_matches": formal_valid,
                "source_snapshot_matches": anchored,
                "observation_projection_complete": projection_complete,
                "native_observation_account_closed": observation_account_closed,
                "native_discovery_closed": discovery_closed,
                "native_result_complete": input.result.is_complete(),
                "consumer_has_no_explicit_call_sites": semantics.call_sites().is_empty(),
                "consumer_runtime_execution_account_closed": runtime_execution_closed,
                "any_meeting_including_unproven": reached_any,
                "cancelled": input.cancellation.is_cancelled(),
                "soft_deadline_passed": input.cancellation.soft_deadline_passed(),
            },
        }));
    }
    let return_coverage = combine_return_certificates(
        input.producer_returns, input.schema_id, input.plan, &certificates,
        input.result.is_complete(), discovery_closed, !request_is_active(input.cancellation),
    );
    if query_termination.is_none() && runtime_budget.refusal_count() > 0 {
        query_termination = Some(QueryTermination::BudgetExhausted("native runtime coverage query stopped".to_owned()));
    }
    (json!({
        "schema": "rqg.graph.consumer_usage_closure.v1",
        "scope": "CONSUMER_INVOCATION_AFTER_NATIVE_PRODUCER_DELIVERY",
        "source_snapshot_sha256": input.source_snapshot_sha256,
        "plan_fingerprint": input.plan.public_fingerprint().to_string(),
        "root": procedure_wire_id(input.plan.root()), "consumer": procedure_wire_id(procedure),
        "binding_index": input.binding_index, "formal_value_id": input.formal.id().get(),
        "formal_sink_id": input.formal_sink.get(),
        "observation_inventory_reasons": input.inventory.open_reasons,
        "native_termination": format!("{:?}", input.result.result().termination()),
        "closure_ledger": {
            "native_plan_discovery_complete": input.plan.discovery_complete(),
            "native_plan_discovery_status": format!("{:?}", input.plan.discovery_status()),
            "first_incomplete_input": input.plan.first_incomplete_cause().map(|cause| format!("{cause:?}")),
            "ambiguous_dispatch": input.plan.has_ambiguous_dispatch(),
            "discovered_procedures": input.discovered.procedures.iter().map(procedure_wire_id).collect::<Vec<_>>(),
            "skipped_procedure_count": input.discovered.skipped.len(),
            "boundary_count": input.discovered.boundaries.len(),
            "summary_cut_count": input.discovered.summary_cuts.len(),
            "truncated": input.discovered.truncated,
            "native_observation_count": input.inventory.observations.len(),
            "runtime_execution_gaps": runtime_execution_gaps,
            "scope_excludes_other_callers_and_entries": true,
        },
        "certificates": certificates,
        "producer_return_coverage": return_coverage,
        "whole_program_unused": "NOT_PROVEN", "unconditional_all_path_must": "NOT_PROVEN",
        "limitations": ["Each proof starts after the exact native delivery, not at every possible program entry.",
                        "Module/global origins are not promoted to MUST by this adapter.",
                        "Normal-return MUST excludes exceptional, looping and non-returning executions; all_local_paths_must records those axes separately.",
                        "An open candidate, caller inventory or unmatched return route cannot be closed by one retained witness.",
                        "A closed negative concerns the selected consumer body; it does not erase the preceding call-argument usage."],
    }), query_termination)
}
