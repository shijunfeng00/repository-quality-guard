//! Wire projection of existing Bifrost semantic handles. No language lowering,
//! call binding, reachability or execution proof is implemented here.
use std::collections::BTreeMap;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::Arc;

use brokk_bifrost_analysis::analyzer::{AnalyzerQueryScope, CodeUnit, ProjectFile, WorkspaceAnalyzer};
use brokk_bifrost_analysis::analyzer::semantic::{
    CallSiteId, CandidateCoverage, CapabilitySupport, DispatchResult, EvidenceCompleteness,
    PreparedWorkspaceDispatchPool,
    ProcedureHandle, ProcedureId, ProofStatus, SemanticArtifact,
    SemanticBudget, SemanticCallSite, SemanticIrLimits, SemanticIrSelection, SemanticLocator, SemanticOutcome, SemanticRequest,
    SemanticWork, ValueId,
    render_semantic_ir,
};
use brokk_bifrost_analysis::analyzer::semantic::icfg::{
    IcfgProvider, IcfgProviderBehaviorIdentity, QueryLocalIcfgOutcomeCache, WorkspaceIcfgProvider,
    record_dispatch_read,
};
use brokk_bifrost_analysis::analyzer::semantic::ir::{
    CaptureSource, ControlContinuation,
    SemanticEffect, SemanticGapSubject, ValueFlowKind, ValueHandle,
};
use brokk_bifrost_analysis::analyzer::semantic::oracle::call::{CallBinding, CallArgumentMember};
use brokk_bifrost_analysis::analyzer::semantic::oracle::model::{
    DispatchBoundaryKind, OracleCallContext, ProcedurePortHandle, ProcedurePortKind,
};
use brokk_bifrost_analysis::analyzer::semantic::oracle::relation::OracleRelationHandle;
use brokk_bifrost_core::analyzer::model::Language;
use brokk_bifrost_core::cancellation::CancellationToken;
use brokk_bifrost_flow::flow_state::{
    DeferredTaskActivation, DeferredTaskOpenReason, FileFlowState, FlowStateDerivation,
    FlowStateIncompleteReason, FlowStateRequest, deferred_result_aliases,
    deferred_task_activations_with_provider, exact_deferred_async_target,
    flow_state_for_materialized_artifact, flow_state_for_materialized_artifact_with_provider,
    procedure_wire_id,
};
use brokk_bifrost_flow::value_flow::{ValueFlowCache, ValueFlowProvider, WorkspaceValueFlowProvider};
use serde_json::{Value, json};

use rqg_graph::{QueryTermination, SourceSnapshot};
use rqg_graph::semantic_source::SemanticSourceEvidence;
use crate::source_span_record;

type SourceHashes<'a> = BTreeMap<&'a str, &'a str>;

struct SnapshotEvidence<'a> {
    sources: SemanticSourceEvidence<'a>,
    hashes: SourceHashes<'a>,
}

impl<'a> SnapshotEvidence<'a> {
    fn matching_sha256(&self, artifact: &SemanticArtifact) -> Option<&'a str> {
        let expected = *self.hashes.get(artifact.key().path().as_str())?;
        let raw = self.sources.sha256(artifact)?;
        (raw == expected).then_some(expected)
    }
}

fn locator_record(locator: &SemanticLocator) -> Value {
    json!({
        "source_path": locator.path().as_str(),
        "source_range": source_span_record(locator.anchor().span()),
        "declaration_segments": locator.declaration().segments().iter()
            .filter_map(|segment| segment.name()).collect::<Vec<_>>(),
    })
}

fn procedure_identity(procedure: &ProcedureHandle, snapshots: &SnapshotEvidence<'_>) -> Value {
    let key = procedure.artifact().key();
    let content_identity = key.revision().content().to_string();
    let matched_sha256 = snapshots.matching_sha256(procedure.artifact());
    let source_sha256 = if key.language().language() == Language::CSharp {
        matched_sha256
    } else {
        Some(content_identity.as_str())
    };
    json!({
        "procedure_wire_id": procedure_wire_id(procedure),
        "procedure_id": procedure.id().get(),
        "source": locator_record(procedure.semantics().locator()),
        "source_sha256": source_sha256,
        "semantic_content_identity": content_identity,
        "snapshot_match": matched_sha256.is_some(),
    })
}

/// 声明与语义查询共用原生身份、词法关系和捕获，不额外派生调用或控制流。
fn procedure_declaration_record(
    procedure: &ProcedureHandle,
    snapshots: &SnapshotEvidence<'_>,
) -> serde_json::Map<String, Value> {
    let semantics = procedure.semantics();
    [
        ("identity".to_owned(), procedure_identity(procedure, snapshots)),
        ("kind".to_owned(), json!(semantics.kind().label())),
        ("lexical_parent_id".to_owned(), json!(semantics.lexical_parent().map(|id| id.get()))),
        ("properties".to_owned(), json!({
            "is_async": semantics.properties().is_async,
            "is_generator": semantics.properties().is_generator,
            "invocation": semantics.properties().invocation.label(),
        })),
        ("source_range_holes".to_owned(), json!(semantics.source_range_holes().iter()
            .map(|span| source_span_record(*span)).collect::<Vec<_>>())),
        ("captures".to_owned(), json!(semantics.captures().iter().map(|row| json!({
            "capture_id": row.id.get(), "point_id": row.point.get(), "callable_value_id": row.callable.get(),
            "target_procedure_id": row.target.get(), "environment_id": row.environment.get(),
            "captured": match row.captured { CaptureSource::Value(id) => json!({"kind":"value","id":id.get()}), CaptureSource::Location(id) => json!({"kind":"location","id":id.get()}) },
            "destination": row.destination.get(), "mode": row.mode.label(),
            "source_mapping_id": row.source.get(), "evidence_id": row.evidence.get(),
        })).collect::<Vec<_>>())),
    ].into_iter().collect()
}

/// 复用同一个 dispatch 结果投影目标及边界；绑定由需要该证据的原生 owner 补充。
fn dispatch_record(
    outcome: &SemanticOutcome<DispatchResult>,
    snapshots: &SnapshotEvidence<'_>,
) -> Value {
    let answer = outcome.available_value();
    let candidates = answer.into_iter().flat_map(|answer| answer.candidates()).map(|candidate| {
        json!({"target": procedure_identity(candidate.target(), snapshots),
            "proof": candidate.proof().label(), "completeness": candidate.completeness().label(),
            "provenance": candidate.provenance().iter().map(|row| relation_record(row, snapshots)).collect::<Vec<_>>(),
        })
    }).collect::<Vec<_>>();
    let boundaries = answer.into_iter().flat_map(|answer| answer.boundaries()).map(|boundary| json!({
        "kind": boundary.kind.label(), "target": boundary.target_locator().map(locator_record),
        "deferred_kind": match &boundary.kind { DispatchBoundaryKind::Deferred {kind, ..} => Some(kind.label()), _ => None },
        "external_identity": boundary.external_callee_identity().map(|id| json!({"owner_fqn": id.owner_fqn(), "member": id.member()})),
        "proof": boundary.proof.label(), "completeness": boundary.completeness.label(),
        "partial_cause": boundary.partial_cause.as_ref().map(|cause| format!("{cause:?}")),
        "provenance": boundary.provenance.iter().map(|row| relation_record(row, snapshots)).collect::<Vec<_>>(),
    })).collect::<Vec<_>>();
    json!({"outcome": outcome.label(), "coverage": answer.map(|answer| answer.coverage().label()),
        "candidates": candidates, "boundaries": boundaries})
}

