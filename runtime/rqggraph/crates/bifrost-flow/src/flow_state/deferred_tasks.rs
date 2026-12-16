//! 将已认证外部 TaskSpawn 合同与原生协程结果关联；不模拟调度和执行。

use std::collections::{BTreeMap, BTreeSet};
use std::sync::Arc;

use crate::analyzer::WorkspaceAnalyzer;
use crate::analyzer::semantic::{
    CallInvocationMode, CallSiteHandle, CallSiteId, CandidateCoverage,
    DispatchResult, EvidenceCompleteness,
    ProcedureHandle, ProcedureInvocationKind, ProofStatus,
    SemanticCapability, SemanticOutcome, SemanticRequest, SemanticValueKind, SemanticWork,
    UnmaterializedExternalTarget, ValueId,
};
use crate::analyzer::semantic::oracle::model::{DispatchBoundaryKind, OracleCallContext};
use crate::analyzer::semantic_model::{
    CompiledConcurrencyEffect, CompiledSummaryInput, Completeness,
    UnmaterializedExternalSummaryCallShapeBinding,
};
use crate::semantic_summary::select_unmaterialized_flow_summary;
use crate::value_flow::{ValueFlowCache, ValueFlowProvider, WorkspaceValueFlowProvider};

use super::{FlowStateDerivation, FlowSubject, StateEventClass};

/// 一个局部读与协程构造结果相同的原生 alias witness。
#[derive(Debug, Clone)]
pub struct DeferredResultAlias {
    pub origin: ValueId,
    pub events: Vec<usize>,
}

/// 复用原生局部 alias closure；竞争来源保持 None，不能任取一个来源。
pub fn deferred_result_aliases(
    procedure: &ProcedureHandle,
    flow: &FlowStateDerivation,
    results: &BTreeMap<ValueId, CallSiteId>,
) -> BTreeMap<ValueId, Option<DeferredResultAlias>> {
    let semantics = procedure.semantics();
    let roots = flow.events.iter().filter(|event| {
        event.event_class == StateEventClass::Establish
            && results.contains_key(&event.value)
            && matches!(event.subject, FlowSubject::Binding { value }
                if semantics.value(value).is_some_and(|row| row.kind == SemanticValueKind::Local))
    }).map(|event| event.event).collect::<Vec<_>>();
    if roots.is_empty() { return BTreeMap::new(); }
    let closure = flow.exact_local_value_alias_closure(procedure, &roots);
    let mut aliases = BTreeMap::<ValueId, Option<DeferredResultAlias>>::new();
    for &read in &closure.reads {
        let event = &flow.events[read];
        if event.read_cause.is_some() || results.contains_key(&event.value) { continue; }
        let Some(witness) = flow.exact_local_alias_read_identity_witness(procedure, &closure, read)
        else { continue; };
        let Some(&first) = witness.first() else { continue; };
        let origin = flow.events[first].value;
        aliases.entry(event.value).and_modify(|known| {
            if known.as_ref().is_some_and(|known| known.origin != origin) { *known = None; }
        }).or_insert(Some(DeferredResultAlias { origin, events: witness }));
    }
    aliases
}

/// 同一次 dispatch 的唯一、完整异步目标；仅证明构造 coroutine 的身份。
pub fn exact_deferred_async_target(
    call: &CallSiteHandle,
    dispatch: &DispatchResult,
) -> Option<ProcedureHandle> {
    let semantics = call.procedure().semantics();
    let row = semantics.call_site(call.id())?;
    if row.invocation_mode != CallInvocationMode::Ordinary
        || row.result.is_none() || !row.normal_results.is_empty()
        || !semantics.evidence_row(row.evidence).is_some_and(|evidence| {
            evidence.proof == ProofStatus::Proven
                && evidence.completeness == EvidenceCompleteness::Complete
        })
        || dispatch.coverage() != CandidateCoverage::Exhaustive
        || !dispatch.boundaries().is_empty()
    { return None; }
    let [candidate] = dispatch.candidates() else { return None; };
    let target = candidate.target();
    let properties = target.semantics().properties();
    (candidate.proof() == &ProofStatus::Proven
        && candidate.completeness() == &EvidenceCompleteness::Complete
        && properties.is_async && !properties.is_generator
        && properties.invocation == ProcedureInvocationKind::Deferred)
        .then(|| target.clone())
}

