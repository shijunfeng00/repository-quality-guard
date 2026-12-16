//! 同一原生闭包内的正向正常完成证书；不重新发现调用、复制控制图或推测终止性。

use std::collections::{BTreeMap, BTreeSet};

use crate::analyzer::semantic::cfg_algorithms::{
    CfgAlgorithmBudget, CfgAlgorithmError, CfgAlgorithmRequest, DenseBidirectionalGraph,
    FeasibleSuccessors, forward_reachability, loop_regions, postdominators,
};
use crate::analyzer::semantic::workspace_oracle::call_target_refinement_call;
use crate::analyzer::semantic::{
    CallBindings, CallContinuationKind, CallInvocationMode, CallSiteHandle, CallSiteId, CallTransfer,
    CandidateCoverage, ControlEdgeId, IcfgExitProfile, materialize_exit_profile_on_feasible_paths,
    ControlEdgeKind, EvidenceCompleteness, ExecutionTiming, FormalMultiplicity, IcfgEdgeKind,
    IcfgProvider, MatchedReturnProjection, ProcedureHandle, ProgramPointId, ProofStatus,
    SemanticBudget, SemanticCapability, SemanticEffect, SemanticGap, SemanticGapDischarge,
    SemanticLanguage,
    SemanticGapId, SemanticGapImpact, SemanticGapSubject, SemanticOutcome, SemanticRequest,
    SemanticValueKind, SemanticWork, ValueFlowKind, WorkspaceIcfgProvider,
};
use crate::analyzer::{Language, ProjectFile, WorkspaceAnalyzer};
use crate::cancellation::CancellationToken;
use crate::dataflow::SemanticInputStatus;
use crate::hash::{HashMap, HashSet};
use crate::value_flow::{BindingCoverage, DiscoveredClosure, DispatchStatus, ValueFlowInput};

use super::{
    BindingInitializationAnswer, FlowStateRequest, FlowSubject, StateEventClass,
    entry_control_reachability, flow_state_for_materialized_procedure_with_provider,
};

/// OPEN 的原因是原生证书的缺口，不能解释成已证明不返回。
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum NormalCompletionOpenReason {
    Cancelled,
    SoftDeadline,
    SemanticBudgetExceeded,
    ControlBudgetExceeded,
    ControlNodeUnavailable { point: ProgramPointId },
    ProviderFailed { call: CallSiteId, detail: String },
    ExitProfileFailed { detail: String },
    UnsupportedInvocation,
    DispatchOpen { call: CallSiteId },
    CallerEvaluationOpen { call: CallSiteId },
    MatchedNormalReturnOpen { call: CallSiteId },
    CalleeCompletionOpen { call: CallSiteId },
    RuntimeGap { gap: SemanticGapId },
    NonInertOperation { point: ProgramPointId },
    ControlCoverageOpen,
    NormalExitUnreachable,
    ExceptionalExitReachable,
    CyclicOrNonExitingRegion,
}

/// 证书仅覆盖给定 procedure 从入口开始的当前原生 body。
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum NormalCompletionAnswer {
    Proven { excluded: Vec<ControlEdgeId> },
    Open { reasons: Vec<NormalCompletionOpenReason> },
}

impl NormalCompletionAnswer {
    pub fn is_proven(&self) -> bool {
        matches!(self, Self::Proven { .. })
    }

    pub fn open_reasons(&self) -> &[NormalCompletionOpenReason] {
        match self {
            Self::Proven { .. } => &[],
            Self::Open { reasons } => reasons,
        }
    }

    fn open(reason: NormalCompletionOpenReason) -> Self {
        Self::Open { reasons: vec![reason] }
    }
}

/// 以精确 Artifact/ProcedureHandle 为键；不同快照不能复用本次证明。
#[derive(Debug)]
pub struct ProcedureNormalCompletionProjection {
    answers: HashMap<ProcedureHandle, NormalCompletionAnswer>,
    normal_exit_profiles: HashMap<ProcedureHandle, IcfgExitProfile>,
    query_failure: Option<NormalCompletionOpenReason>,
}

impl ProcedureNormalCompletionProjection {
    pub fn answer(&self, procedure: &ProcedureHandle) -> Option<&NormalCompletionAnswer> {
        self.answers.get(procedure)
    }