/// 所有调用查询共用实际端口与来源行，不在投影层重算绑定。
fn call_record(procedure: &ProcedureHandle, call: &SemanticCallSite, dispatch: Value) -> Value {
    let semantics = procedure.semantics();
    json!({"call_site_id": call.id.get(), "point_id": call.point.get(),
        "source": semantics.source_mapping(call.source).map(|mapping| locator_record(&mapping.locator)),
        "evidence_id": call.evidence.get(), "target_evidence_id": call.target_evidence.get(),
        "invocation_mode": call.invocation_mode.label(), "execution_timing": call.execution_timing.label(),
        "callee_value_id": call.callee.get(), "receiver_value_id": call.receiver.map(|id| id.get()),
        "arguments": call.arguments.iter().map(|argument| json!({"value_id":argument.value.get(), "expansion":argument.expansion.label(), "keyword":argument.keyword, "source":value_source(procedure, argument.value)})).collect::<Vec<_>>(),
        "normal_results": call.normal_result_values().map(|id| id.get()).collect::<Vec<_>>(),
        "thrown_value_id": call.thrown.map(|id| id.get()), "normal_continuation": continuation(call.normal_continuation),
        "exceptional_continuation": continuation(call.exceptional_continuation), "dispatch": dispatch,
    })
}

fn value_source(procedure: &ProcedureHandle, id: ValueId) -> Option<Value> {
    let semantics = procedure.semantics();
    let value = semantics.value(id)?;
    let mapping = semantics.source_mapping(value.source)?;
    Some(locator_record(&mapping.locator))
}

fn value_record(value: &ValueHandle, snapshots: &SnapshotEvidence<'_>) -> Value {
    json!({
        "procedure": procedure_identity(value.procedure(), snapshots),
        "value_id": value.id().get(),
        "source": value_source(value.procedure(), value.id()),
    })
}

fn port_record(port: &ProcedurePortHandle, snapshots: &SnapshotEvidence<'_>) -> Value {
    let slot = match port.kind() {
        ProcedurePortKind::Receiver => json!({"kind": "receiver"}),
        ProcedurePortKind::Parameter { ordinal } => json!({"kind": "parameter", "ordinal": ordinal}),
        ProcedurePortKind::NormalReturn => json!({"kind": "normal_return"}),
        ProcedurePortKind::IndexedNormalReturn { ordinal } => json!({"kind": "indexed_normal_return", "ordinal": ordinal}),
        ProcedurePortKind::ExceptionalReturn => json!({"kind": "exceptional_return"}),
        ProcedurePortKind::Capture { slot } => json!({"kind": "capture", "slot": slot.get()}),
    };
    json!({"procedure": procedure_identity(port.procedure(), snapshots), "port": slot})
}

fn relation_record(relation: &OracleRelationHandle, snapshots: &SnapshotEvidence<'_>) -> Value {
    let record = relation.record();
    json!({
        // Relation IDs are arena-local, not persistent or globally unique.
        "relation_id": relation.id().get(), "proven": record.is_proven(),
        "complete": record.is_complete(),
        "evidence": record.evidence().iter().map(|evidence| json!({
            "procedure": procedure_identity(evidence.procedure(), snapshots),
            "evidence_id": evidence.id().get(),
        })).collect::<Vec<_>>(),
    })
}

fn binding_record(binding: &CallBinding, snapshots: &SnapshotEvidence<'_>) -> Value {
    match binding {
        CallBinding::Receiver { relation, actual, formal } => json!({
            "kind": "receiver", "actual": value_record(actual, snapshots),
            "formal": port_record(formal, snapshots), "relation": relation_record(relation, snapshots),
        }),
        CallBinding::ArgumentGroup(group) => json!({
            "kind": "argument_group", "coverage": group.coverage().label(),
            "sources": group.sources(), "closure_relation": relation_record(group.closure_relation(), snapshots),
            "mappings": group.mappings().iter().map(|mapping| {
                let row = mapping.value();
                let member = match row.member() {
                    CallArgumentMember::Whole => json!({"kind": "whole"}),
                    CallArgumentMember::Positional(ordinal) => json!({"kind": "positional", "ordinal": ordinal}),
                    CallArgumentMember::Keyword(name) => json!({"kind": "keyword", "name": name}),
                    CallArgumentMember::LanguageDefined(name) => json!({"kind": "language_defined", "name": name}),
                };
                json!({"source_index": row.source_index(), "member": member,
                    "actual": value_record(row.actual().value(), snapshots),
                    "formal": port_record(row.formal(), snapshots),
                    "passing_mode": format!("{:?}", row.mode()),
                    "conversion": format!("{:?}", row.conversion()),
                    "proof": mapping.proof().label(), "completeness": mapping.completeness().label(),
                    "provenance": mapping.provenance().iter().map(|r| relation_record(r, snapshots)).collect::<Vec<_>>(),
                })
            }).collect::<Vec<_>>(),
        }),
        CallBinding::ImplicitArgument { relation, formal_ordinal, source, formal, kind } => json!({
            "kind": "implicit_argument", "implicit_kind": format!("{kind:?}"), "formal_ordinal": formal_ordinal,
            "source": value_record(source, snapshots), "formal": port_record(formal, snapshots),
            "relation": relation_record(relation, snapshots),
        }),
        CallBinding::NormalReturn { relation, formal, result }
        | CallBinding::ExceptionalReturn { relation, formal, result } => json!({
            "kind": if matches!(binding, CallBinding::NormalReturn { .. }) {"normal_return"} else {"exceptional_return"},
            "formal": port_record(formal, snapshots), "result": value_record(result, snapshots),
            "relation": relation_record(relation, snapshots),
        }),
    }
}

fn continuation(value: ControlContinuation) -> Value {
    json!({"kind": value.label(), "target_point_id": value.target().map(|p| p.get())})
}

fn gap_subject(subject: SemanticGapSubject) -> Value {
    let id = match subject {
        SemanticGapSubject::Procedure | SemanticGapSubject::Point => Value::Null,
        SemanticGapSubject::Value(id) => json!(id.get()),
        SemanticGapSubject::MemoryLocation(id) => json!(id.get()),
        SemanticGapSubject::Capture(id) => json!(id.get()),
        SemanticGapSubject::CallSite(id) => json!(id.get()),
        SemanticGapSubject::CallContinuation {call_site, kind} => json!({"call_site": call_site.get(), "kind": kind.label()}),
        SemanticGapSubject::AsyncContinuation {suspend, kind} => json!({"suspend": suspend.get(), "kind": kind.label()}),
    };
    json!({"kind": subject.label(), "id": id})
}

/// Follow exact procedure-local uses of deferred results established by the
/// dispatch oracle, including reads through certified local aliases.
fn deferred_async_result_uses(
    procedure: &ProcedureHandle,
    results: BTreeMap<ValueId, CallSiteId>,
    flow: Option<&FlowStateDerivation>,
) -> Vec<Value> {
    if results.is_empty() {
        return Vec::new();
    }
    let semantics = procedure.semantics();
    let aliases = flow
        .map(|flow| deferred_result_aliases(procedure, flow, &results))
        .unwrap_or_default();
    let origin_value = |value| aliases.get(&value).and_then(Option::as_ref)
        .map_or(value, |alias| alias.origin);
    let mut results: BTreeMap<_, _> = results.into_iter()
        .map(|(value, origin)| (value, (origin, Vec::new())))
        .collect();
    for point in semantics.points() {
        for event in point.events.iter() {
            let (value, kind) = match event.effect {
                SemanticEffect::AsyncSuspend { awaited: Some(operand), .. } => {
                    (operand, "await_operand")
                }
                SemanticEffect::ValueFlow { kind: ValueFlowKind::Return, source, .. } => {
                    (source, "procedure_return")
                }
                _ => continue,
            };
            if let Some((_, uses)) = results.get_mut(&origin_value(value))
                && semantics.evidence_row(event.evidence).is_some_and(|row| {
                    row.proof == ProofStatus::Proven
                        && row.completeness == EvidenceCompleteness::Complete
                })
            {
                uses.push(json!({
                    "kind": kind, "point_id": point.id.get(),
                    "source_mapping_id": event.source.get(), "evidence_id": event.evidence.get(),
                }));
            }
        }
    }
    for call in semantics.call_sites() {
        if !semantics.evidence_row(call.evidence).is_some_and(|row| {
            row.proof == ProofStatus::Proven
                && row.completeness == EvidenceCompleteness::Complete
        }) {
            continue;
        }
        for (position, argument) in call.arguments.iter().enumerate() {
            if let Some((origin, uses)) = results.get_mut(&origin_value(argument.value))
                && call.id != *origin
            {
                uses.push(json!({
                    "kind": "call_argument", "call_site_id": call.id.get(),
                    "point_id": call.point.get(), "argument_position": position,
                    "source_mapping_id": call.source.get(), "evidence_id": call.evidence.get(),
                }));
            }
        }
    }
    results.into_iter().map(|(value, (origin, uses))| json!({
        "origin_call_site_id": origin.get(), "value_id": value.get(),
        "uses": uses, "scope": "exact_local_value_id",
        "body_execution": "unknown", "cancellation": "unknown",
    })).collect()
}