/// 已激活模型在“此调用正常返回”前提下承诺的独立 Task 所有权边界。
///
/// 当前首域还要求已激活 reviewed 模型的标准默认 event-loop 前提；
/// 本组合器不证明整个运行时未被改写。body 是否进入、完成及取消独立未知。
#[derive(Debug, Clone)]
pub struct DeferredTaskActivation {
    pub scheduler: CallSiteHandle,
    pub construction: CallSiteHandle,
    pub target: ProcedureHandle,
    pub payload: ValueId,
    pub origin_value: ValueId,
    pub argument_position: usize,
    pub formal_ordinal: u32,
    pub alias_events: Vec<usize>,
    pub authority: UnmaterializedExternalTarget,
    pub binding: UnmaterializedExternalSummaryCallShapeBinding,
    pub model_premise: DeferredTaskModelPremise,
}

/// 已审阅模型的适用前提，不是本查询求出的运行时行为证明。
#[derive(Debug, Clone, Copy)]
pub enum DeferredTaskModelPremise {
    ReviewedDefaultEventLoop,
}

impl DeferredTaskModelPremise {
    pub const fn label(self) -> &'static str {
        match self { Self::ReviewedDefaultEventLoop => "ACTIVATED_REVIEWED_DEFAULT_EVENT_LOOP" }
    }
}

/// 某项证据未闭合，不代表源码中没有 Task。
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum DeferredTaskOpenReason {
    NoActiveModels,
    FlowIdentityMismatch,
    FlowUnavailable,
    QueryStopped,
    ProviderFailed { call: CallSiteId },
    DispatchUnavailable { call: CallSiteId },
    SummarySelectionOpen { call: CallSiteId },
    UnsupportedSpawnCondition { call: CallSiteId },
    PayloadBindingOpen { call: CallSiteId },
    ConstructionBindingOpen { call: CallSiteId },
    ModelCallShapeOpen { call: CallSiteId },
    DeferredOriginOpen { call: CallSiteId },
}

/// 仅列已认证实例；空清单不是“无独立调度”的完整性证明。
#[derive(Debug, Default)]
pub struct DeferredTaskActivationInventory {
    pub activations: Vec<DeferredTaskActivation>,
    pub open: Vec<DeferredTaskOpenReason>,
}

/// budget、显式取消和软截止分别由既有原生 owner 判定。
fn query_stopped(request: &SemanticRequest<'_>) -> bool {
    request.stop_observed() || request.cancellation.soft_deadline_passed()
}

/// 在既有模型、dispatch、formal binder 和 exact alias 的交点生成回执。
///
/// 不识别函数拼写，不制造调度事件，不重写 alias 或参数绑定求解器。
pub fn deferred_task_activations(
    workspace: &WorkspaceAnalyzer,
    procedure: &ProcedureHandle,
    flow: &FlowStateDerivation,
    request: &mut SemanticRequest<'_>,
) -> DeferredTaskActivationInventory {
    let provider = WorkspaceValueFlowProvider::new(workspace, ValueFlowCache::default());
    deferred_task_activations_with_provider(&provider, procedure, Some(flow), request)
}

