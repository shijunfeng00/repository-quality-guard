//! RQG 领域返回全集组合；返回身份、控制覆盖与派发事实均由 Bifrost 提供。
use std::collections::{BTreeMap, BTreeSet};
use brokk_bifrost_analysis::analyzer::semantic::{
    CallBinding, CandidateCoverage, EvidenceCompleteness, IcfgProvider, ProcedureHandle,
    ProgramPointId, ProofStatus, SemanticBudget, SemanticCapability, SemanticEffect,
    SemanticOutcome, SemanticRequest, SourceMappingKind, ValueFlowKind, ValueId,
};
use brokk_bifrost_core::cancellation::CancellationToken;
use brokk_bifrost_flow::analyzer::semantic::cfg_algorithms::{
    CfgAlgorithmBudget, CfgAlgorithmRequest, forward_reachability_avoiding,
};
use brokk_bifrost_flow::dataflow::SemanticInputStatus;
use brokk_bifrost_flow::flow_state::{entry_control_reachability, procedure_wire_id};
use brokk_bifrost_flow::value_flow::{
    BindingCoverage, CallSiteCoverage, DiscoveredClosure, DispatchStatus, ValueFlowCarrier,
    ValueFlowPlan, ValueFlowSourceSpec,
};
use serde_json::{Value, json};
use rqg_graph::QueryTermination;
use super::{ReturnProducer, artifact_matches_snapshot, point_anchor, request_is_active, semantic_query_termination};

/// 多目标也可穷尽；唯一目标不是范围完整性的必要条件。
pub(crate) fn dispatch_is_closed(coverage: &CallSiteCoverage) -> bool {
    !coverage.truncated && !coverage.has_uncovered_boundary && !coverage.entered.is_empty()
        && coverage.bindings.len() == coverage.entered.len()
        && coverage.bindings.iter().all(|binding| matches!(binding,
            BindingCoverage::Answered { status: SemanticInputStatus::Complete }))
        && matches!(coverage.dispatch, DispatchStatus::Resolved {
            status: SemanticInputStatus::Complete, coverage: CandidateCoverage::Exhaustive })
}

pub(crate) struct ProducerReturnCoverage {
    pub schema_id: String,
    procedure: ProcedureHandle,
    selected: BTreeSet<(ProgramPointId, ValueId)>,
    pub complete: bool,
    pub dispatch_complete: bool,
    pub query_termination: Option<QueryTermination>,
    report: Value,
}
impl ProducerReturnCoverage {
    pub fn contains_source(&self, source: &ValueFlowSourceSpec) -> bool {
        let ValueFlowCarrier::Value(value) = source.carrier() else { return false };
        source.point().procedure() == &self.procedure && value.procedure() == &self.procedure
            && self.selected.contains(&(source.point().id(), value.id()))
    }
    pub fn source_ids(&self, plan: &ValueFlowPlan) -> Vec<u32> {
        plan.sources().filter_map(|(id, source)| self.contains_source(source).then_some(id.get())).collect()
    }
    pub fn render(&self, plan: Option<&ValueFlowPlan>) -> Value {
        let mut report = self.report.clone();
        if let Some(plan) = plan { report["source_ids"] = json!(self.source_ids(plan)); }
        report
    }
}