    pub fn is_proven(&self, procedure: &ProcedureHandle) -> bool {
        self.answer(procedure).is_some_and(NormalCompletionAnswer::is_proven)
    }

    pub fn normal_exit_profile(&self, procedure: &ProcedureHandle) -> Option<&IcfgExitProfile> {
        self.normal_exit_profiles.get(procedure)
    }

    /// 深层 provider 故障和执行中断独立于普通开放语义，外层不能当作正常完成的查询。
    pub fn query_failure(&self) -> Option<&NormalCompletionOpenReason> {
        self.query_failure.as_ref()
    }
}

fn cfg_reason(error: CfgAlgorithmError<ProgramPointId>) -> NormalCompletionOpenReason {
    match error {
        CfgAlgorithmError::Cancelled { .. } => NormalCompletionOpenReason::Cancelled,
        CfgAlgorithmError::ExceededBudget(_) => NormalCompletionOpenReason::ControlBudgetExceeded,
        CfgAlgorithmError::InvalidNode(point) => NormalCompletionOpenReason::ControlNodeUnavailable { point },
    }
}

fn interruption(cancellation: &CancellationToken) -> Option<NormalCompletionOpenReason> {
    if cancellation.is_cancelled() { Some(NormalCompletionOpenReason::Cancelled) }
    else if cancellation.soft_deadline_passed() { Some(NormalCompletionOpenReason::SoftDeadline) }
    else { None }
}

/// Exact caller/callee pairs with proven input bindings in this discovery.
pub type ProvenCallInputs = HashSet<(CallSiteHandle, ProcedureHandle)>;

pub fn proven_call_inputs(bindings: &[ValueFlowInput<CallBindings>]) -> ProvenCallInputs {
    bindings.iter()
        .filter(|row| matches!(row.status(), SemanticInputStatus::Complete | SemanticInputStatus::Unknown))
        .map(ValueFlowInput::value)
        .filter(|binding| binding.inputs_complete() && binding.context().calls().is_empty())
        .map(|binding| (binding.call().clone(), binding.callee().clone()))
        .collect()
}