/// 与同一请求的调用发现共享原生 dispatch、binder 和模型上下文。
pub fn deferred_task_activations_with_provider(
    provider: &WorkspaceValueFlowProvider<'_>,
    procedure: &ProcedureHandle,
    flow: Option<&FlowStateDerivation>,
    request: &mut SemanticRequest<'_>,
) -> DeferredTaskActivationInventory {
    let mut inventory = DeferredTaskActivationInventory::default();
    // 无模型、空过程也可能发生在已停止的请求中，不能由提前返回隐藏中断。
    if query_stopped(request) {
        inventory.open.push(DeferredTaskOpenReason::QueryStopped);
        return inventory;
    }
    if flow.is_some_and(|flow| flow.procedure != procedure.id()
        || !std::sync::Weak::ptr_eq(&flow.procedure_artifact, &Arc::downgrade(procedure.artifact())))
    {
        inventory.open.push(DeferredTaskOpenReason::FlowIdentityMismatch);
        return inventory;
    }
    let oracle = provider.oracle();
    let Some(active) = oracle.active_semantic_models() else {
        inventory.open.push(DeferredTaskOpenReason::NoActiveModels);
        return inventory;
    };
    let semantics = procedure.semantics();
    let mut origins = BTreeMap::<ValueId, (CallSiteHandle, ProcedureHandle)>::new();
    let mut selected = Vec::new();
    for row in semantics.call_sites() {
        if query_stopped(request) || request.budget.admit(SemanticWork {
            nested_entries: 1, ..SemanticWork::default()
        }).is_err() {
            inventory.open.push(DeferredTaskOpenReason::QueryStopped);
            return inventory;
        }
        let Some(call) = procedure.call_site_handle(row.id) else { continue; };
        let Ok(outcome) = provider.resolve_call(&call, request) else {
            inventory.open.push(DeferredTaskOpenReason::ProviderFailed { call: row.id });
            return inventory;
        };
        if query_stopped(request)
            || matches!(&outcome, SemanticOutcome::Cancelled { .. } | SemanticOutcome::ExceededBudget { .. })
        {
            inventory.open.push(DeferredTaskOpenReason::QueryStopped);
            return inventory;
        }
        // Complete 描述 target-set 闭合；外部 body 的独立缺口仍由下方
        // 受认证 summary 覆盖。不能把 Unknown/Unproven 的子集升成 Task 证明。
        let SemanticOutcome::Complete { value: dispatch, .. } = &outcome else {
            inventory.open.push(DeferredTaskOpenReason::DispatchUnavailable { call: row.id });
            continue;
        };
        if let Some(target) = exact_deferred_async_target(&call, dispatch)
            && let Some(value) = row.result
        {
            // 精确 callee 不等于调用参数有效。沿用原生 binder 证明协程对象
            // 能被此 actual/formal 形状构造，缺参/展开未知不能取得 Task 豁免。
            let [candidate] = dispatch.candidates() else { continue; };
            let bindings = provider.call_bindings(
                &call, candidate, &OracleCallContext::default(), request,
            );
            if bindings.is_err() {
                inventory.open.push(DeferredTaskOpenReason::ProviderFailed { call: row.id });
                return inventory;
            }
            if query_stopped(request)
                || matches!(&bindings, Ok(SemanticOutcome::Cancelled { .. } | SemanticOutcome::ExceededBudget { .. }))
            {
                inventory.open.push(DeferredTaskOpenReason::QueryStopped);
                return inventory;
            }
            let complete_inputs = match &bindings {
                Ok(SemanticOutcome::Complete { value, .. })
                | Ok(SemanticOutcome::Unknown { partial: Some(value), .. })
                | Ok(SemanticOutcome::Unsupported {
                    capability: SemanticCapability::AsyncSuspendResume,
                    partial: Some(value), ..
                }) => {
                    value.inputs_complete()
                }
                _ => false,
            };
            if complete_inputs {
                origins.insert(value, (call.clone(), target));
            } else {
                inventory.open.push(DeferredTaskOpenReason::ConstructionBindingOpen { call: row.id });
            }
        }
        if dispatch.coverage() != CandidateCoverage::Exhaustive
            || !dispatch.candidates().is_empty()
        { continue; }
        let [boundary] = dispatch.boundaries() else { continue; };
        let (DispatchBoundaryKind::External(Some(locator)), Some(external)) =
            (&boundary.kind, boundary.unmaterialized_external_target())
        else { continue; };
        if boundary.proof != ProofStatus::Proven || locator != external.locator()
            || external.selected_python_stdlib().is_none_or(|selection| {
                selection.source_path() != std::path::Path::new(procedure.artifact().key().path().as_str())
            })
            || row.invocation_mode != CallInvocationMode::Ordinary
            || !semantics.evidence_row(row.evidence).is_some_and(|evidence| {
                evidence.proof == ProofStatus::Proven
                    && evidence.completeness == EvidenceCompleteness::Complete
            })
        { continue; }
        let matched = active.procedure_summaries_for_external_target(external);
        let Ok(Some(summary)) = select_unmaterialized_flow_summary(&matched) else {
            inventory.open.push(DeferredTaskOpenReason::SummarySelectionOpen { call: row.id });
            continue;
        };
        // 原生精确 class-constructor 路径已给出完整 boundary，无 residual
        // dispatch 原因；这不要求模型声称覆盖所有子类的 virtual override。
        // 普通 receiver 的边界未闭合时，仍要求现有 covers_overrides 合同。
        if summary.record.completeness != Completeness::Complete
            || summary.record.normal_continuation_absent
            || (external.has_receiver() && !summary.record.covers_overrides
                && !(boundary.completeness == EvidenceCompleteness::Complete
                    && boundary.partial_cause.is_none()))
        { continue; }
        let Some(binding) = summary.bind_unmaterialized_call_shape(external) else {
            inventory.open.push(DeferredTaskOpenReason::PayloadBindingOpen { call: row.id });
            continue;
        };
        for effect in summary.concurrency_effects() {
            let CompiledConcurrencyEffect::TaskSpawn { callable, condition, timer, .. } = effect
            else { continue; };
            if condition.is_some() || timer.is_some() {
                inventory.open.push(DeferredTaskOpenReason::UnsupportedSpawnCondition { call: row.id });
                continue;
            }
            let CompiledSummaryInput::Parameter { ordinal } = callable else { continue; };
            let Some(mapping) = binding.actual_to_formal().filter(|map| map.len() == row.arguments.len())
            else {
                inventory.open.push(DeferredTaskOpenReason::PayloadBindingOpen { call: row.id });
                continue;
            };
            let mut positions = mapping.iter().enumerate().filter(|(_, formal)| **formal == *ordinal);
            // 首个 reviewed 域只开放 TaskSpawn payload。额外显式 formal
            // 可替换调度环境（例如 loop）；不以函数名或自制参数绑定忽略它。
            if mapping.iter().any(|formal| formal != ordinal) {
                inventory.open.push(DeferredTaskOpenReason::ModelCallShapeOpen { call: row.id });
                continue;
            }
            let (Some((position, _)), None) = (positions.next(), positions.next()) else {
                inventory.open.push(DeferredTaskOpenReason::PayloadBindingOpen { call: row.id });
                continue;
            };
            selected.push((call.clone(), row.arguments[position].value, position, *ordinal,
                external.clone(), binding.clone()));
        }
    }
    let results = origins.iter().map(|(value, (call, _))| (*value, call.id())).collect();
    // 闭合的无构造域无需派生 alias；有构造却无 flow 时必须保留开放状态。
    if flow.is_none() && !origins.is_empty() {
        inventory.open.push(DeferredTaskOpenReason::FlowUnavailable);
        return inventory;
    }
    let aliases = flow.map(|flow| deferred_result_aliases(procedure, flow, &results))
        .unwrap_or_default();
    for (scheduler, payload, argument_position, formal_ordinal, authority, binding) in selected {
        if query_stopped(request) {
            inventory.activations.clear();
            inventory.open.push(DeferredTaskOpenReason::QueryStopped);
            return inventory;
        }
        let alias = aliases.get(&payload).and_then(Option::as_ref);
        let origin_value = alias.map_or(payload, |alias| alias.origin);
        let Some((construction, target)) = origins.get(&origin_value) else {
            inventory.open.push(DeferredTaskOpenReason::DeferredOriginOpen { call: scheduler.id() });
            continue;
        };
        inventory.activations.push(DeferredTaskActivation {
            scheduler, construction: construction.clone(), target: target.clone(), payload,
            origin_value, argument_position, formal_ordinal,
            alias_events: alias.map_or_else(Vec::new, |alias| alias.events.clone()),
            authority, binding,
            model_premise: DeferredTaskModelPremise::ReviewedDefaultEventLoop,
        });
    }
    if query_stopped(request) {
        inventory.activations.clear();
        inventory.open.push(DeferredTaskOpenReason::QueryStopped);
    }
    inventory
}