/// literal/alias 认证由现有端点投影完成；这里只组合正常返回全集。
pub(crate) fn producer_return_coverage(
    workspace: &brokk_bifrost_analysis::analyzer::WorkspaceAnalyzer,
    producer: &ReturnProducer<'_>, procedure: &ProcedureHandle,
    selected: &BTreeSet<(ProgramPointId, ValueId)>, literal_inventory_matches: bool,
    discovered: &DiscoveredClosure, hashes: &BTreeMap<&str, &str>, cancel: &CancellationToken,
) -> ProducerReturnCoverage {
    let semantics = procedure.semantics();
    let mut reasons = BTreeSet::new();
    let mut budget = CfgAlgorithmBudget::default();
    let mut request = CfgAlgorithmRequest::new(&mut budget, cancel);
    let reachability = entry_control_reachability(procedure, &mut request).ok();
    let mut native_sources = BTreeSet::new();
    let mut returns = Vec::new();
    let mut source_quality_closed = true;
    for point in semantics.points() {
        for event in &point.events {
            let SemanticEffect::ValueFlow {
                kind: ValueFlowKind::Return | ValueFlowKind::IndexedReturn { ordinal: 0 }, source, ..
            } = event.effect else { continue };
            native_sources.insert((point.id, source));
            let exact = semantics.source_mapping(point.source)
                .is_some_and(|mapping| mapping.kind == SourceMappingKind::Exact);
            let proven = semantics.evidence_row(event.evidence).is_some_and(|evidence| {
                evidence.proof == ProofStatus::Proven && evidence.completeness == EvidenceCompleteness::Complete
            });
            source_quality_closed &= exact && proven;
            returns.push(json!({
                "point_id": point.id.get(), "value_id": source.get(),
                "source": procedure.point_handle(point.id).and_then(|point| point_anchor(&point, hashes)),
                "native_proven_complete": proven, "exact_source": exact,
                "schema_source_selected": selected.contains(&(point.id, source)),
                "entry_reachable": reachability.as_ref().map(|(reachable, _)| reachable.contains(semantics, point.id)),
            }));
        }
        if point.events.iter().any(|event| matches!(event.effect, SemanticEffect::ProcedureReturn { .. }))
            && !native_sources.iter().any(|(returned, _)| *returned == point.id) {
            source_quality_closed = false;
            reasons.insert("a native procedure return has no represented return-value source");
        }
    }
    let return_points: BTreeSet<_> = native_sources.iter().map(|(point, _)| *point).collect();
    let normal_reachable = reachability.as_ref()
        .is_some_and(|(reachable, _)| reachable.contains(semantics, semantics.normal_exit_point()));
    let control_closed = reachability.as_ref().is_some_and(|(_, complete)| *complete);
    let normal_covered = normal_reachable && !return_points.is_empty()
        && forward_reachability_avoiding(semantics, semantics.entry_point(),
            |point| return_points.contains(&point), &mut request)
        .is_ok_and(|bypass| !bypass.contains(semantics, semantics.normal_exit_point()));
    let mut semantic_budget = SemanticBudget::default();
    let mut query_termination = None;
    let normal_profile_closed = match (procedure.point_handle(semantics.entry_point()),
        procedure.point_handle(semantics.normal_exit_point())) {
        (Some(entry), Some(exit)) => {
            let outcome = workspace.icfg_provider().exit_profile(
                &entry, &exit, &mut SemanticRequest::new(&mut semantic_budget, cancel),
            );
            match &outcome {
                Err(error) => { query_termination = Some(QueryTermination::Failed(error.to_string())); }
                Ok(outcome) => { query_termination = semantic_query_termination(SemanticInputStatus::from_outcome(outcome)); }
            }
            matches!(outcome, Ok(SemanticOutcome::Complete { value, .. })
                if !value.has_aggregate_return_affecting_gaps() && !value.has_matched_return_affecting_gaps())
        }
        _ => false,
    };
    let native_complete = artifact_matches_snapshot(procedure.artifact(), hashes)
        && procedure.artifact().capabilities().is_available(SemanticCapability::ReturnFlow)
        && !semantics.properties().is_async && !semantics.properties().is_generator
        && control_closed && normal_covered && source_quality_closed && normal_profile_closed;
    if !literal_inventory_matches || selected != &native_sources {
        reasons.insert("the schema-bound sources do not cover every native normal return");
    }
    let mut dispatch_complete = true;
    let mut incoming = Vec::new();
    for input in &discovered.bindings {
        let bindings = input.value();
        if bindings.callee() != procedure { continue }
        let call = bindings.call();
        let native_dispatch = discovered.coverage.get(&call.durable_key());
        let normal_binding = bindings.bindings().iter().any(|binding| match binding {
            CallBinding::NormalReturn { relation, formal, .. } =>
                formal.procedure() == procedure && relation.record().is_proven_complete(),
            _ => false,
        });
        let closed = input.status() == SemanticInputStatus::Complete
            && bindings.coverage() == CandidateCoverage::Exhaustive
            && bindings.candidate().proof() == &ProofStatus::Proven
            && bindings.candidate().completeness() == &EvidenceCompleteness::Complete
            && normal_binding && native_dispatch.is_some_and(dispatch_is_closed);
        dispatch_complete &= closed;
        incoming.push(json!({
            "caller": procedure_wire_id(call.procedure()), "call_site_id": call.id().get(),
            "callee": procedure_wire_id(procedure), "complete": closed, "normal_return_binding": normal_binding,
            "dispatch_candidate_count": native_dispatch.map(|coverage| coverage.entered.len()),
            "binding_coverage": bindings.coverage().label(),
        }));
    }
    let interrupted = !request_is_active(cancel) || budget.refusal_count() > 0
        || semantic_budget.first_refusal().is_some() || query_termination.is_some();
    if interrupted && query_termination.is_none() {
        query_termination = Some(if cancel.is_cancelled() { QueryTermination::Cancelled } else {
            QueryTermination::BudgetExhausted("native producer return query stopped".to_owned())
        });
    }
    let native_complete = native_complete && !interrupted;
    let complete = native_complete && literal_inventory_matches && selected == &native_sources;
    if !native_complete { reasons.insert("native normal-return endpoint or control inventory is incomplete"); }
    if interrupted { reasons.insert("native return request failed, stopped or exhausted its budget"); }
    dispatch_complete &= !incoming.is_empty() && !interrupted;
    ProducerReturnCoverage {
        schema_id: producer.schema_id.to_owned(), procedure: procedure.clone(), selected: selected.clone(),
        complete, dispatch_complete, query_termination,
        report: json!({
            "producer": producer.declaration.fq_name_str(),
            "producer_declaration_id": producer.declaration.declaration_id().to_string(),
            "schema_symbol_id": producer.schema_id, "procedure": procedure_wire_id(procedure),
            "scope": "NORMAL_RETURNS_OF_THIS_PRODUCER_IN_THIS_NATIVE_PLAN",
            "status": if complete { "CLOSED" } else { "OPEN" },
            "native_return_inventory_complete": native_complete, "schema_return_inventory_complete": complete,
            "normal_exit_reachable": normal_reachable, "normal_exit_covered_by_returns": normal_covered,
            "native_normal_exit_profile_complete": normal_profile_closed,
            "request_interrupted": interrupted,
            "source_snapshot_matches": artifact_matches_snapshot(procedure.artifact(), hashes),
            "native_return_count": native_sources.len(), "selected_return_count": selected.len(),
            "returns": returns, "incoming_return_bindings": incoming,
            "dispatch_coverage": if dispatch_complete { "CLOSED_IN_THIS_PLAN" } else { "OPEN" },
            "open_reasons": reasons,
            "native_basis": ["SemanticEffect.ValueFlow.Return", "entry_control_reachability",
                "forward_reachability_avoiding", "IcfgProvider.exit_profile", "CallBindings.NormalReturn",
                "DiscoveredClosure.coverage"],
        }),
    }
}