fn complete_calls(
    provider: &WorkspaceIcfgProvider<'_>,
    procedure: &ProcedureHandle,
    discovered: &DiscoveredClosure,
    inputs: &ProvenCallInputs,
    budget: &mut SemanticBudget,
    cfg_budget: &mut CfgAlgorithmBudget,
    cancellation: &CancellationToken,
) -> Result<BTreeMap<CallSiteId, Result<Vec<CallTransfer>, NormalCompletionOpenReason>>, NormalCompletionOpenReason> {
    let semantics = procedure.semantics();
    if let Some(reason) = interruption(cancellation) { return Err(reason); }
    let (reachable, control_closed) = entry_control_reachability(
        procedure, &mut CfgAlgorithmRequest::new(cfg_budget, cancellation),
    ).map_err(cfg_reason)?;
    if !control_closed { return Err(NormalCompletionOpenReason::ControlCoverageOpen); }
    let mut calls = BTreeMap::new();
    // 原生 IR 保留死语句以定位源码。只有完整的原生入口可达性可以排除
    // 无条件 return 后的调用，不能把它作为当前 body 完成的前置条件。
    for call in semantics.call_sites().iter().filter(|call| reachable.contains(semantics, call.point)) {
        if let Some(reason) = interruption(cancellation) { return Err(reason); }
        // 逐调用保留缺口；后续已证正常完成的调用可以使异常分支不可达。
        // 不能在应用原生可行边之前，让该分支内的未知调用否定整个 body。
        let completion = (|| {
            budget.admit(SemanticWork { nested_entries: 1, ..SemanticWork::default() })
                .map_err(|_| NormalCompletionOpenReason::SemanticBudgetExceeded)?;
            let handle = procedure.call_site_handle(call.id)
                .ok_or(NormalCompletionOpenReason::DispatchOpen { call: call.id })?;
            let coverage = discovered.coverage.get(&handle.durable_key())
                .ok_or(NormalCompletionOpenReason::DispatchOpen { call: call.id })?;
            if call.invocation_mode != CallInvocationMode::Ordinary
                || call.execution_timing != ExecutionTiming::SameEvaluation
                || !semantics.evidence_row(call.evidence).is_some_and(|row| {
                    row.proof == ProofStatus::Proven && row.completeness == EvidenceCompleteness::Complete
                })
                || coverage.has_uncovered_boundary || coverage.truncated || coverage.entered.is_empty()
                || coverage.bindings.len() != coverage.entered.len()
                || !(coverage.bindings.iter().all(|binding| matches!(binding,
                    BindingCoverage::Answered { status: SemanticInputStatus::Complete }))
                    || coverage.entered.iter().all(|target| {
                        inputs.contains(&(handle.clone(), target.clone()))
                    }))
                || !matches!(coverage.dispatch, DispatchStatus::Resolved {
                    status: SemanticInputStatus::Complete, coverage: CandidateCoverage::Exhaustive,
                })
            { return Err(NormalCompletionOpenReason::DispatchOpen { call: call.id }); }
            let outcome = provider.call_transfers(
                procedure, call.id, &mut SemanticRequest::new(budget, cancellation),
            );
            let transfers = match outcome {
                Ok(SemanticOutcome::Complete { value, .. }) => value,
                Ok(SemanticOutcome::Cancelled { .. }) => return Err(NormalCompletionOpenReason::Cancelled),
                Ok(SemanticOutcome::ExceededBudget { .. }) => return Err(NormalCompletionOpenReason::SemanticBudgetExceeded),
                Err(error) => return Err(NormalCompletionOpenReason::ProviderFailed { call: call.id, detail: error.to_string() }),
                _ => return Err(NormalCompletionOpenReason::CallerEvaluationOpen { call: call.id }),
            };
            if transfers.coverage != CandidateCoverage::Exhaustive
                || !transfers.boundaries.is_empty() || transfers.caller_conversion_may_run_user_code
                || transfers.transfers.len() != coverage.entered.len()
                || !coverage.entered.iter().all(|target| {
                    discovered.procedures.contains(target)
                        && transfers.transfers.iter().filter(|transfer| &transfer.callee == target).count() == 1
                })
            { return Err(NormalCompletionOpenReason::CallerEvaluationOpen { call: call.id }); }
            for transfer in &transfers.transfers {
                if transfer.origin != handle || !coverage.entered.contains(&transfer.callee)
                    || transfer.proof != ProofStatus::Proven
                    || transfer.completeness != EvidenceCompleteness::Complete
                { return Err(NormalCompletionOpenReason::CallerEvaluationOpen { call: call.id }); }
            }
            Ok(transfers.transfers.into_vec())
        })();
        calls.insert(call.id, completion);
    }
    Ok(calls)
}

/// 保留控制拓扑不等于相关隐式执行已完成；派发证书也不能关闭转换或协议调用。
pub fn has_runtime_execution_obligation(gap: &SemanticGap) -> bool {
    gap.impacts.contains(SemanticGapImpact::CallEvaluation)
        || gap.impacts.contains(SemanticGapImpact::DispatchCoverage)
        || matches!(
            gap.capability,
            SemanticCapability::Calls
                | SemanticCapability::DynamicDispatch
                | SemanticCapability::CallableReferences
                | SemanticCapability::Captures
                | SemanticCapability::Synchronization
                | SemanticCapability::AsyncSuspendResume
                | SemanticCapability::GeneratorSuspension
                | SemanticCapability::DeferredExecution
                | SemanticCapability::ConcurrentSpawn
                | SemanticCapability::ResourceManagement
                | SemanticCapability::NonLocalControl
                | SemanticCapability::CleanupControlFlow
        )
        || matches!(
            gap.discharge,
            SemanticGapDischarge::RuntimeReadBehavior
                | SemanticGapDischarge::ResidualConversion
                | SemanticGapDischarge::NonRejoiningExceptionalExit
                | SemanticGapDischarge::NonRejoiningExceptionalExitAfterInertDrops
                | SemanticGapDischarge::ExitOnlyProcedureCompletion
                | SemanticGapDischarge::InertDropGlue
                | SemanticGapDischarge::RebindAtCallOrSuspension
        )
}