/// One call occurrence with its exact snapshot-bound owning procedure.
fn contextual_call_record(
    call: &brokk_bifrost_analysis::analyzer::semantic::CallSiteHandle,
    snapshots: &SnapshotEvidence<'_>,
) -> Option<Value> {
    let procedure = call.procedure();
    snapshots.matching_sha256(procedure.artifact())?;
    let semantics = procedure.semantics();
    let row = semantics.call_site(call.id())?;
    let evidence = semantics.evidence_row(row.evidence)?;
    let mapping = semantics.source_mapping(row.source)?;
    if evidence.proof != ProofStatus::Proven || evidence.completeness != EvidenceCompleteness::Complete
        || mapping.kind != brokk_bifrost_analysis::analyzer::semantic::SourceMappingKind::Exact
    { return None; }
    Some(json!({"procedure": procedure_identity(procedure, snapshots),
        "call_site_id": call.id().get(), "source": locator_record(&mapping.locator)}))
}

/// 只投影同快照的原生 Task 回执；不把调度前提变成 body 完成证明。
fn deferred_task_record(
    receipt: &DeferredTaskActivation,
    snapshots: &SnapshotEvidence<'_>,
) -> Option<Value> {
    let caller = receipt.scheduler.procedure();
    snapshots.matching_sha256(caller.artifact())?;
    snapshots.matching_sha256(receipt.target.artifact())?;
    let authority = receipt.authority.selected_python_stdlib()?;
    let scheduler = contextual_call_record(&receipt.scheduler, snapshots)?;
    let construction = contextual_call_record(&receipt.construction, snapshots)?;
    let toolchain = authority.evidence().toolchain.as_ref().map(|coordinate| {
        json!({
            "name": coordinate.name,
            "version": coordinate.version.as_ref().map(ToString::to_string),
        })
    });
    Some(json!({
        "proof": "PROVEN", "scope": "IF_EXACT_SCHEDULER_CALL_RETURNS_NORMALLY",
        "model_preconditions": [receipt.model_premise.label()],
        "runtime_modification_excluded": "UNKNOWN",
        "scheduler": scheduler, "construction": construction,
        "target": procedure_identity(&receipt.target, snapshots),
        "origin_value_id": receipt.origin_value.get(), "payload_value_id": receipt.payload.get(),
        "argument_position": receipt.argument_position, "formal_ordinal": receipt.formal_ordinal,
        "alias_event_ids": receipt.alias_events,
        "model": {
            "model_id": receipt.binding.model_id(),
            "content_sha256": receipt.binding.content().to_string(),
            "contract_version": receipt.binding.contract_version(),
            "manifest_sha256": authority.model_manifest_sha256(),
            "configuration_sha256": authority.evidence().configuration,
        },
        "authority": {
            "kind": "checked_python_stdlib", "source_scope": authority.source_scope(),
            "source_path": authority.source_path(), "module_path": authority.module_path(),
            "toolchain": toolchain,
        },
        "body_entry": "UNKNOWN", "body_completion": "UNKNOWN", "cancellation": "UNKNOWN",
    }))
}

/// 完整流与异步交付查询复用同一个 Task 回执 owner，并保留中断及错误。
fn task_activation_record(
    provider: &WorkspaceValueFlowProvider<'_>,
    procedure: &ProcedureHandle,
    flow: Option<&FlowStateDerivation>,
    snapshots: &SnapshotEvidence<'_>,
    request: &mut SemanticRequest<'_>,
) -> Value {
    let inventory = deferred_task_activations_with_provider(provider, procedure, flow, request);
    let failed = inventory.open.iter().any(|reason| matches!(reason, DeferredTaskOpenReason::ProviderFailed { .. }));
    let stopped = inventory.open.contains(&DeferredTaskOpenReason::QueryStopped)
        || request.stop_observed() || request.cancellation.soft_deadline_passed();
    let receipts = if failed || stopped {
        Vec::new()
    } else {
        inventory.activations.iter().filter_map(|receipt| deferred_task_record(receipt, snapshots)).collect()
    };
    json!({
        "outcome": if failed { "error" } else if stopped { "query_stopped" } else { "complete" },
        "query_stopped": stopped, "scope": "witnessed_instances_only", "receipts": receipts,
        "open_reasons": inventory.open.iter().map(|reason| format!("{reason:?}")).collect::<Vec<_>>(),
        // 稳定结构关联真正的调度或构造站点；消费者无需解析调试字符串。
        "open_boundaries": inventory.open.iter().map(|reason| {
            let (reason, call) = match reason {
                DeferredTaskOpenReason::NoActiveModels => ("NoActiveModels", None),
                DeferredTaskOpenReason::FlowIdentityMismatch => ("FlowIdentityMismatch", None),
                DeferredTaskOpenReason::FlowUnavailable => ("FlowUnavailable", None),
                DeferredTaskOpenReason::QueryStopped => ("QueryStopped", None),
                DeferredTaskOpenReason::ProviderFailed { call } => ("ProviderFailed", Some(*call)),
                DeferredTaskOpenReason::DispatchUnavailable { call } => ("DispatchUnavailable", Some(*call)),
                DeferredTaskOpenReason::SummarySelectionOpen { call } => ("SummarySelectionOpen", Some(*call)),
                DeferredTaskOpenReason::UnsupportedSpawnCondition { call } => ("UnsupportedSpawnCondition", Some(*call)),
                DeferredTaskOpenReason::PayloadBindingOpen { call } => ("PayloadBindingOpen", Some(*call)),
                DeferredTaskOpenReason::ConstructionBindingOpen { call } => ("ConstructionBindingOpen", Some(*call)),
                DeferredTaskOpenReason::ModelCallShapeOpen { call } => ("ModelCallShapeOpen", Some(*call)),
                DeferredTaskOpenReason::DeferredOriginOpen { call } => ("DeferredOriginOpen", Some(*call)),
            };
            json!({"scope":"task_activation", "reason":reason, "call_site_id":call.map(|id| id.get())})
        }).collect::<Vec<_>>(),
    })
}

