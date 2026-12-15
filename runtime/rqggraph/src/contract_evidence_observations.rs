//! 将原生读取、运算与交付事实投影为查询终点；值身份和可达性仍由 Bifrost 求解。

use std::collections::{BTreeMap, BTreeSet};
use std::error::Error;

use brokk_bifrost_analysis::analyzer::Language;
use brokk_bifrost_analysis::analyzer::semantic::{
    CallBinding, CallInvocationMode, CallSiteId, CandidateCoverage, EvidenceCompleteness,
    EvidenceId, ExecutionTiming, GuardPredicate, IcfgProvider, MemoryLocationKind, ProcedureHandle,
    ProgramPointHandle, ProofStatus, SemanticEffect, SemanticEvent, SourceMapping, SourceMappingId,
    SourceMappingKind, StableDigest, ValueFlowKind, ValueId, ValueUseKind, SemanticBudget,
    SemanticOutcome, SemanticRequest, SemanticWork,
};
use brokk_bifrost_core::analyzer::prepared_syntax::PreparedSyntaxTree;
use brokk_bifrost_core::cancellation::CancellationToken;
use brokk_bifrost_flow::dataflow::SemanticInputStatus;
use brokk_bifrost_flow::flow_state::{FlowStateDerivation, FlowSubject, StateEventClass};
use brokk_bifrost_flow::value_flow::{
    DiscoveredClosure, ValueFlowCarrier, ValueFlowEventKey, ValueFlowEventKind, ValueFlowObservationPhase,
    ValueFlowSinkSpec,
};
use serde_json::{Value, json};

use crate::contract_evidence_flow::{artifact_matches_snapshot, returns::dispatch_is_closed};

/// 与 ValueFlowPlan 同源的原生调用账目；本层只投影已有 actual/formal 事实。
pub(crate) struct CallObservationContext<'a> {
    pub workspace: &'a brokk_bifrost_analysis::analyzer::WorkspaceAnalyzer,
    pub discovered: &'a DiscoveredClosure,
    pub budget: &'a mut SemanticBudget,
    pub cancellation: &'a CancellationToken,
}

/// 一个查询终点保留原生 carrier/point/proof；本结构本身不证明 Producer 已到达。
pub(crate) struct NativeObservation {
    pub(crate) sink: ValueFlowSinkSpec,
    pub(crate) kind: &'static str,
    pub(crate) source: Value,
}

/// `complete` 只证明当前原生账目的投影没有遗漏，不能代替查询级闭合证书。
///
/// 调用方还必须使用同一原生 FlowState 的 result-observation/identity API、
/// ValueFlow 结果及调用候选覆盖证明相关值域完整；空 observations 不等于 UNUSED。
pub(crate) struct ProcedureObservationInventory {
    pub(crate) procedure: ProcedureHandle,
    pub(crate) observations: Vec<NativeObservation>,
    pub(crate) open_reasons: BTreeSet<String>,
    pub(crate) complete: bool,
}

struct ObservationOperand {
    value: ValueId,
    phase: ValueFlowObservationPhase,
    kind: &'static str,
    role: &'static str,
}

struct ObservationFact<'a> {
    source: SourceMappingId,
    evidence: EvidenceId,
    label: &'static str,
    event: Option<&'a SemanticEvent>,
}

impl<'a> From<&'a SemanticEvent> for ObservationFact<'a> {
    fn from(event: &'a SemanticEvent) -> Self {
        Self {
            source: event.source,
            evidence: event.evidence,
            label: event.effect.label(),
            event: Some(event),
        }
    }
}