/// 生命周期、捕获、延期和资源义务不保证在标记点执行，不能按单点不可达删除。
pub fn runtime_execution_is_region_scoped(gap: &SemanticGap) -> bool {
    matches!(
        gap.subject,
        SemanticGapSubject::Procedure
            | SemanticGapSubject::MemoryLocation(_)
            | SemanticGapSubject::Capture(_)
            | SemanticGapSubject::AsyncContinuation { .. }
    ) || matches!(
        gap.capability,
        SemanticCapability::Captures
            | SemanticCapability::DeferredExecution
            | SemanticCapability::ConcurrentSpawn
            | SemanticCapability::ResourceManagement
            | SemanticCapability::Synchronization
            | SemanticCapability::CleanupControlFlow
    )
}

/// 在同一原生图上筛选完整调用证书可排除的异常边。
/// 同点混合效果及区域运行时义务会阻止排除，预算或取消不发布部分掩码。
pub fn normal_completion_exception_edges(
    procedure: &ProcedureHandle,
    completed: &BTreeSet<CallSiteId>,
    request: &mut CfgAlgorithmRequest<'_>,
) -> Result<Vec<ControlEdgeId>, NormalCompletionOpenReason> {
    let semantics = procedure.semantics();
    if let Some(reason) = interruption(request.cancellation) { return Err(reason); }
    let mut point_call_counts = BTreeMap::new();
    for call in semantics.call_sites() {
        request.visit_node().map_err(cfg_reason)?;
        *point_call_counts.entry(call.point).or_insert(0usize) += 1;
    }
    let mut excluded = Vec::new();
    for call in semantics.call_sites().iter().filter(|call| completed.contains(&call.id)) {
        if let Some(reason) = interruption(request.cancellation) { return Err(reason); }
        if point_call_counts.get(&call.point) != Some(&1) { continue; }
        let mut blocked = false;
        for gap in semantics.gaps() {
            request.visit_pair().map_err(cfg_reason)?;
            if has_runtime_execution_obligation(gap)
                && (runtime_execution_is_region_scoped(gap) || gap.point == call.point)
                && call_target_refinement_call(semantics, gap) != Some(call.id)
            {
                blocked = true;
                break;
            }
        }
        if blocked { continue; }
        let Some(point) = semantics.point(call.point) else { continue };
        // 一条调用完成证书不能屏蔽同点的转换、隐式执行或第二条调用。
        for event in &point.events {
            request.visit_node().map_err(cfg_reason)?;
            if !semantics.evidence_row(event.evidence).is_some_and(|row| {
                row.proof == ProofStatus::Proven && row.completeness == EvidenceCompleteness::Complete
            }) || !match &event.effect {
                SemanticEffect::Invoke { call_site } => *call_site == call.id,
                SemanticEffect::CallableReference { result, .. } => *result == call.callee,
                SemanticEffect::Gap { gap } => semantics.gap(*gap).is_some_and(|gap| {
                    call_target_refinement_call(semantics, gap) == Some(call.id)
                }),
                _ => false,
            } {
                blocked = true;
                break;
            }
        }
        if blocked { continue; }
        let Some(exceptional) = call.exceptional_continuation.target() else { continue };
        for (id, _) in semantics.successors(call.point) {
            request.visit_edge().map_err(cfg_reason)?;
            let Some(edge) = semantics.control_edge(id) else { continue };
            if edge.target_point == exceptional && edge.kind == ControlEdgeKind::Exceptional
                && semantics.evidence_row(edge.evidence).is_some_and(|row| {
                    row.proof == ProofStatus::Proven && row.completeness == EvidenceCompleteness::Complete
                })
            {
                excluded.push(id);
            }
        }
    }
    if let Some(reason) = interruption(request.cancellation) { Err(reason) }
    else { Ok(excluded) }
}