/// Conditional native callback targets under one selected caller and one exact
/// entering call. This is not evidence that the context actually executes.
fn contextual_callback_dispatch(
    provider: &WorkspaceValueFlowProvider<'_>,
    root: &ProcedureHandle,
    max_sites: usize,
    snapshots: &SnapshotEvidence<'_>,
    cancellation: &CancellationToken,
    budget: &mut SemanticBudget,
) -> Value {
    use brokk_bifrost_analysis::analyzer::semantic::OracleLimits;
    use brokk_bifrost_flow::value_flow::{
        ContextualClosureLimits, discover_contextual_closure,
    };
    let context_cap = max_sites.min(64);
    let procedure_cap = max_sites.min(32);
    if root.artifact().key().language().language() != Language::Go {
        return json!({"scope":"IF_EXACT_CONTEXT_REACHED", "global_entry":"unknown",
            "status":"unsupported_language", "truncated":false, "receipts":[]});
    }
    let closure = match discover_contextual_closure(
        provider, root,
        ContextualClosureLimits { max_procedures: procedure_cap, max_contexts: context_cap, oracle: OracleLimits::default() },
        budget, cancellation,
    ) {
        Ok(value) => value,
        Err(error) => return json!({"scope":"IF_EXACT_CONTEXT_REACHED", "global_entry":"unknown",
            "outcome":"error", "diagnostic":error.to_string(),
            "status":"provider_error", "truncated":true, "receipts":[]}),
    };
    let mut omitted = 0usize;
    let mut receipts = Vec::new();
    for row in &closure.dispatch {
        let Some(answer) = row.answer.available_value() else { continue; };
        let Some(proof) = answer.argument_callable() else { continue; };
        if !row.answer.is_complete() || row.context.was_truncated()
            || row.context.calls().len() != 1
            || row.context.calls()[0] != *proof.entering_call()
            || proof.entering_call().procedure().durable_key() != root.durable_key()
            || proof.callee().durable_key() != row.call.procedure().durable_key()
            || answer.coverage() != CandidateCoverage::Exhaustive
            || !answer.boundaries().is_empty() || answer.candidates().len() != 1
            || proof.binding().is_empty()
            || proof.binding().iter().any(|relation| {
                !relation.record().is_proven() || !relation.record().is_complete()
                    || relation.record().evidence().iter().any(|e| snapshots.matching_sha256(e.procedure().artifact()).is_none())
            })
        { omitted += 1; continue; }
        let candidate = &answer.candidates()[0];
        if candidate.target().durable_key() != proof.closure().durable_key()
            || candidate.proof() != &ProofStatus::Proven
            || candidate.completeness() != &EvidenceCompleteness::Complete
            || candidate.provenance().iter().any(|relation| {
                !relation.record().is_proven() || !relation.record().is_complete()
                    || relation.record().evidence().iter().any(|e| snapshots.matching_sha256(e.procedure().artifact()).is_none())
            })
            || [proof.closure(), proof.callee(), proof.actual().procedure(), proof.creation().procedure()]
                .iter().any(|p| snapshots.matching_sha256(p.artifact()).is_none())
        { omitted += 1; continue; }
        let (Some(entering), Some(callback)) = (
            contextual_call_record(proof.entering_call(), snapshots),
            contextual_call_record(&row.call, snapshots),
        ) else { omitted += 1; continue; };
        receipts.push(json!({
            "proof":"proven", "completeness":"complete", "dispatch_coverage":"exhaustive",
            "scope":"IF_EXACT_CONTEXT_REACHED", "actual_execution":"unknown",
            "entering_call":entering, "callback_call":callback,
            "formal_ordinal":proof.formal_ordinal(),
            "actual":value_record(proof.actual(), snapshots),
            "creation":value_record(proof.creation(), snapshots),
            "target":procedure_identity(proof.closure(), snapshots),
            "dispatch_provenance":candidate.provenance().iter().map(|r| relation_record(r, snapshots)).collect::<Vec<_>>(),
            "binding_provenance":proof.binding().iter().map(|r| relation_record(r, snapshots)).collect::<Vec<_>>(),
            "captures": if proof.captures().is_empty() { "none" } else { "open" },
        }));
    }
    let stopped = closure.truncated
        || matches!(closure.status.label(), "cancelled" | "exceeded_budget")
        || SemanticRequest::new(budget, cancellation).stop_observed()
        || cancellation.soft_deadline_passed();
    if stopped { receipts.clear(); }
    json!({"scope":"IF_EXACT_CONTEXT_REACHED", "global_entry":"unknown",
        "outcome":closure.status.label(), "query_stopped":stopped,
        "status":format!("{:?}", closure.status), "truncated":closure.truncated,
        "max_contexts":context_cap, "max_procedures":procedure_cap,
        "omitted_receipts":omitted, "receipts":receipts})
}

fn procedure_record(
    provider: &WorkspaceValueFlowProvider<'_>,
    dispatch_pool: Option<&PreparedWorkspaceDispatchPool<'_>>,
    procedure: &ProcedureHandle,
    budget: &mut SemanticBudget,
    cancellation: &CancellationToken,
    snapshots: &SnapshotEvidence<'_>,
    flow: Option<&FlowStateDerivation>,
) -> Value {
    let semantics = procedure.semantics();
    let mut deferred_results = BTreeMap::new();
    let calls = semantics.call_sites().iter().map(|call| {
        let dispatch = if let Some(handle) = procedure.call_site_handle(call.id) {
            let request = &mut SemanticRequest::new(budget, cancellation);
            let outcome = if let Some(pool) = dispatch_pool {
                let outcome = pool.resolve_call(&handle, request);
                if let Ok(answer) = &outcome {
                    record_dispatch_read(provider.oracle().workspace(), &handle, answer);
                }
                outcome
            } else {
                provider.resolve_call(&handle, request)
            };
            match outcome {
                Ok(outcome) => {
                    let answer = outcome.available_value();
                    if let Some(target) = answer.and_then(|result| exact_deferred_async_target(&handle, result))
                        && snapshots.matching_sha256(target.artifact()).is_some()
                        && let Some(value) = call.result
                    {
                        deferred_results.insert(value, call.id);
                    }
                    let mut dispatch = dispatch_record(&outcome, snapshots);
                    for (index, candidate) in answer.into_iter().flat_map(|answer| answer.candidates()).enumerate() {
                        let target = candidate.target();
                        let bindings = if snapshots.matching_sha256(target.artifact()).is_some() {
                            match provider.call_bindings(&handle, candidate, &OracleCallContext::default(), &mut SemanticRequest::new(budget, cancellation)) {
                                Ok(result) => json!({"outcome": result.label(),
                                    "coverage": result.available_value().map(|b| b.coverage().label()),
                                    "bindings": result.available_value().map(|b| b.bindings().iter().map(|row| binding_record(row, snapshots)).collect::<Vec<_>>()),
                                }),
                                Err(error) => json!({"outcome": "error", "diagnostic": error.to_string()}),
                            }
                        } else { json!({"outcome": "source_snapshot_mismatch"}) };
                        dispatch["candidates"][index]["call_bindings"] = bindings;
                    }
                    dispatch
                }
                Err(error) => json!({"outcome": "error", "diagnostic": error.to_string()}),
            }
        } else { json!({"outcome": "call_handle_unavailable"}) };
        call_record(procedure, call, dispatch)
    }).collect::<Vec<_>>();
    let deferred_tasks = task_activation_record(
        provider, procedure, flow, snapshots, &mut SemanticRequest::new(budget, cancellation),
    );
    let mut record = json!({
        "callee_body_completion": crate::contract_evidence_closure::callee_body_normal_completion(
            procedure, &snapshots.hashes, cancellation
        ).then(|| json!({
            "callee_body_normal_completion": "PROVEN",
            "scope": "CALLEE_BODY_AFTER_ENTRY_ONLY",
            "caller_evaluation_and_exceptional_continuation": "OPEN",
        })),
        "entry_point_id": semantics.entry_point().get(), "normal_exit_point_id": semantics.normal_exit_point().get(),
        "exceptional_exit_point_id": semantics.exceptional_exit_point().get(),
        "calls": calls,
        "deferred_async_result_uses": deferred_async_result_uses(procedure, deferred_results, flow),
        "deferred_task_activations": deferred_tasks,
        "gaps": semantics.gaps().iter().map(|gap| json!({"gap_id":gap.id.get(),"point_id":gap.point.get(),"subject":gap_subject(gap.subject),"capability":gap.capability.label(),"impacts":gap.impacts.iter().map(|impact| impact.label()).collect::<Vec<_>>(),"kind":gap.kind.label(),"detail":gap.detail,"source_mapping_id":gap.source.get(),"evidence_id":gap.evidence.get()})).collect::<Vec<_>>(),
    });
    record.as_object_mut().expect("procedure record object")
        .extend(procedure_body_record(procedure, snapshots));
    record
}

