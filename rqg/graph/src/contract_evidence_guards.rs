//! Narrow projection of Python builtin-dict containment guards.
//!
//! This adapter consumes Bifrost's materialized facts and dominance proof. It
//! does not establish producer identity, dict type, value continuity, or path
//! reachability: the caller must establish those independently for this exact
//! artifact before supplying the operand identities below.

use brokk_bifrost_analysis::analyzer::semantic::type_flow::validate_prepared_syntax_source_for_procedure;
use brokk_bifrost_analysis::analyzer::structural::provider::StructuralSyntaxLimitedOutcome;
use brokk_bifrost_analysis::analyzer::{Language, ProjectFile, WorkspaceAnalyzer};
use brokk_bifrost_core::cancellation::CancellationToken;
use brokk_bifrost_flow::analyzer::semantic::cfg_algorithms::{
    CfgAlgorithmBudget, CfgAlgorithmRequest, FeasibleSuccessors, ShortestPath, shortest_path,
};
use brokk_bifrost_flow::analyzer::semantic::{
    ControlEdgeId, ControlEdgeKind, EvidenceCompleteness, GuardPredicate, ProcedureHandle,
    ProgramPointId, ProofStatus, SemanticEffect, SemanticValueKind, SourceMappingKind,
    ValueFlowKind, ValueId,
};
use brokk_bifrost_flow::flow_state::{FlowStateDerivation, FlowSubject, StateEventClass};
use brokk_bifrost_python::structural::python_comparison_shape;
use brokk_bifrost_python::syntax::python_plain_string_literal;

#[derive(Debug)]
pub(crate) struct GuardArmEvidence {
    pub guard: u32,
    pub point: ProgramPointId,
    pub edge: ControlEdgeId,
}

#[derive(Debug)]
pub(crate) enum GuardProjection {
    NotRequired,
    Guarded(GuardArmEvidence),
    Bypass {
        prior_guard: bool,
        has_guard: bool,
        path: ShortestPath<ProgramPointId, ControlEdgeId>,
    },
}

#[derive(Debug)]
pub(crate) struct GuardEvidence {
    pub projection: GuardProjection,
    pub membership_points: Vec<ProgramPointId>,
}

/// Acquisition and native-identity wrapper for a producer-proven dictionary
/// formal. `read_base` is the exact semantic receiver of the field read; the
/// caller still proves that read and sink relationship, and that the producer
/// bound a builtin dictionary to this formal. No type annotation is accepted as
/// evidence of the concrete runtime object.
pub(crate) struct NativeGuardInput<'a> {
    pub workspace: &'a WorkspaceAnalyzer,
    pub file: &'a ProjectFile,
    pub cancellation: &'a CancellationToken,
    pub max_source_bytes: usize,
    pub procedure: &'a ProcedureHandle,
    pub derivation: &'a FlowStateDerivation,
    pub formal: ValueId,
    pub read_base: ValueId,
    pub read_point: ProgramPointId,
    pub sink_point: ProgramPointId,
    pub field: &'a str,
    pub guard_required: bool,
}