/// 直接枚举一个已材料化 procedure 的观察事件，不建立传播边或遍历调用路径。
///
/// `derivation` 必须属于同一 Arc；PreparedSyntax 只区分已证明读取的语法角色。
/// `first_sink_ordinal` 由唯一 ValueFlowPlan 分配，避免与形参/调用边界端点冲突。
pub(crate) fn collect_procedure_observations(
    procedure: &ProcedureHandle,
    derivation: Option<&FlowStateDerivation>,
    prepared: Option<&PreparedSyntaxTree>,
    source_hashes: &BTreeMap<&str, &str>,
    first_sink_ordinal: usize,
    calls: &mut CallObservationContext<'_>,
) -> Result<ProcedureObservationInventory, Box<dyn Error>> {
    let mut inventory = ProcedureObservationInventory {
        procedure: procedure.clone(),
        observations: Vec::new(),
        open_reasons: BTreeSet::new(),
        complete: false,
    };
    let artifact = procedure.artifact();
    let path = artifact.key().path().as_str();
    if !source_hashes
        .get(path)
        .is_some_and(|hash| artifact.key().revision().content().to_string() == *hash)
    {
        inventory
            .open_reasons
            .insert("observation artifact does not match the source snapshot".to_owned());
        return Ok(inventory);
    }
    let prepared = prepared.filter(|syntax| {
        syntax.dialect() == artifact.key().language()
            && StableDigest::sha256(syntax.source()).to_string()
                == artifact.key().revision().content().to_string()
    });
    let semantics = procedure.semantics();

    for call in semantics.call_sites() {
        if !semantics.point(call.point).is_some_and(|point| point.events.iter().any(|event| {
            matches!(event.effect, SemanticEffect::Invoke { call_site } if call_site == call.id)
        })) {
            inventory.open_reasons.insert(format!(
                "call {} has no native invocation observation point", call.id.get(),
            ));
        }
    }

    for point in semantics.points() {
        let Some(handle) = procedure.point_handle(point.id) else {
            inventory
                .open_reasons
                .insert("native observation point is unavailable".to_owned());
            continue;
        };
        for event in &point.events {
            let mut operands = Vec::new();
            match &event.effect {
                SemanticEffect::ValueFlow {
                    kind: ValueFlowKind::Return | ValueFlowKind::IndexedReturn { .. },
                    source,
                    ..
                } => operands.push(ObservationOperand {
                    value: *source,
                    phase: ValueFlowObservationPhase::BeforeEffects,
                    kind: "RETURN_DELIVERY",
                    role: "returned_value",
                }),
                SemanticEffect::ProcedureReturn { value: Some(value) } => {
                    // Python 等 Provider 同时给出 Return 边和 ProcedureReturn。
                    // 优先保留 Return 边交付前的值，避免把一次交付投影两次。
                    let has_return_flow = point.events.iter().any(|candidate| {
                        matches!(
                            candidate.effect,
                            SemanticEffect::ValueFlow {
                                kind: ValueFlowKind::Return | ValueFlowKind::IndexedReturn { .. },
                                target,
                                ..
                            } if target == *value
                        )
                    });
                    if !has_return_flow {
                        operands.push(ObservationOperand {
                            value: *value,
                            phase: ValueFlowObservationPhase::AfterEffects,
                            kind: "RETURN_DELIVERY",
                            role: "returned_value",
                        });
                    }
                }
                SemanticEffect::MemoryLoad { location, .. }
                | SemanticEffect::MemoryStore { location, .. } => {
                    let Some(memory) = semantics.memory_location(*location) else {
                        inventory
                            .open_reasons
                            .insert("native observation memory location is unavailable".to_owned());
                        continue;
                    };
                    let write = matches!(event.effect, SemanticEffect::MemoryStore { .. });
                    let (base, index, kind) = match &memory.kind {
                        MemoryLocationKind::Field { base, .. }
                        | MemoryLocationKind::Property { base, .. } => (
                            Some(*base),
                            None,
                            if write { "FIELD_WRITE" } else { "FIELD_READ" },
                        ),
                        MemoryLocationKind::Index { base, index, .. } => (
                            Some(*base),
                            *index,
                            if write { "INDEX_WRITE" } else { "INDEX_READ" },
                        ),
                        MemoryLocationKind::Static { .. } if write => (None, None, "FIELD_WRITE"),
                        MemoryLocationKind::LexicalCell { .. } => continue,
                        MemoryLocationKind::Capture { .. }
                        | MemoryLocationKind::Dereference { .. }
                        | MemoryLocationKind::Static { .. } => {
                            inventory.open_reasons.insert(format!(
                                "{} observation requires a separate native carrier account",
                                memory.kind.label()
                            ));
                            continue;
                        }
                    };
                    for (value, role) in base
                        .map(|value| (value, "receiver"))
                        .into_iter()
                        .chain(index.map(|value| (value, "index")))
                    {
                        operands.push(ObservationOperand {
                            value,
                            phase: ValueFlowObservationPhase::BeforeEffects,
                            kind,
                            role,
                        });
                    }
                    if let SemanticEffect::MemoryStore { value, .. } = event.effect {
                        operands.push(ObservationOperand {
                            value,
                            phase: ValueFlowObservationPhase::BeforeEffects,
                            kind,
                            role: "stored_value",
                        });
                    }
                }
                SemanticEffect::ValueFlow {
                    kind: ValueFlowKind::IntegerOffset { .. },
                    source,
                    ..
                } => operands.push(ObservationOperand {
                    value: *source,
                    phase: ValueFlowObservationPhase::BeforeEffects,
                    kind: "OPERATION_READ",
                    role: "operand",
                }),
                SemanticEffect::ValueFlow {
                    kind: ValueFlowKind::LanguageDefined,
                    source,
                    ..
                } => {
                    let role = prepared
                        .zip(semantics.source_mapping(event.source))
                        .map(|(syntax, mapping)| python_read_role(syntax, mapping));
                    match role {
                        Some(Ok(Some(kind))) => operands.push(ObservationOperand {
                            value: *source,
                            phase: ValueFlowObservationPhase::BeforeEffects,
                            kind,
                            role: "operand",
                        }),
                        _ => {
                            inventory.open_reasons.insert(
                                "language-defined value flow has no classified observation role"
                                    .to_owned(),
                            );
                        }
                    }
                }
                SemanticEffect::Invoke { call_site } => {
                    match bound_call_actuals(procedure, *call_site, source_hashes, calls) {
                        Ok(actuals) => {
                            operands.extend(actuals.into_iter().map(|value| ObservationOperand {
                                value, phase: ValueFlowObservationPhase::BeforeEffects,
                                kind: "CALL_ARGUMENT_BINDING", role: "bound_actual_argument",
                            }));
                        }
                        Err(reason) => { inventory.open_reasons.insert(reason); }
                    }
                }
                SemanticEffect::CaptureBind { .. }
                | SemanticEffect::AggregateInitializer { .. }
                | SemanticEffect::Synchronization { .. }
                | SemanticEffect::ValueUse {
                    kind: ValueUseKind::Dereference,
                    ..
                }
                | SemanticEffect::Throw { value: Some(_) }
                | SemanticEffect::AsyncSuspend {
                    awaited: Some(_), ..
                } => {
                    inventory.open_reasons.insert(format!(
                        "{} observation is outside the current endpoint projection",
                        event.effect.label()
                    ));
                }
                _ => {}
            }
            for operand in operands {
                add_observation(
                    &mut inventory,
                    event.into(),
                    &handle,
                    operand,
                    source_hashes,
                    first_sink_ordinal,
                )?;
            }
        }
    }

    // A truth-test has a native decision point and operand even when
    // FlowState does not report a separately classifiable binding read.
    for guard in semantics.guard_facts() {
        let GuardPredicate::Truthy { value } = guard.predicate else {
            continue;
        };
        let Some(point) = procedure.point_handle(guard.point) else {
            inventory
                .open_reasons
                .insert("native guard point unavailable".to_owned());
            continue;
        };
        add_observation(
            &mut inventory,
            ObservationFact {
                source: guard.source,
                evidence: guard.evidence,
                label: guard.predicate.label(),
                event: None,
            },
            &point,
            ObservationOperand {
                value,
                phase: ValueFlowObservationPhase::BeforeEffects,
                kind: "CONDITION_READ",
                role: "condition_operand",
            },
            source_hashes,
            first_sink_ordinal,
        )?;
    }

    if let Some(derivation) =
        derivation.filter(|state| state.result_observation_account_is_available(procedure))
    {
        for read in derivation
            .events
            .iter()
            .filter(|row| row.event_class == StateEventClass::Read)
        {
            let FlowSubject::Binding { value: binding } = &read.subject else {
                // 字段的 receiver/value 终点已经从 MemoryLoad/Store 精确投影。
                continue;
            };
            let Some(point) = procedure.point_handle(read.point) else {
                inventory
                    .open_reasons
                    .insert("flow-state read point is unavailable".to_owned());
                continue;
            };
            let mut native_events = semantics
                .point(read.point)
                .into_iter()
                .flat_map(|point| &point.events)
                .filter(|event| {
                    matches!(
                        event.effect,
                        SemanticEffect::ValueFlow { source, target, .. }
                            if source == *binding && target == read.value
                    )
                });
            let (Some(event), None) = (native_events.next(), native_events.next()) else {
                inventory
                    .open_reasons
                    .insert("flow-state read has no unique native value-flow event".to_owned());
                continue;
            };
            let Some((syntax, mapping)) = prepared.zip(semantics.source_mapping(event.source))
            else {
                inventory
                    .open_reasons
                    .insert("same-source syntax for a native read is unavailable".to_owned());
                continue;
            };
            match python_read_role(syntax, mapping) {
                Ok(Some(kind)) => add_observation(
                    &mut inventory,
                    event.into(),
                    &point,
                    ObservationOperand {
                        value: read.value,
                        phase: ValueFlowObservationPhase::AfterEffects,
                        kind,
                        role: "operand_evaluation",
                    },
                    source_hashes,
                    first_sink_ordinal,
                )?,
                Ok(None) => {}
                Err(reason) => {
                    inventory.open_reasons.insert(reason);
                }
            }
        }
    } else {
        inventory
            .open_reasons
            .insert("same-artifact native flow-state read account is unavailable".to_owned());
    }
    inventory.complete = inventory.open_reasons.is_empty();
    Ok(inventory)
}