/// Python publishes an exceptional continuation for an unbound lexical read.
/// Retire only the direct handler edge of an exact parameter copy which the
/// existing binding-initialization solve proves initialized on all paths.
fn initialized_parameter_handler_edges(
    workspace: &WorkspaceAnalyzer,
    provider: &WorkspaceIcfgProvider<'_>,
    procedure: &ProcedureHandle,
    budget: &mut SemanticBudget,
    request: &mut FlowStateRequest<'_>,
) -> Vec<ControlEdgeId> {
    let artifact = procedure.artifact();
    if artifact.key().language() != SemanticLanguage::Standard(Language::Python) {
        return Vec::new();
    }
    let semantics = procedure.semantics();
    if interruption(request.cancellation).is_some()
        || budget.admit(SemanticWork {
            nested_entries: semantics.points().len(),
            ..SemanticWork::default()
        }).is_err()
    {
        return Vec::new();
    }
    let mut candidates = HashMap::default();
    for point in semantics.points() {
        let [event] = &point.events[..] else { continue };
        let SemanticEffect::ValueFlow { kind: ValueFlowKind::Parameter, source, target } =
            &event.effect else { continue };
        if !semantics.evidence_row(event.evidence).is_some_and(|row| {
            row.proof == ProofStatus::Proven && row.completeness == EvidenceCompleteness::Complete
        }) {
            continue;
        }
        let mut exceptional = semantics.successor_edges(point.id)
            .filter(|(_, edge)| edge.kind == ControlEdgeKind::Exceptional);
        let Some((edge_id, edge)) = exceptional.next() else { continue };
        if exceptional.next().is_some() || !semantics.evidence_row(edge.evidence).is_some_and(|row| {
            row.proof == ProofStatus::Proven && row.completeness == EvidenceCompleteness::Complete
        }) {
            continue;
        }
        candidates.insert((point.id, *source, *target), edge_id);
    }
    if candidates.is_empty() {
        return Vec::new();
    }

    let file = ProjectFile::new(
        workspace.analyzer().project().root().to_path_buf(),
        artifact.key().path().as_str(),
    );
    let Ok(outcome) = workspace.materialize_program_semantics(
        &file, &mut SemanticRequest::new(budget, request.cancellation),
    ) else { return Vec::new() };
    if !outcome.available_value().is_some_and(|value| std::sync::Arc::ptr_eq(value, artifact)) {
        return Vec::new();
    }
    let state = flow_state_for_materialized_procedure_with_provider(
        workspace, &file, outcome, procedure, request, provider,
    );
    let Some(derivation) = state.procedures.iter().find(|row| row.procedure == procedure.id())
    else { return Vec::new() };
    let mut excluded = Vec::new();
    for event in &derivation.events {
        if event.event_class != StateEventClass::Read || event.read_cause.is_some() {
            continue;
        }
        let FlowSubject::Binding { value } = event.subject else { continue };
        let Some(edge) = candidates.remove(&(event.point, value, event.value)) else { continue };
        if derivation.binding_read_failure_is_handled(procedure, event.event)
            && derivation.binding_initialization_at_read(procedure, event.event, request)
                == BindingInitializationAnswer::Proven
        {
            excluded.push(edge);
        }
    }
    excluded
}

fn inert_effect(
    procedure: &ProcedureHandle,
    effect: &SemanticEffect,
    completed: &BTreeSet<CallSiteId>,
) -> bool {
    let semantics = procedure.semantics();
    match effect {
        SemanticEffect::Entry | SemanticEffect::NormalExit | SemanticEffect::ProcedureReturn { .. }
        | SemanticEffect::ValueFlow {
            kind: ValueFlowKind::Return | ValueFlowKind::IndexedReturn { ordinal: 0 }, ..
        } => true,
        SemanticEffect::ValueFlow { kind: ValueFlowKind::Parameter, source, target } => {
            semantics.value(*source).is_some_and(|row| matches!(&row.kind,
                SemanticValueKind::Parameter { multiplicity: FormalMultiplicity::One, .. }))
                && semantics.value(*target).is_some_and(|row| row.kind == SemanticValueKind::Temporary)
        }
        SemanticEffect::Invoke { call_site }
        | SemanticEffect::CallContinuation { call_site, kind: CallContinuationKind::Normal } => {
            completed.contains(call_site)
        }
        SemanticEffect::CallableReference { result, .. } => semantics.call_sites().iter()
            .any(|call| call.callee == *result && completed.contains(&call.id)),
        SemanticEffect::Gap { gap } => semantics.gap(*gap).and_then(|gap| {
            call_target_refinement_call(semantics, gap)
        }).is_some_and(|call| completed.contains(&call)),
        _ => false,
    }
}