pub(crate) fn project_native_guard(
    input: NativeGuardInput<'_>,
    budget: &mut CfgAlgorithmBudget,
) -> Option<GuardEvidence> {
    let semantics = input.procedure.semantics();
    if !matches!(
        semantics.value(input.formal).map(|value| &value.kind),
        Some(SemanticValueKind::Parameter { .. })
    ) {
        return None;
    }
    // A boundary parameter is normally not an Establish event. Do not invent
    // one or treat a later assignment to the parameter as the incoming value.
    let roots = input
        .derivation
        .events
        .iter()
        .filter(|event| {
            event.event_class == StateEventClass::Establish
                && event.point == semantics.entry_point()
                && event.subject
                    == FlowSubject::Binding {
                        value: input.formal,
                    }
                && event.value == input.formal
        })
        .map(|event| event.event)
        .collect::<Vec<_>>();
    let closed_reads = if roots.len() == 1 {
        let closure = input
            .derivation
            .exact_local_value_alias_closure(input.procedure, &roots);
        if closure.proof_open {
            return None;
        }
        closure
            .reads
            .iter()
            .copied()
            .filter(|event| {
                input.derivation.exact_local_alias_read_identity_is_closed(
                    input.procedure,
                    &closure,
                    *event,
                )
            })
            .map(|event| input.derivation.events[event].value)
            .collect::<Vec<_>>()
    } else if roots.is_empty() {
        // Python's exact Parameter flow denotes a lexical load of the formal.
        // An all-procedure absence check is used only with native coverage and
        // the native observation/escape account closed. No source spelling or
        // inferred reaching definition participates in this proof.
        if !input.derivation.result_observations_are_complete(
            input.procedure,
            &[semantics.entry_point()],
            &[input.formal],
        ) || input.derivation.events.iter().any(|event| {
            event.subject
                == FlowSubject::Binding {
                    value: input.formal,
                }
                && matches!(
                    event.event_class,
                    StateEventClass::Establish | StateEventClass::Kill
                )
        }) {
            return None;
        }
        semantics
            .points()
            .iter()
            .flat_map(|point| {
                point.events.iter().filter_map(|event| match event.effect {
                    SemanticEffect::ValueFlow {
                        kind: ValueFlowKind::Parameter,
                        source,
                        target,
                    } if source == input.formal
                        && semantics
                            .evidence_row(event.evidence)
                            .is_some_and(|evidence| {
                                evidence.proof == ProofStatus::Proven
                                    && evidence.completeness == EvidenceCompleteness::Complete
                            }) =>
                    {
                        Some(target)
                    }
                    _ => None,
                })
            })
            .collect::<Vec<_>>()
    } else {
        return None;
    };
    if !closed_reads.contains(&input.read_base) {
        return None;
    }
    // Field usage is independent from a guard requirement. Only inspect CFG
    // guard facts when the validated RQG schema contract marks this field
    // required; otherwise preserve the field-read witness without inventing a
    // missing-guard violation.
    if !input.guard_required {
        return Some(GuardEvidence {
            projection: GuardProjection::NotRequired,
            membership_points: Vec::new(),
        });
    }
    let syntax = input
        .workspace
        .analyzer()
        .structural_fact_providers()
        .into_iter()
        .find(|provider| provider.structural_language() == Language::Python)
        .map(|provider| {
            provider.structural_syntax_limited(
                input.file,
                input.max_source_bytes,
                Some(input.cancellation),
            )
        });
    let Some(StructuralSyntaxLimitedOutcome::Available(syntax)) = syntax else {
        return None;
    };
    let prepared = validate_prepared_syntax_source_for_procedure(
        input.workspace,
        input.procedure,
        input.file,
        syntax.into_inner(),
    )
    .ok()?;
    project_guard(input, &prepared, &closed_reads, budget)
}