/// 使用同一 closure 的完整绑定和 native caller-evaluation 证书枚举真正交付的 actual。
/// 多候选必须对所有进入目标保留相同的 actual 集，不能以一条 MAY 绑定关闭观察账目。
pub(crate) fn bound_call_actuals(
    procedure: &ProcedureHandle,
    call_id: CallSiteId,
    source_hashes: &BTreeMap<&str, &str>,
    context: &mut CallObservationContext<'_>,
) -> Result<BTreeSet<ValueId>, String> {
    let open = |reason: &str| format!("call {} observation is open: {reason}", call_id.get());
    if context.cancellation.is_cancelled() || context.cancellation.soft_deadline_passed() { return Err(open("cancelled or soft deadline reached")); }
    context.budget.admit(SemanticWork { nested_entries: 1, ..SemanticWork::default() })
        .map_err(|_| open("native semantic budget exceeded"))?;
    let semantics = procedure.semantics();
    let call = semantics.call_site(call_id).ok_or_else(|| open("native call site unavailable"))?;
    let handle = procedure.call_site_handle(call_id).ok_or_else(|| open("native call identity unavailable"))?;
    let coverage = context.discovered.coverage.get(&handle.durable_key())
        .filter(|coverage| dispatch_is_closed(coverage))
        .ok_or_else(|| open("dispatch or candidate bindings are incomplete"))?;
    if call.invocation_mode != CallInvocationMode::Ordinary
        || call.execution_timing != ExecutionTiming::SameEvaluation
        || !artifact_matches_snapshot(procedure.artifact(), source_hashes)
        || !semantics.source_mapping(call.source).is_some_and(|mapping| mapping.kind == SourceMappingKind::Exact)
    { return Err(open("call timing or exact source identity is unavailable")); }
    let transfers = context.workspace.icfg_provider().call_transfers(
        procedure, call_id, &mut SemanticRequest::new(context.budget, context.cancellation),
    ).map_err(|_| open("native call transfers failed"))?;
    let SemanticOutcome::Complete { value: transfers, .. } = transfers else {
        return Err(open("caller argument evaluation or conversion is incomplete"));
    };
    if transfers.coverage != CandidateCoverage::Exhaustive || !transfers.boundaries.is_empty()
        || transfers.caller_conversion_may_run_user_code
        || transfers.transfers.len() != coverage.entered.len()
        || !coverage.entered.iter().all(|target| transfers.transfers.iter()
            .filter(|transfer| &transfer.callee == target).count() == 1)
        || transfers.transfers.iter().any(|transfer| transfer.origin != handle
            || transfer.proof != ProofStatus::Proven
            || transfer.completeness != EvidenceCompleteness::Complete
            || !artifact_matches_snapshot(transfer.callee.artifact(), source_hashes))
    { return Err(open("caller evaluation or exact exhaustive transfer identity is open")); }
    let inputs = context.discovered.bindings.iter()
        .filter(|input| input.value().call() == &handle).collect::<Vec<_>>();
    if inputs.len() != coverage.entered.len() || !coverage.entered.iter().all(|target| {
        inputs.iter().filter(|input| input.value().callee() == target).count() == 1
    }) { return Err(open("same-closure CallBindings do not cover every target exactly once")); }
    let mut shared_actuals = None;
    for input in inputs {
        let bindings = input.value();
        if input.status() != SemanticInputStatus::Complete || !bindings.coverage().is_exhaustive()
            || bindings.candidate().proof() != &ProofStatus::Proven
            || bindings.candidate().completeness() != &EvidenceCompleteness::Complete
        { return Err(open("CallBindings proof or coverage is incomplete")); }
        let mut actuals = BTreeSet::new();
        for binding in bindings.bindings() {
            match binding {
                CallBinding::ArgumentGroup(group) => {
                    if !group.coverage().is_exhaustive() || !group.closure_relation().record().is_proven_complete() {
                        return Err(open("argument-group coverage is incomplete"));
                    }
                    if group.sources().iter().any(|source| !group.mappings().iter()
                        .any(|mapping| mapping.value().source_index() == *source)) {
                        return Err(open("an empty spread still needs its native evaluation observation"));
                    }
                    for candidate in group.mappings() {
                        let mapping = candidate.value();
                        let actual = mapping.actual().value();
                        if !candidate.is_proven_complete() || actual.procedure() != procedure
                            || mapping.formal().procedure() != bindings.callee()
                        { return Err(open("actual/formal mapping is not exact and complete")); }
                        actuals.insert(actual.id());
                    }
                }
                CallBinding::Receiver { relation, actual, formal } => {
                    if !relation.record().is_proven_complete() || actual.procedure() != procedure
                        || formal.procedure() != bindings.callee()
                    { return Err(open("receiver binding is not exact and complete")); }
                    actuals.insert(actual.id());
                }
                CallBinding::ImplicitArgument { .. } => return Err(open("implicit argument observation needs its native evaluation account")),
                CallBinding::NormalReturn { .. } | CallBinding::ExceptionalReturn { .. } => {}
            }
        }
        if shared_actuals.as_ref().is_some_and(|shared| shared != &actuals) {
            return Err(open("exhaustive candidates disagree on the observed actual set"));
        }
        shared_actuals = Some(actuals);
    }
    if context.cancellation.is_cancelled() || context.cancellation.soft_deadline_passed() { return Err(open("cancelled or soft deadline reached")); }
    shared_actuals.ok_or_else(|| open("no complete native target bindings"))
}