fn local_normal_completion(
    procedure: &ProcedureHandle,
    completed: &BTreeSet<CallSiteId>,
    pending: &BTreeMap<CallSiteId, NormalCompletionOpenReason>,
    initialized_reads: &[ControlEdgeId],
    budget: &mut CfgAlgorithmBudget,
    cancellation: &CancellationToken,
) -> NormalCompletionAnswer {
    use NormalCompletionOpenReason as Reason;
    let semantics = procedure.semantics();
    if let Some(reason) = interruption(cancellation) { return NormalCompletionAnswer::open(reason); }
    if semantics.properties().is_async || semantics.properties().is_generator {
        return NormalCompletionAnswer::open(Reason::UnsupportedInvocation);
    }
    let mut request = CfgAlgorithmRequest::new(budget, cancellation);
    let (_, control_closed) = match entry_control_reachability(procedure, &mut request) {
        Ok(value) => value,
        Err(error) => return NormalCompletionAnswer::open(cfg_reason(error)),
    };
    if !control_closed { return NormalCompletionAnswer::open(Reason::ControlCoverageOpen); }
    let mut excluded = match normal_completion_exception_edges(procedure, completed, &mut request) {
        Ok(value) => value,
        Err(reason) => return NormalCompletionAnswer::open(reason),
    };
    excluded.extend_from_slice(initialized_reads);
    let graph = FeasibleSuccessors::new(semantics, excluded.iter().copied());
    let reach = match forward_reachability(&graph, semantics.entry_point(), &mut request) {
        Ok(value) => value,
        Err(error) => return NormalCompletionAnswer::open(cfg_reason(error)),
    };
    if let Some((_, reason)) = pending.iter().find(|(call, _)| {
        semantics.call_site(**call).is_none_or(|call| reach.contains(&graph, call.point))
    }) {
        return NormalCompletionAnswer::open(reason.clone());
    }
    if let Some(gap) = semantics.gaps().iter().find(|gap| {
        (runtime_execution_is_region_scoped(gap) || reach.contains(&graph, gap.point))
            && !call_target_refinement_call(semantics, gap)
                .is_some_and(|call| completed.contains(&call))
    }) { return NormalCompletionAnswer::open(Reason::RuntimeGap { gap: gap.id }); }
    let normal = semantics.normal_exit_point();
    let exceptional = semantics.exceptional_exit_point();
    if !reach.contains(&graph, normal) {
        return NormalCompletionAnswer::open(Reason::NormalExitUnreachable);
    }
    if reach.contains(&graph, exceptional) {
        return NormalCompletionAnswer::open(Reason::ExceptionalExitReachable);
    }
    for point in semantics.points().iter().filter(|point| reach.contains(&graph, point.id)) {
        for _ in 0..=point.events.len() {
            if let Err(error) = request.visit_node() {
                return NormalCompletionAnswer::open(cfg_reason(error));
            }
        }
        if !semantics.evidence_row(point.evidence).is_some_and(|row| {
            row.proof == ProofStatus::Proven && row.completeness == EvidenceCompleteness::Complete
        }) || (point.id != normal && graph.successors(point.id).next().is_none()) {
            return NormalCompletionAnswer::open(Reason::ControlCoverageOpen);
        }
        if point.events.iter().any(|event| {
            !semantics.evidence_row(event.evidence).is_some_and(|row| {
                row.proof == ProofStatus::Proven && row.completeness == EvidenceCompleteness::Complete
            }) || !inert_effect(procedure, &event.effect, completed)
        }) { return NormalCompletionAnswer::open(Reason::NonInertOperation { point: point.id }); }
        if graph.successors(point.id).any(|(edge, _)| {
            !semantics.control_edge(edge).and_then(|edge| semantics.evidence_row(edge.evidence))
                .is_some_and(|row| row.proof == ProofStatus::Proven
                    && row.completeness == EvidenceCompleteness::Complete)
        }) { return NormalCompletionAnswer::open(Reason::ControlCoverageOpen); }
    }
    let loops = match loop_regions(&graph, &mut request) {
        Ok(value) => value,
        Err(error) => return NormalCompletionAnswer::open(cfg_reason(error)),
    };
    if loops.regions.iter().any(|region| region.members.iter().any(|point| reach.contains(&graph, *point))) {
        return NormalCompletionAnswer::open(Reason::CyclicOrNonExitingRegion);
    }
    let post = match postdominators(&graph, semantics.entry_point(), normal, exceptional, &mut request) {
        Ok(value) => value,
        Err(error) => return NormalCompletionAnswer::open(cfg_reason(error)),
    };
    if post.non_exiting_regions.iter().any(|region| region.members.iter()
        .any(|point| reach.contains(&graph, *point))) {
        return NormalCompletionAnswer::open(Reason::CyclicOrNonExitingRegion);
    }
    if let Some(reason) = interruption(cancellation) { NormalCompletionAnswer::open(reason) }
    else {
        NormalCompletionAnswer::Proven { excluded }
    }
}