fn project_guard(
    input: NativeGuardInput<'_>,
    prepared: &brokk_bifrost_core::analyzer::prepared_syntax::PreparedSyntaxTree,
    verified_operands: &[ValueId],
    budget: &mut CfgAlgorithmBudget,
) -> Option<GuardEvidence> {
    let NativeGuardInput {
        procedure,
        derivation,
        field,
        read_point,
        sink_point,
        cancellation,
        ..
    } = input;
    let semantics = procedure.semantics();
    let source = prepared.source();
    let root = prepared.tree().root_node();
    let mut arms = Vec::new();
    for guard in semantics.guard_facts() {
        if !matches!(guard.predicate, GuardPredicate::Opaque { .. }) {
            continue;
        }
        let Some(subject) = guard.subject.and_then(|id| semantics.value(id)) else {
            continue;
        };
        let Some(mapping) = semantics.source_mapping(subject.source) else {
            continue;
        };
        let Some(guard_mapping) = semantics.source_mapping(guard.source) else {
            continue;
        };
        if mapping.kind != SourceMappingKind::Exact
            || guard_mapping.kind != SourceMappingKind::Exact
        {
            continue;
        }
        let span = mapping.locator.anchor().span();
        let start = span.start_byte() as usize;
        let end = span.end_byte() as usize;
        let Some(node) = root.named_descendant_for_byte_range(start, end) else {
            continue;
        };
        if node.kind() != "comparison_operator"
            || node.has_error()
            || node.start_byte() != start
            || node.end_byte() != end
        {
            continue;
        }
        let shape = python_comparison_shape(node);
        let (Some(left), Some(right), Some(operator)) = (shape.left, shape.right, shape.operator)
        else {
            continue;
        };
        if shape.operator_count != 1
            || shape.operand_count != 2
            || python_plain_string_literal(left, source) != Some(field)
        {
            continue;
        }
        let operator_span = guard_mapping.locator.anchor().span();
        if operator.start_byte() != operator_span.start_byte() as usize
            || operator.end_byte() != operator_span.end_byte() as usize
        {
            continue;
        }
        let edge = match operator.kind() {
            "in" => guard.true_edge,
            "not in" => guard.false_edge,
            _ => None,
        };
        let Some(edge) = edge else { continue };
        // The key operand must also be represented by one exact semantic
        // value, not merely by text in a syntactic comparison.
        let key_values = semantics
            .values()
            .iter()
            .filter(|value| {
                semantics
                    .source_mapping(value.source)
                    .is_some_and(|mapping| {
                        let span = mapping.locator.anchor().span();
                        mapping.kind == SourceMappingKind::Exact
                            && span.start_byte() as usize == left.start_byte()
                            && span.end_byte() as usize == left.end_byte()
                    })
            })
            .count();
        if key_values != 1 {
            continue;
        }
        // A source range may have multiple semantic values. Require one exact
        // match and independent native proof of that particular identity.
        let mut operands = semantics.values().iter().filter(|value| {
            semantics
                .source_mapping(value.source)
                .is_some_and(|mapping| {
                    let span = mapping.locator.anchor().span();
                    mapping.kind == SourceMappingKind::Exact
                        && span.start_byte() as usize == right.start_byte()
                        && span.end_byte() as usize == right.end_byte()
                })
        });
        let Some(operand) = operands.next() else {
            continue;
        };
        if operands.next().is_some() || !verified_operands.contains(&operand.id) {
            continue;
        }
        arms.push(GuardArmEvidence {
            guard: guard.id.get(),
            point: guard.point,
            edge,
        });
    }
    let membership_points = arms.iter().map(|arm| arm.point).collect();
    for arm in &arms {
        let handle = procedure.control_edge_handle(arm.edge)?;
        if derivation
            .any_guard_arm_dominates_targets(procedure, &[handle], &[read_point, sink_point])
            .is_some_and(|answer| answer.as_ref() == [true, true])
        {
            return Some(GuardEvidence {
                projection: GuardProjection::Guarded(GuardArmEvidence {
                    guard: arm.guard,
                    point: arm.point,
                    edge: arm.edge,
                }),
                membership_points,
            });
        }
    }

    if !derivation.result_occurrence_control_is_complete(procedure) {
        return None;
    }
    // Seek one ordinary-control path to the read that crosses none of the
    // exact field-presence arms. Exceptional exits cannot witness a read on
    // the ordinary path, even when their own destinations are retained.
    let ordinary = semantics
        .points()
        .iter()
        .flat_map(|point| {
            semantics
                .successor_edges(point.id)
                .filter_map(|(id, edge)| {
                    matches!(
                        edge.kind,
                        ControlEdgeKind::Exceptional
                            | ControlEdgeKind::AsyncExceptional
                            | ControlEdgeKind::Cleanup
                    )
                    .then_some(id)
                })
        })
        .collect::<Vec<_>>();
    let without_guards = FeasibleSuccessors::new(
        semantics,
        ordinary
            .iter()
            .copied()
            .chain(arms.iter().map(|arm| arm.edge)),
    );
    // 同一次 Guard/字段查询共享拒绝账本，不能在每个观察点重置预算。
    let mut request = CfgAlgorithmRequest::new(budget, cancellation);
    let path = shortest_path(
        &without_guards,
        semantics.entry_point(),
        read_point,
        &mut request,
    )
    .ok()??;

    let ordinary = FeasibleSuccessors::new(semantics, ordinary);
    let mut prior_guard = false;
    for arm in &arms {
        let edge = semantics.control_edge(arm.edge)?;
        prior_guard = shortest_path(
            &ordinary,
            semantics.entry_point(),
            edge.source_point,
            &mut request,
        )
        .ok()?
        .is_some()
            && shortest_path(&ordinary, edge.target_point, read_point, &mut request)
                .ok()?
                .is_some();
        if prior_guard {
            break;
        }
    }
    Some(GuardEvidence {
        projection: GuardProjection::Bypass {
            prior_guard,
            has_guard: !arms.is_empty(),
            path,
        },
        membership_points,
    })
}