// Lexical identities and body returns are available without deriving sibling
// Flow or resolving their calls.
fn procedure_body_record(
    procedure: &ProcedureHandle,
    snapshots: &SnapshotEvidence<'_>,
) -> serde_json::Map<String, Value> {
    let semantics = procedure.semantics();
    let execution_events = semantics.points().iter().flat_map(|point| point.events.iter().filter_map(move |event| {
        let detail = match &event.effect {
            SemanticEffect::AsyncSuspend { awaited, normal_resume, exceptional_resume } => json!({
                "awaited_value_id": awaited.map(|id| id.get()), "normal_resume": continuation(*normal_resume),
                "exceptional_resume": continuation(*exceptional_resume),
            }),
            SemanticEffect::AsyncResume { suspend, kind, result } => json!({"suspend_point_id":suspend.get(), "resume_kind":kind.label(), "result_value_id":result.map(|id| id.get())}),
            SemanticEffect::ProcedureReturn {value} | SemanticEffect::Throw {value} => json!({
                "value_id": value.map(|id| id.get()),
                "value_source": value.and_then(|id| value_source(procedure, id)),
            }),
            _ => return None,
        };
        Some(json!({"point_id":point.id.get(), "kind": event.effect.label(), "source_mapping_id":event.source.get(), "evidence_id":event.evidence.get(), "detail":detail}))
    })).collect::<Vec<_>>();
    let mut record = procedure_declaration_record(procedure, snapshots);
    record.insert("execution_events".to_owned(), json!(execution_events));
    record.insert("evidence".to_owned(), json!(semantics.evidence_rows().iter().map(|row| json!({"evidence_id":row.id.get(),"proof":row.proof.label(),"completeness":row.completeness.label(),"proof_detail":format!("{:?}",row.proof),"completeness_detail":format!("{:?}",row.completeness),"sources":row.sources.iter().map(|id| id.get()).collect::<Vec<_>>()})).collect::<Vec<_>>()));
    record.insert("source_mappings".to_owned(), json!(semantics.source_mappings().iter().map(|row| json!({"source_mapping_id":row.id.get(),"source":locator_record(&row.locator),"kind":row.kind.label()})).collect::<Vec<_>>()));

    record
}

#[derive(Clone, Copy, PartialEq)]
pub(crate) enum Projection {
    Full,
    LocalOrigins,
    ParameterPorts,
    Variable(ProcedureId),
}

pub(crate) fn inventory(
    workspace: &WorkspaceAnalyzer,
    artifact: Option<&Arc<SemanticArtifact>>,
    materialization: &str,
    flow: &FileFlowState,
    hashes: &BTreeMap<String, String>,
    cancellation: &CancellationToken,
    projection: Projection,
) -> Value {
    inventory_selected(
        workspace, artifact, materialization, Some(flow), None, hashes, cancellation, projection,
        &mut SemanticBudget::default(),
    )
}

/// Collect the semantic procedures of one file, or the procedure matched to
/// one indexed caller. This keeps lexical Handle IDs out of CodeUnit rows.
pub(crate) fn query_projection(
    workspace: &WorkspaceAnalyzer,
    file: &ProjectFile,
    snapshot: &SourceSnapshot,
    caller: Option<(&CodeUnit, usize)>,
) -> Value {
    catch_unwind(AssertUnwindSafe(|| {
        let cancellation = CancellationToken::default();
        let mut budget = SemanticBudget::default();
        let request = &mut SemanticRequest::new(&mut budget, &cancellation);
        let outcome = match workspace.materialize_program_semantics(file, request) {
            Ok(outcome) => outcome,
            Err(error) => return json!({
                "outcome": "error", "diagnostic": error.to_string(), "procedures": [],
            }),
        };
        let Some(artifact) = outcome.available_value() else {
            return json!({"outcome": outcome.label(), "procedures": []});
        };
        let caller = match caller {
            Some((declaration, max_sites)) => {
                let Some(procedure) = crate::contract_evidence_cli::procedure_for_declaration(
                    workspace.analyzer(), artifact, declaration,
                ) else {
                    return json!({"outcome": "caller_procedure_unavailable", "procedures": []});
                };
                if procedure.semantics().call_sites().len() > max_sites {
                    return json!({"outcome": "site_budget_exceeded", "procedures": []});
                }
                Some((procedure.id(), max_sites))
            }
            None => None,
        };
        let hashes = snapshot.files.iter().map(|row| {
            (row.path.clone(), row.sha256.clone())
        }).collect();
        inventory_selected(
            workspace, Some(artifact), outcome.label(), None, caller, &hashes, &cancellation, Projection::Full,
            &mut budget,
        )
    })).unwrap_or_else(|_| {
        json!({"outcome": "error", "diagnostic": "native semantic provider panicked", "procedures": []})
    })
}

/// 文件声明只投影原生词法元数据；异步交付由职责查询一次完成。
pub(crate) fn declarations_projection(
    workspace: &WorkspaceAnalyzer,
    file: &ProjectFile,
    snapshot: &SourceSnapshot,
) -> Value {
    let projection = || {
        let cancellation = CancellationToken::default();
        let mut budget = SemanticBudget::default();
        let mut request = SemanticRequest::new(&mut budget, &cancellation);
        let outcome = match workspace.materialize_program_semantics(file, &mut request) {
            Ok(outcome) => outcome,
            Err(error) => return json!({"outcome":"error", "diagnostic":error.to_string(), "procedures":[]}),
        };
        if request.stop_observed() || cancellation.soft_deadline_passed()
            || matches!(outcome, SemanticOutcome::Cancelled { .. } | SemanticOutcome::ExceededBudget { .. })
        {
            return json!({"outcome":outcome.label(), "query_stopped":true, "procedures":[]});
        }
        let Some(artifact) = outcome.available_value() else {
            return json!({"outcome":outcome.label(), "query_stopped":false, "procedures":[]});
        };
        let snapshots = SnapshotEvidence {
            sources: SemanticSourceEvidence::new(workspace, &cancellation),
            hashes: snapshot.files.iter().map(|row| (row.path.as_str(), row.sha256.as_str())).collect(),
        };
        let Some(source_sha256) = snapshots.matching_sha256(artifact) else {
            return json!({"outcome":"source_snapshot_mismatch", "procedures":[]});
        };
        let procedures = artifact.procedures().iter().filter_map(|row| artifact.procedure_handle(row.id()))
            .map(|procedure| procedure_declaration_record(&procedure, &snapshots)).collect::<Vec<_>>();
        json!({"outcome":outcome.label(), "source_sha256":source_sha256,
            "semantic_content_identity":artifact.key().revision().content().to_string(),
            "query_stopped":request.stop_observed() || cancellation.soft_deadline_passed(),
            "procedures":procedures})
    };
    let mut result = catch_unwind(AssertUnwindSafe(projection)).unwrap_or_else(|_| {
        json!({"outcome":"error", "diagnostic":"native declarations provider panicked", "procedures":[]})
    });
    result["projection"] = json!("declarations");
    result["coverage_scope"] = json!("selected_file_declarations");
    // 无值结果也携带所请求文件身份，正证据仍必须通过上方 artifact 匹配。
    let path = file.rel_path().to_string_lossy();
    result["source_sha256"] = json!(snapshot.files.iter()
        .find(|row| row.path.as_str() == path.as_ref()).map(|row| row.sha256.as_str()));
    result
}