/// 无可达调用 body 的统一基础证书；可达调用必须使用完整闭包组合入口。
pub fn inert_body_normal_completion(
    procedure: &ProcedureHandle,
    budget: &mut CfgAlgorithmBudget,
    cancellation: &CancellationToken,
) -> NormalCompletionAnswer {
    if let Some(reason) = interruption(cancellation) {
        return NormalCompletionAnswer::open(reason);
    }
    // 没有调用完成证书的可达 Invoke 会保持 OPEN，原生不可达语句不参与合取。
    local_normal_completion(procedure, &BTreeSet::new(), &BTreeMap::new(), &[], budget, cancellation)
}

/// 在已发现闭包内组合证书：从空正证据集开始，每个 body 最多提升一次。
///
/// 现有 non-return 固定点求的是相反性质，taint/value summary 驱动也有各自值域；
/// 本函数只组合这些不可变原生输入，不建立另一个调用图，不设置任意 hop 上限。
/// 无正向叶证书的递归环不能自举为正常完成；预算或取消必须保留为 OPEN。
pub fn procedure_normal_completion_projection(
    workspace: &WorkspaceAnalyzer,
    provider: &WorkspaceIcfgProvider<'_>,
    discovered: &DiscoveredClosure,
    inputs: &ProvenCallInputs,
    semantic_budget: &mut SemanticBudget,
    cfg_budget: &mut CfgAlgorithmBudget,
    cancellation: &CancellationToken,
) -> ProcedureNormalCompletionProjection {
    use NormalCompletionOpenReason as Reason;
    let mut answers = HashMap::default();
    let mut calls_by_procedure = HashMap::default();
    let mut initialized_reads = HashMap::default();
    let mut flow_request = FlowStateRequest::new(cancellation);
    let mut normal_exit_profiles = HashMap::<ProcedureHandle, IcfgExitProfile>::default();
    for procedure in &discovered.procedures {
        match complete_calls(provider, procedure, discovered, inputs, semantic_budget, cfg_budget, cancellation) {
            Ok(calls) => {
                let edges = initialized_parameter_handler_edges(
                    workspace, provider, procedure, semantic_budget, &mut flow_request,
                );
                if !edges.is_empty() {
                    initialized_reads.insert(procedure.clone(), edges);
                }
                calls_by_procedure.insert(procedure.clone(), calls);
            }
            Err(reason) => { answers.insert(procedure.clone(), NormalCompletionAnswer::open(reason)); }
        }
    }
    loop {
        let mut promoted = false;
        for procedure in &discovered.procedures {
            if answers.get(procedure).is_some_and(NormalCompletionAnswer::is_proven) { continue; }
            let Some(calls) = calls_by_procedure.get(procedure) else { continue };
            let semantics = procedure.semantics();
            if semantic_budget.admit(SemanticWork {
                nested_entries: 1 + calls.len() + semantics.points().len() + semantics.gaps().len(),
                ..SemanticWork::default()
            }).is_err() {
                answers.insert(procedure.clone(), NormalCompletionAnswer::open(Reason::SemanticBudgetExceeded));
                continue;
            }
            let mut completed = BTreeSet::new();
            let mut pending = BTreeMap::new();
            for (call, targets) in calls {
                match targets {
                    Ok(transfers) if transfers.iter().all(|transfer| {
                        normal_exit_profiles.get(&transfer.callee).is_some_and(|profile|
                            matches!(
                                profile.project_matched_return(transfer),
                                Ok(MatchedReturnProjection::Edge { edge, .. })
                                    if edge.kind == IcfgEdgeKind::NormalReturn
                                        && edge.origin.as_ref() == Some(&transfer.origin)
                                        && edge.source == profile.callee_exit
                                        && edge.target.procedure() == procedure
                                        && edge.proof == ProofStatus::Proven
                                        && edge.completeness == EvidenceCompleteness::Complete
                            ))
                    }) => { completed.insert(*call); }
                    Ok(_) => { pending.insert(*call, Reason::CalleeCompletionOpen { call: *call }); }
                    Err(reason) => { pending.insert(*call, reason.clone()); }
                }
            }
            // 只有 complete_calls 已核 caller 求值、绑定和 matched normal return
            // 的调用才进入 completed；原生可行 CFG 再决定哪些未闭合调用仍可达。
            let mut answer = local_normal_completion(
                procedure, &completed, &pending,
                initialized_reads.get(procedure).map(Vec::as_slice).unwrap_or_default(),
                cfg_budget, cancellation,
            );
            if let NormalCompletionAnswer::Proven { excluded } = &answer {
                let entry = procedure.point_handle(semantics.entry_point()).expect("validated entry");
                let exit = procedure.point_handle(semantics.normal_exit_point()).expect("validated normal exit");
                let profile = materialize_exit_profile_on_feasible_paths(
                    &entry, &exit, &[], &[], excluded,
                    &mut SemanticRequest::new(semantic_budget, cancellation),
                );
                match profile {
                    Ok(SemanticOutcome::Complete { value, .. }) => {
                        normal_exit_profiles.insert(procedure.clone(), value);
                    }
                    result => {
                        answer = NormalCompletionAnswer::open(match result {
                            Ok(SemanticOutcome::Cancelled { .. }) => Reason::Cancelled,
                            Ok(SemanticOutcome::ExceededBudget { .. }) => Reason::SemanticBudgetExceeded,
                            Err(error) => Reason::ExitProfileFailed { detail: error.to_string() },
                            _ => Reason::ControlCoverageOpen,
                        });
                    }
                }
            }
            promoted |= answer.is_proven();
            answers.insert(procedure.clone(), answer);
        }
        if interruption(cancellation).is_some() || semantic_budget.first_refusal().is_some() || !promoted { break; }
    }
    let input_failure = discovered.procedures.iter().flat_map(|procedure| {
        calls_by_procedure.get(procedure).into_iter().flat_map(|calls| calls.values())
            .filter_map(|answer| answer.as_ref().err())
            .chain(answers.get(procedure).into_iter().flat_map(NormalCompletionAnswer::open_reasons))
    }).find(|reason| matches!(reason, Reason::ProviderFailed { .. } | Reason::ExitProfileFailed { .. } | Reason::Cancelled
        | Reason::SoftDeadline | Reason::SemanticBudgetExceeded | Reason::ControlBudgetExceeded
        | Reason::ControlNodeUnavailable { .. })).cloned();
    let interrupted = if let Some(reason) = interruption(cancellation) { Some(reason) }
        else if semantic_budget.first_refusal().is_some() { Some(Reason::SemanticBudgetExceeded) }
        else if cfg_budget.refusal_count() > 0 || flow_request.refusal_count() > 0 { Some(Reason::ControlBudgetExceeded) }
        else { input_failure };
    if let Some(reason) = &interrupted {
        // 请求中断后的部分台账不能被调用方当成已穷尽的正常完成投影。
        for procedure in &discovered.procedures {
            answers.insert(procedure.clone(), NormalCompletionAnswer::open(reason.clone()));
        }
    }
    if interrupted.is_some() { normal_exit_profiles.clear(); }
    ProcedureNormalCompletionProjection { answers, normal_exit_profiles, query_failure: interrupted }
}