fn add_observation(
    inventory: &mut ProcedureObservationInventory,
    fact: ObservationFact<'_>,
    point: &ProgramPointHandle,
    operand: ObservationOperand,
    source_hashes: &BTreeMap<&str, &str>,
    first_sink_ordinal: usize,
) -> Result<(), Box<dyn Error>> {
    let semantics = point.procedure().semantics();
    // 原生端点只有 point 的 Before/After 两个阶段。若同一点另一个事件
    // 改写该 carrier，就不能把中间状态投影为任一端点，也不能据此判负。
    let competing_value_write = semantics
        .point(point.id())
        .into_iter()
        .flat_map(|point| &point.events)
        .filter(|candidate| {
            !fact
                .event
                .is_some_and(|event| std::ptr::eq(*candidate, event))
        })
        .any(|candidate| {
            matches!(
                candidate.effect,
                SemanticEffect::Assignment { target, .. }
                    | SemanticEffect::ValueFlow { target, .. }
                    | SemanticEffect::MemoryLoad { result: target, .. }
                    | SemanticEffect::CallableCreation { result: target, .. }
                    | SemanticEffect::CallableReference { result: target, .. }
                    | SemanticEffect::AsyncResume { result: Some(target), .. }
                    if target == operand.value
            )
        });
    if competing_value_write {
        inventory.open_reasons.insert(
            "observation shares its program point with another write to the carrier".to_owned(),
        );
        return Ok(());
    }
    let mapping = semantics
        .source_mapping(fact.source)
        .filter(|mapping| mapping.kind == SourceMappingKind::Exact);
    let evidence = semantics.evidence_row(fact.evidence);
    let value = point.procedure().value_handle(operand.value);
    let (Some(mapping), Some(evidence), Some(value)) = (mapping, evidence, value) else {
        inventory
            .open_reasons
            .insert("exact observation source, value or native evidence is unavailable".to_owned());
        return Ok(());
    };
    let path = mapping.locator.path().as_str();
    let Some(sha256) = source_hashes.get(path) else {
        inventory
            .open_reasons
            .insert("observation source is outside the source snapshot".to_owned());
        return Ok(());
    };
    if evidence.proof != ProofStatus::Proven
        || evidence.completeness != EvidenceCompleteness::Complete
    {
        inventory
            .open_reasons
            .insert("native observation evidence is unproven or partial".to_owned());
    }
    let ordinal = first_sink_ordinal
        .checked_add(inventory.observations.len())
        .ok_or("observation endpoint ordinal overflow")?;
    let span = mapping.locator.anchor().span();
    inventory.observations.push(NativeObservation {
        sink: ValueFlowSinkSpec::new(
            ValueFlowEventKey::at_point(point, u32::try_from(ordinal)?, ValueFlowEventKind::Sink)?,
            point.clone(),
            operand.phase,
            ValueFlowCarrier::for_value(value),
            evidence.proof.clone(),
            evidence.completeness.clone(),
        ),
        kind: operand.kind,
        source: json!({
            "path": path,
            "source_sha256": sha256,
            "line": span.start().line() + 1,
            "column": span.start().byte_column(),
            "range": {
                "start_byte": span.start_byte(), "end_byte": span.end_byte(),
                "start_line": span.start().line() + 1, "end_line": span.end().line() + 1,
                "start_column": span.start().byte_column(),
                "end_column": span.end().byte_column(),
            },
            "role": operand.role,
            "value_id": operand.value.get(),
            "semantic_event": fact.label,
            "caller_procedure_id": if operand.kind == "CALL_ARGUMENT_BINDING" {
                Some(brokk_bifrost_flow::flow_state::procedure_wire_id(point.procedure()))
            } else { None },
            "call_site_id": fact.event.and_then(|event| match event.effect {
                SemanticEffect::Invoke { call_site } => Some(call_site.get()),
                _ => None,
            }),
            "actual_value_id": if operand.kind == "CALL_ARGUMENT_BINDING" {
                Some(operand.value.get())
            } else { None },
            "native_proof": evidence.proof.label(),
            "native_completeness": evidence.completeness.label(),
            "native_basis": if operand.kind == "CALL_ARGUMENT_BINDING" {
                vec!["CallBindings", "IcfgProvider.call_transfers"]
            } else { vec![fact.label] },
        }),
    });
    Ok(())
}