/// Bounded native memos for an immutable workspace owned by one Graph Session.
#[derive(Default)]
pub(crate) struct AsyncUsageSessionMemo {
    transfer_behavior: Option<IcfgProviderBehaviorIdentity>,
    outcomes: QueryLocalIcfgOutcomeCache<'static>,
}

impl AsyncUsageSessionMemo {
    fn derive_flow(
        &mut self,
        workspace: &WorkspaceAnalyzer,
        file: &ProjectFile,
        outcome: SemanticOutcome<Arc<SemanticArtifact>>,
        request: &mut FlowStateRequest<'_>,
    ) -> FileFlowState {
        // Ordinary FlowState uses the raw (unmodeled) control graph. Share
        // only its native transfer outcomes, which replay reads and budget
        // admission on a hit. Prepared source sessions stay query-local.
        let provider = WorkspaceIcfgProvider::with_active_semantic_model_snapshot(workspace, None);
        let behavior = provider.behavior_identity();
        let retained = self.outcomes.call_transfers.get_mut().expect("ICFG call-transfer memo lock");
        if self.transfer_behavior.as_ref() != Some(&behavior) {
            retained.clear();
            self.transfer_behavior = Some(behavior);
        }

        let transfers = &provider.outcome_cache.call_transfers;
        let available = retained.len();
        *transfers.lock().expect("ICFG call-transfer memo lock") =
            std::mem::take(retained);
        let flow = flow_state_for_materialized_artifact_with_provider(
            workspace, file, outcome, request, &provider,
        );

        // Limit what a worker carries into the next file. The current file
        // still uses the ordinary Bifrost query budget and retention rules.
        const MAX_TRANSFERS: usize = 4_096;
        const MAX_ARTIFACT_BYTES: u64 = 32 * 1024 * 1024;
        let (artifact_bytes, _, _) = provider.cached_artifact_bytes();
        let mut transfers = transfers.lock().expect("ICFG call-transfer memo lock");
        if transfers.len() <= MAX_TRANSFERS && artifact_bytes <= MAX_ARTIFACT_BYTES {
            *retained = std::mem::take(&mut *transfers);
        }
        brokk_bifrost_core::profiling::note_with(|| {
            format!(
                "rqg.async_usage.transfer_memo available={available} retained={}",
                retained.len()
            )
        });
        flow
    }
}