/// 将同一 formal 的所有 Producer/return 独立证书合取；不能用一条 MAY 代替全集。
pub(crate) fn combine_return_certificates(
    returns: &[ProducerReturnCoverage], schema_id: &str, plan: &ValueFlowPlan,
    certificates: &[Value], native_result_complete: bool, discovery_closed: bool, interrupted: bool,
) -> Value {
    let families: Vec<_> = returns.iter().filter(|family| family.schema_id == schema_id).collect();
    let source_ids: BTreeSet<_> = families.iter().flat_map(|family| family.source_ids(plan)).collect();
    let selected: Vec<_> = certificates.iter().filter(|certificate| {
        certificate["source_id"].as_u64().and_then(|id| u32::try_from(id).ok())
            .is_some_and(|id| source_ids.contains(&id))
    }).collect();
    let accounted_sources: BTreeSet<_> = selected.iter().filter_map(|certificate| {
        certificate["source_id"].as_u64().and_then(|id| u32::try_from(id).ok())
    }).collect();
    let inventory_closed = !families.is_empty() && !source_ids.is_empty()
        && families.iter().all(|family| family.complete)
        // 相同数量不能替代身份全集；重复证书也不能抵消缺失的返回来源。
        && accounted_sources == source_ids && accounted_sources.len() == selected.len();
    let dispatch_closed = !families.is_empty() && families.iter().all(|family| family.dispatch_complete);
    let delivered: Vec<_> = selected.iter().copied().filter(|cert| cert["formal_delivery"] == "PROVEN").collect();
    let deliveries_accounted = !selected.is_empty() && selected.iter().all(|cert| {
        cert["formal_delivery"] == "PROVEN" || cert["formal_delivery"] == "NOT_REACHED_IN_THIS_PLAN"
    });
    // 本证书从精确交付之后开始；后续无关开放调用不能撤销已证明的完整 route。
    // NOT_REACHED 和 UNUSED 的各自证书仍在调用方要求完整 discovery/result。
    let closed = !interrupted && inventory_closed && dispatch_closed && deliveries_accounted
        && !delivered.is_empty();
    let normal_must = closed && delivered.iter().all(|cert| cert["control"]["normal_return_must"] == "PROVEN");
    let all_local_must = closed && delivered.iter().all(|cert| cert["control"]["all_local_paths_must"] == "PROVEN");
    let unused = closed && delivered.iter().all(|cert| cert["negative_certificate"]["status"] == "CLOSED");
    json!({
        "scope": "ALL_SELECTED_PRODUCER_RETURNS_AFTER_NATIVE_DELIVERY_IN_THIS_CONSUMER_INVOCATION",
        "status": if closed { "CLOSED" } else { "OPEN" }, "schema_symbol_id": schema_id,
        "producer_count": families.len(), "source_ids": source_ids,
        "return_inventory_complete": inventory_closed, "dispatch_coverage_complete": dispatch_closed,
        "all_native_deliveries_accounted": deliveries_accounted,
        "all_native_deliveries_proven": selected.len() == delivered.len() && !delivered.is_empty(),
        "all_selected_returns_delivered": selected.len() == delivered.len() && !delivered.is_empty(),
        "formal_delivery_ledger": selected.iter().map(|cert| json!({
            "source_id": cert["source_id"], "status": cert["formal_delivery"]
        })).collect::<Vec<_>>(),
        "native_result_complete": native_result_complete, "native_discovery_closed": discovery_closed,
        "request_interrupted": interrupted,
        "normal_return_must": if normal_must { "PROVEN" } else { "NOT_PROVEN" },
        "all_local_paths_must": if all_local_must { "PROVEN" } else { "OPEN" },
        "unused_in_selected_consumer_invocations": if unused { "PROVEN" } else { "NOT_PROVEN" },
        "whole_program_unused": "NOT_PROVEN", "unconditional_all_path_must": "NOT_PROVEN",
        "producer_returns": families.iter().map(|family| family.render(Some(plan))).collect::<Vec<_>>(),
    })
}