/// 同源语法只分类已存在的原生读取；不从 AST 造读取、别名或调用绑定。
fn python_read_role(
    prepared: &PreparedSyntaxTree,
    mapping: &SourceMapping,
) -> Result<Option<&'static str>, String> {
    if prepared.dialect().language() != Language::Python || mapping.kind != SourceMappingKind::Exact
    {
        return Err("native read has no supported exact syntax-role projection".to_owned());
    }
    let span = mapping.locator.anchor().span();
    let start = span.start_byte() as usize;
    let end = span.end_byte() as usize;
    let Some(mut node) = prepared
        .tree()
        .root_node()
        .named_descendant_for_byte_range(start, end)
        .filter(|node| node.start_byte() == start && node.end_byte() == end && !node.has_error())
    else {
        return Err("native read source does not select one exact syntax node".to_owned());
    };
    loop {
        match node.kind() {
            "binary_operator" | "unary_operator" | "not_operator" | "augmented_assignment" => {
                return Ok(Some("OPERATION_READ"));
            }
            "comparison_operator" => return Ok(Some("COMPARISON_READ")),
            "boolean_operator" => return Ok(Some("CONDITION_READ")),
            _ => {}
        }
        let Some(parent) = node.parent() else {
            return Err("native read syntax has no observable role".to_owned());
        };
        match parent.kind() {
            "parenthesized_expression" => node = parent,
            "binary_operator" | "unary_operator" | "not_operator" | "augmented_assignment" => {
                return Ok(Some("OPERATION_READ"));
            }
            "comparison_operator" => return Ok(Some("COMPARISON_READ")),
            "boolean_operator" => return Ok(Some("CONDITION_READ")),
            "if_statement" | "elif_clause" | "while_statement" | "conditional_expression"
                if parent
                    .child_by_field_name("condition")
                    .is_some_and(|condition| condition.id() == node.id()) =>
            {
                return Ok(Some("CONDITION_READ"));
            }
            "assignment" | "named_expression" => {
                // 普通 RHS 复制仍是传播；target/动态拆包不得默认为同一情形。
                return if parent
                    .child_by_field_name("right")
                    .or_else(|| parent.child_by_field_name("value"))
                    .is_some_and(|value| value.id() == node.id())
                {
                    Ok(None)
                } else {
                    Err("binding read in an assignment has an unclassified role".to_owned())
                };
            }
            "return_statement" | "subscript" | "attribute" => return Ok(None),
            "argument_list" | "keyword_argument" | "call" => return Ok(None),
            "expression_statement" => return Ok(Some("VALUE_READ")),
            kind => return Err(format!("native read syntax role remains open: {kind}")),
        }
    }
}