/// 一个文件请求一次返回构造、使用与 Task 回执；仅为已认证构造派生使用证据。
pub(crate) fn async_usage_projection(
    workspace: &WorkspaceAnalyzer,
    file: &ProjectFile,
    snapshot: &SourceSnapshot,
    memo: Option<&mut AsyncUsageSessionMemo>,
) -> Value {
    let projection = || {
        let cancellation = CancellationToken::default();
        let _scope = AnalyzerQueryScope::with_cancellation(workspace.analyzer(), &cancellation);
        let mut budget = SemanticBudget::default();
        let mut request = SemanticRequest::new(&mut budget, &cancellation);
        let provider = {
            let _profile = brokk_bifrost_core::profiling::scope("rqg.async_usage.value_flow_provider");
            WorkspaceValueFlowProvider::new(workspace, ValueFlowCache::default())
        };
        let outcome = {
            let _profile = brokk_bifrost_core::profiling::scope("rqg.async_usage.materialize");
            match workspace.materialize_program_semantics(file, &mut request) {
                Ok(outcome) => outcome,
                Err(error) => return json!({"outcome":"error", "diagnostic":error.to_string(), "procedures":[]}),
            }
        };
        let materialization = outcome.label();
        if request.stop_observed() || cancellation.soft_deadline_passed()
            || matches!(&outcome, SemanticOutcome::Cancelled { .. } | SemanticOutcome::ExceededBudget { .. })
        {
            return json!({"outcome":materialization, "query_stopped":true, "procedures":[]});
        }
        let Some(artifact) = outcome.available_value().cloned() else {
            // 未物化的 OPEN 仍经过同一个原生完整入口，不能当作无构造。
            let mut flow_request = FlowStateRequest::new(&cancellation);
            let flow = flow_state_for_materialized_artifact(workspace, file, outcome, &mut flow_request);
            return json!({"outcome":materialization, "procedures":[], "flow_analysis":"whole_file",
                "query_stopped":flow_request.refusal_count() > 0 || cancellation.is_cancelled() || cancellation.soft_deadline_passed(),
                "open_calls":[{"scope":"file_materialization", "outcome":materialization}],
                "flow_open_reasons":flow.completeness.reasons().iter().map(|reason| format!("{reason:?}")).collect::<Vec<_>>()});
        };
        let snapshots = SnapshotEvidence {
            sources: SemanticSourceEvidence::new(workspace, &cancellation),
            hashes: snapshot.files.iter().map(|row| (row.path.as_str(), row.sha256.as_str())).collect(),
        };
        let Some(source_sha256) = snapshots.matching_sha256(&artifact) else {
            return json!({"outcome":"source_snapshot_mismatch", "procedures":[]});
        };
        let mut open = Vec::new();
        if !outcome.is_complete() {
            open.push(json!({"scope":"file_materialization", "outcome":materialization}));
        }
        if provider.oracle().active_semantic_models().is_none() {
            open.push(json!({"scope":"task_models", "outcome":"unknown", "reason":"NoActiveModels"}));
        }
        let mut prepared = Vec::new();
        let mut has_origins = false;
        let dispatch_profile = brokk_bifrost_core::profiling::scope("rqg.async_usage.call_inventory");
        for row in artifact.procedures() {
            let Some(procedure) = artifact.procedure_handle(row.id()) else {
                return json!({"outcome":"error", "diagnostic":"native procedure handle unavailable", "procedures":[]});
            };
            let semantics = procedure.semantics();
            if !semantics.gaps().is_empty() {
                open.push(json!({"scope":"procedure_materialization", "procedure_wire_id":procedure_wire_id(&procedure),
                    "outcome":"unknown", "reason":"semantic_gaps", "gaps":semantics.gaps().len()}));
            }
            let mut calls = Vec::new();
            let mut origins = BTreeMap::new();
            for row in semantics.call_sites() {
                if request.stop_observed() || cancellation.soft_deadline_passed()
                    || request.budget.admit(SemanticWork { nested_entries:1, ..SemanticWork::default() }).is_err()
                {
                    return json!({"outcome":"query_stopped", "query_stopped":true, "procedures":[]});
                }
                let Some(call) = procedure.call_site_handle(row.id) else {
                    return json!({"outcome":"error", "diagnostic":"native call handle unavailable", "procedures":[]});
                };
                let dispatch = match provider.resolve_call(&call, &mut request) {
                    Ok(dispatch) => dispatch,
                    Err(error) => return json!({"outcome":"error", "diagnostic":error.to_string(), "procedures":[]}),
                };
                if request.stop_observed() || cancellation.soft_deadline_passed()
                    || matches!(&dispatch, SemanticOutcome::Cancelled { .. } | SemanticOutcome::ExceededBudget { .. })
                {
                    return json!({"outcome":dispatch.label(), "query_stopped":true, "procedures":[]});
                }
                let answer = dispatch.available_value();
                let target = answer.and_then(|answer| exact_deferred_async_target(&call, answer));
                if let Some(target) = target.as_ref() {
                    if snapshots.matching_sha256(target.artifact()).is_none() {
                        return json!({"outcome":"source_snapshot_mismatch", "procedures":[]});
                    }
                    if let Some(value) = row.result {
                        origins.insert(value, row.id);
                        has_origins = true;
                    }
                }
                // 未闭合 dispatch 保留为证据边界。Flow 只跟踪已认证构造的使用，
                // 不会把未知派发补成构造，因此开放域本身不触发使用派生。
                let closed = dispatch.is_complete() && answer.is_some_and(|answer| {
                    answer.coverage() == CandidateCoverage::Exhaustive && answer.boundaries().is_empty()
                        && answer.candidates().iter().all(|candidate| {
                            candidate.proof() == &ProofStatus::Proven
                                && candidate.completeness() == &EvidenceCompleteness::Complete
                                && snapshots.matching_sha256(candidate.target().artifact()).is_some()
                                && (!candidate.target().semantics().properties().is_async || target.is_some())
                        })
                });
                if !closed {
                    open.push(json!({"scope":"call_dispatch", "procedure_wire_id":procedure_wire_id(&procedure),
                        "call_site_id":row.id.get(), "outcome":dispatch.label(), "reason":"dispatch_domain_open"}));
                }
                calls.push(call_record(&procedure, row, dispatch_record(&dispatch, &snapshots)));
            }
            prepared.push((procedure, calls, origins));
        }
        drop(dispatch_profile);
        // 使用投影和 Task 回执都以已认证构造为根。未发现根时仍保留 OPEN，
        // 不作不存在协程或调度的负证明，也不派生无法补出原点的全文件 Flow。
        // 每个文件最多派生一次，避免逐 procedure 重建 SiteIndex 或重置预算。
        let flow = if has_origins {
            let _profile = brokk_bifrost_core::profiling::scope("rqg.async_usage.derive_flow");
            let mut flow_request = FlowStateRequest::new(&cancellation);
            let flow = match memo {
                Some(memo) => memo.derive_flow(workspace, file, outcome, &mut flow_request),
                None => flow_state_for_materialized_artifact(workspace, file, outcome, &mut flow_request),
            };
            if flow_request.refusal_count() > 0 || cancellation.is_cancelled() || cancellation.soft_deadline_passed() {
                return json!({"outcome":"query_stopped", "query_stopped":true, "procedures":[], "flow_analysis":"whole_file"});
            }
            for reason in flow.completeness.reasons().iter().chain(
                flow.procedures.iter().flat_map(|procedure| procedure.completeness.reasons())
            ) {
                if reason.query_stopped() {
                    return json!({"outcome":"query_stopped", "query_stopped":true, "procedures":[], "flow_analysis":"whole_file"});
                }
                match reason {
                    FlowStateIncompleteReason::SourceGenerationChanged => {
                        return json!({"outcome":"source_snapshot_mismatch", "procedures":[], "flow_analysis":"whole_file"});
                    }
                    FlowStateIncompleteReason::SemanticProviderFailed { .. }
                    | FlowStateIncompleteReason::PropertyProviderFailed { .. } => {
                        return json!({"outcome":"error", "diagnostic":format!("{reason:?}"), "procedures":[], "flow_analysis":"whole_file"});
                    }
                    _ => open.push(json!({"scope":"flow_state", "outcome":"unknown", "reason":format!("{reason:?}")})),
                }
            }
            Some(flow)
        } else {
            None
        };
        let flow_by_procedure: BTreeMap<_, _> = flow.iter().flat_map(|flow| &flow.procedures)
            .map(|flow| (flow.procedure, flow)).collect();
        let mut procedures = Vec::new();
        let _profile = brokk_bifrost_core::profiling::scope("rqg.async_usage.project_uses_and_tasks");
        for (procedure, calls, origins) in prepared {
            let derivation = flow_by_procedure.get(&procedure.id()).copied();
            let tasks = task_activation_record(&provider, &procedure, derivation, &snapshots, &mut request);
            if tasks["outcome"] == "error" || tasks["query_stopped"] == true {
                return json!({"outcome":tasks["outcome"], "query_stopped":tasks["query_stopped"],
                    "diagnostic":"native Task inventory did not finish", "procedures":[],
                    "flow_analysis":if flow.is_some() {"whole_file"} else {"not_required_without_witnessed_origins"}});
            }
            let mut record = Value::Object(procedure_declaration_record(&procedure, &snapshots));
            record["calls"] = json!(calls);
            record["deferred_async_result_uses"] = json!(deferred_async_result_uses(&procedure, origins, derivation));
            record["deferred_task_activations"] = tasks;
            procedures.push(record);
        }
        json!({"outcome":materialization, "source_sha256":source_sha256,
            "semantic_content_identity":artifact.key().revision().content().to_string(),
            "query_stopped":request.stop_observed() || cancellation.soft_deadline_passed(),
            "procedures":procedures, "open_calls":open,
            "flow_analysis":if flow.is_some() {"whole_file"} else {"not_required_without_witnessed_origins"}})
    };
    let mut result = catch_unwind(AssertUnwindSafe(projection)).unwrap_or_else(|_| {
        json!({"outcome":"error", "diagnostic":"native async usage provider panicked", "procedures":[]})
    });
    result["projection"] = json!("async_usage");
    result["coverage_scope"] = json!("selected_file_async_usage");
    if result.get("open_calls").is_none() { result["open_calls"] = json!([]); }
    if result.get("query_stopped").is_none() { result["query_stopped"] = json!(false); }
    if result.get("flow_analysis").is_none() { result["flow_analysis"] = json!("not_completed"); }
    let path = file.rel_path().to_string_lossy();
    result["source_sha256"] = json!(snapshot.files.iter()
        .find(|row| row.path.as_str() == path.as_ref()).map(|row| row.sha256.as_str()));
    result
}

/// 保留原生 FlowState 的停止和失败，不把属性子查询的中断当成一般 OPEN。
pub(crate) fn flow_query_termination(
    state: &FileFlowState,
    cancellation: &CancellationToken,
) -> Option<QueryTermination> {
    if cancellation.is_cancelled() { return Some(QueryTermination::Cancelled); }
    if cancellation.soft_deadline_passed() {
        return Some(QueryTermination::BudgetExhausted("native flow soft deadline".to_owned()));
    }
    state.completeness.reasons().iter()
        .chain(state.procedures.iter().flat_map(|procedure| procedure.completeness.reasons()))
        .find_map(|reason| match reason {
            FlowStateIncompleteReason::Cancelled => Some(QueryTermination::Cancelled),
            FlowStateIncompleteReason::BudgetExhausted { .. } => Some(QueryTermination::BudgetExhausted(format!("{reason:?}"))),
            FlowStateIncompleteReason::SourceGenerationChanged
            | FlowStateIncompleteReason::SemanticProviderFailed { .. }
            | FlowStateIncompleteReason::PropertyProviderFailed { .. } => Some(QueryTermination::Failed(format!("{reason:?}"))),
            _ if reason.query_stopped() => Some(QueryTermination::Partial(format!("native flow query stopped: {reason:?}"))),
            _ => None,
        })
}

/// 子查询失败不能由较早的文件物化 complete 覆盖；未知能力仍属于开放域。
pub(crate) fn query_failure(projection: &Value) -> Option<QueryTermination> {
    match projection["outcome"].as_str() {
        Some("error" | "source_snapshot_mismatch") => Some(QueryTermination::Failed(
            projection["diagnostic"].as_str().unwrap_or("native_semantic_query_failed").to_owned(),
        )),
        Some("cancelled") => Some(QueryTermination::Cancelled),
        Some("exceeded_budget" | "site_budget_exceeded") => Some(QueryTermination::BudgetExhausted("native_semantic_budget".to_owned())),
        _ if projection["query_stopped"] == true => Some(QueryTermination::Partial("native_query_stopped".to_owned())),
        _ => None,
    }
}

fn inventory_selected(
    workspace: &WorkspaceAnalyzer,
    artifact: Option<&Arc<SemanticArtifact>>,
    materialization: &str,
    flow: Option<&FileFlowState>,
    caller: Option<(ProcedureId, usize)>,
    hashes: &BTreeMap<String, String>,
    cancellation: &CancellationToken,
    projection: Projection,
    budget: &mut SemanticBudget,
) -> Value {
    let Some(artifact) = artifact else { return json!({"outcome": materialization, "procedures": []}); };
    let snapshots = SnapshotEvidence {
        sources: SemanticSourceEvidence::new(workspace, cancellation),
        hashes: hashes.iter().map(|(path, hash)| (path.as_str(), hash.as_str())).collect(),
    };
    let Some(source_sha256) = snapshots.matching_sha256(artifact) else {
        return json!({"outcome": "source_snapshot_mismatch", "procedures": []});
    };
    if flow.is_some_and(|flow| flow.completeness.reasons().iter()
        .chain(flow.procedures.iter().flat_map(|procedure| procedure.completeness.reasons()))
        .any(FlowStateIncompleteReason::query_stopped))
    {
        return json!({"outcome":"query_stopped", "query_stopped":true,
            "source_sha256":source_sha256, "procedures":[]});
    }
    // 局部标量只消费同一快照的过程身份，不能把未查询的调用分派标成空集。
    if projection == Projection::ParameterPorts {
        // Keep the same handles and source evidence without resolving unrelated callees.
        let procedures = artifact.procedures().iter()
            .filter_map(|row| artifact.procedure_handle(row.id()))
            .map(|handle| json!({
                "identity": procedure_identity(&handle, &snapshots),
                "kind": handle.semantics().kind().label(),
            }))
            .collect::<Vec<_>>();
        return json!({"outcome": materialization, "source_sha256": source_sha256,
            "coverage_scope": "parameter_ports", "procedures": procedures});
    }
    if projection == Projection::LocalOrigins {
        let procedures = artifact.procedures().iter()
            .filter_map(|row| artifact.procedure_handle(row.id()))
            .map(|handle| json!({"identity": procedure_identity(&handle, &snapshots)}))
            .collect::<Vec<_>>();
        return json!({"outcome": materialization, "source_sha256": source_sha256,
            "coverage_scope": "local_scalar_origins_only", "procedures": procedures});
    }
    let capabilities = artifact.capabilities().iter().map(|(capability, support)| (capability.label(), match support {
        CapabilitySupport::Complete => "complete", CapabilitySupport::Partial => "partial", CapabilitySupport::Unsupported => "unsupported",
    })).collect::<BTreeMap<_, _>>();
    let flow_by_procedure: BTreeMap<_, _> = flow.into_iter().flat_map(|flow| &flow.procedures)
        .map(|row| (row.procedure, row))
        .collect();
    let query_cache = crate::dependency_frontier::query_cache();
    let provider = WorkspaceValueFlowProvider::new(workspace, query_cache.clone());
    let procedures = artifact.procedures().iter()
        .filter(|row| caller.is_none_or(|(caller, _)| row.id() == caller))
        .filter_map(|row| artifact.procedure_handle(row.id()))
        .collect::<Vec<_>>();
    // Queue only calls that the selected projection will visit.
    // With active models the task inventory also consumes dispatch and must
    // keep sharing the original value-flow provider's memoized outcomes.
    let dispatch_pool = (flow.is_some() && caller.is_none()
        && artifact.key().language().language() == Language::Python
        && provider.oracle().active_semantic_models().is_none()).then(|| {
        let pool = provider.oracle().prepare_workspace_dispatch_pool();
        let calls = procedures.iter()
            .filter(|procedure| !crate::dependency_frontier::variable_enabled()
                || !matches!(projection, Projection::Variable(target) if target != procedure.id()))
            .flat_map(|procedure| {
            procedure.semantics().call_sites().iter()
                .filter_map(|call| procedure.call_site_handle(call.id))
        }).collect::<Vec<_>>();
        if std::env::var_os("RQG_GRAPH_PROFILE").is_some() {
            eprintln!("[RQG-PROFILE] flow dispatch prefetch sites={}", calls.len());
        }
        pool.expect_calls(calls.iter());
        pool
    });
    let procedures = procedures.iter()
        .map(|procedure| {
            if matches!(projection, Projection::Variable(target) if target != procedure.id()) {
                return Value::Object(procedure_body_record(procedure, &snapshots));
            }
            procedure_record(
                &provider, dispatch_pool.as_ref(), procedure, budget, cancellation, &snapshots,
                flow_by_procedure.get(&procedure.id()).copied(),
            )
        })
        .collect::<Vec<_>>();
    let contextual = caller.and_then(|(caller, cap)| artifact.procedure_handle(caller)
        .map(|root| contextual_callback_dispatch(&provider, &root, cap, &snapshots, cancellation, budget)));
    crate::dependency_frontier::profile_cache(&query_cache);
    // The existing native renderer supplies the full diagnostic CFG/IR view.
    // Machine consumers use the structured rows above, never parse this text.
    let selection = caller.map_or(SemanticIrSelection::Artifact, |(id, _)| SemanticIrSelection::Procedure(id));
    let diagnostic_ir = if matches!(projection, Projection::Variable(_)) {
        Value::Null
    } else {
        match render_semantic_ir(artifact, selection, SemanticIrLimits::default()) {
            Ok(view) => json!({"text": view.semantic_ir, "truncated": view.truncated}),
            Err(error) => json!({"outcome":"error", "diagnostic":error.to_string()}),
        }
    };
    // 文件 materialization 与子查询分别完成；不能将后续 dispatch/binder
    // 失败或预算拒绝包装成完整、空的语义清单。
    let query_failure = procedures.iter()
        .flat_map(|procedure| procedure["calls"].as_array().into_iter().flatten())
        .flat_map(|call| std::iter::once(&call["dispatch"]).chain(
            call["dispatch"]["candidates"].as_array().into_iter().flatten()
                .map(|candidate| &candidate["call_bindings"])
        ))
        .find_map(|query| query["outcome"].as_str().filter(|outcome| matches!(
            *outcome, "error" | "cancelled" | "exceeded_budget"
        )))
        .or_else(|| procedures.iter().find_map(|procedure| {
            procedure["deferred_task_activations"]["outcome"].as_str()
                .filter(|outcome| *outcome == "error")
        }))
        .or_else(|| contextual.as_ref().and_then(|contextual| contextual["outcome"].as_str())
            .filter(|outcome| matches!(*outcome, "error" | "cancelled" | "exceeded_budget")));
    let query_stopped = SemanticRequest::new(budget, cancellation).stop_observed()
        || cancellation.soft_deadline_passed()
        || procedures.iter().any(|procedure| procedure["deferred_task_activations"]["query_stopped"] == true)
        || contextual.as_ref().is_some_and(|contextual| contextual["query_stopped"] == true);
    json!({"outcome": query_failure.unwrap_or(materialization), "source_sha256": source_sha256,
        "query_stopped": query_stopped,
        "semantic_content_identity": artifact.key().revision().content().to_string(),
        "capabilities": capabilities, "procedures":procedures, "diagnostic_ir": diagnostic_ir,
        "contextual_callback_dispatch": contextual,
        "coverage_scope": if caller.is_some() {
            "selected_caller_candidate_queries_not_global_completion"
        } else if matches!(projection, Projection::Variable(_)) {
            "selected_procedure_flow_and_file_body_returns"
        } else {
            "file_materialization_and_candidate_queries_not_global_completion"
        },
    })
}
