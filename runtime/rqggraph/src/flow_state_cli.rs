use std::collections::BTreeSet;
use std::error::Error;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::path::{Component, Path, PathBuf};
use std::sync::Arc;

use brokk_bifrost_core::analyzer::project::Project;
use brokk_bifrost_core::cancellation::CancellationToken;
use brokk_bifrost_flow::analyzer::semantic::ir::AllocationKind;
use brokk_bifrost_flow::analyzer::semantic::{
    EvidenceCompleteness, ProcedureHandle, ProofStatus, SemanticBudget, SemanticRequest,
    SemanticValueKind, SemanticWork, SourceMappingKind, ValueId,
};
use brokk_bifrost_flow::flow_state::{
    FlowRelation, FlowStateAxis, FlowStateDerivation, FlowStateRequest, FlowSubject,
    FlowSubjectKind, StateEventClass, flow_state_for_materialized_artifact, flow_state_for_materialized_procedure,
};
use rqg_graph::provenance::{ProviderRun, QueryBudget, QueryTermination};
use rqg_graph::{AnalyzerConfig, FactsAdapter, FilesystemProject};
use serde_json::{Value, json};

use crate::{
    open_workspace_with_language_scope, provider_panic_diagnostics, source_range,
    source_snapshot_for_query, source_span_record,
};

pub(crate) struct Arguments {
    pub repository: PathBuf,
    pub file: PathBuf,
    pub python_only: bool,
}

pub(crate) fn validate_relative_path(path: &Path) -> Result<(), Box<dyn Error>> {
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

fn property_axes(derivation: &FlowStateDerivation) -> Value {
    json!({
        "property_events": derivation.completeness.covers(FlowStateAxis::PropertyEvents),
        "property_reaching_relation": derivation.completeness.covers(FlowStateAxis::PropertyReachingRelation),
        "property_dominance_relation": derivation.completeness.covers(FlowStateAxis::PropertyDominanceRelation),
        "same_evaluation_relation": derivation.completeness.covers(FlowStateAxis::SameEvaluationRelation),
    })
}

fn property_status(derivation: &FlowStateDerivation) -> &'static str {
    let axes = [
        FlowStateAxis::PropertyEvents,
        FlowStateAxis::PropertyReachingRelation,
        FlowStateAxis::PropertyDominanceRelation,
    ];
    if axes
        .iter()
        .all(|axis| derivation.completeness.covers(*axis))
    {
        "complete"
    } else if derivation.completeness.reasons().iter().any(|reason| {
        matches!(
            reason,
            brokk_bifrost_flow::flow_state::FlowStateIncompleteReason::AxisUnsupported(
                FlowStateAxis::PropertyEvents
            )
        )
    }) {
        "unsupported"
    } else {
        "partial"
    }
}

fn property_path_proof_records(
    derivation: &FlowStateDerivation,
    source_hashes: &std::collections::BTreeMap<String, String>,
) -> Vec<Value> {
    derivation
        .relations
        .iter()
        .filter_map(|relation| {
            if !matches!(relation.relation, FlowRelation::Reaching | FlowRelation::Dominates) {
                return None;
            }
            let source = derivation
                .events
                .get(relation.source_event)
                .expect("flow relation source event belongs to its derivation");
            let target = derivation
                .events
                .get(relation.target_event)
                .expect("flow relation target event belongs to its derivation");
            let (
                FlowSubject::Property {
                    base: source_base,
                    member: source_member,
                },
                FlowSubject::Property {
                    base: target_base,
                    member: target_member,
                },
            ) = (&source.subject, &target.subject)
            else {
                return None;
            };

            let axis = relation.relation.axis_for_subject(FlowSubjectKind::Property);
            let axis_complete = derivation.completeness.covers(axis);
            let relation_certainty = relation.certainty.label();
            let (proof_basis, claim) = match relation.relation {
                FlowRelation::Reaching => (
                    "bifrost_structured_property_reaching",
                    "the source store can reach the target read for the same structured property location",
                ),
                FlowRelation::Dominates => (
                    "bifrost_cfg_dominance",
                    "the source event point dominates the target read point in the retained control-flow graph",
                ),
                FlowRelation::SameEvaluation => return None,
            };
            let proof_status = if relation_certainty == "exact" && axis_complete {
                "complete_exact"
            } else if relation_certainty == "exact" {
                "exact_open_coverage"
            } else {
                "candidate"
            };
            let claim_level = match relation.relation {
                FlowRelation::Reaching if relation_certainty == "exact" && axis_complete => {
                    "exact_reaching"
                }
                FlowRelation::Reaching => "candidate_reaching",
                FlowRelation::Dominates if relation_certainty == "exact" && axis_complete => {
                    "must_dominate"
                }
                FlowRelation::Dominates if relation_certainty == "exact" => {
                    "retained_cfg_dominance"
                }
                FlowRelation::Dominates => "candidate_dominance",
                FlowRelation::SameEvaluation => return None,
            };
            let path_scope = if axis_complete {
                "axis_complete"
            } else {
                "retained_cfg_only"
            };
            let blocking_reasons = derivation
                .completeness
                .reasons()
                .iter()
                .filter(|reason| reason.blocks(axis))
                .map(|reason| format!("{reason:?}"))
                .collect::<Vec<_>>();
            let source_path = source.site.file.rel_path().to_string_lossy().into_owned();
            let target_path = target.site.file.rel_path().to_string_lossy().into_owned();

            Some(json!({
                "relation": relation.relation.label(),
                "certainty": relation_certainty,
                "claim_level": claim_level,
                "proof_status": proof_status,
                "proof_basis": proof_basis,
                "path_representation": "native_relation_certificate",
                "claim": claim,
                "axis": axis.label(),
                "axis_complete": axis_complete,
                "path_scope": path_scope,
                "source_event": {
                    "event": source.event,
                    "event_class": source.event_class.label(),
                    "point_id": source.point_id,
                    "source_path": source_path,
                    "source_sha256": source_hashes[&source_path],
                    "source_range": source_range(&source.site.range),
                    "ast_id": source.site.ast_id,
                },
                "target_event": {
                    "event": target.event,
                    "event_class": target.event_class.label(),
                    "point_id": target.point_id,
                    "source_path": target_path,
                    "source_sha256": source_hashes[&target_path],
                    "source_range": source_range(&target.site.range),
                    "ast_id": target.site.ast_id,
                },
                "property": {
                    "source_member": source_member,
                    "target_member": target_member,
                    "source_presentation_base_value_id": source_base.get(),
                    "target_presentation_base_value_id": target_base.get(),
                    "identity_basis": "bifrost_structured_property_location",
                },
                "generation": relation.generation,
                "blocking_reasons": blocking_reasons,
            }))
        })
        .collect()
}

fn binding_value_source(procedure: &ProcedureHandle, id: brokk_bifrost_flow::analyzer::semantic::ValueId) -> Option<Value> {
    let semantics = procedure.semantics();
    let value = semantics.value(id)?;
    let source = semantics.source_mapping(value.source)?;
    Some(json!({
        "source_path": source.locator.path().as_str(),
        "source_range": source_span_record(source.locator.anchor().span()),
        "source_mapping_id": value.source.get(),
        "evidence_id": value.evidence.get(),
    }))
}

/// 将已有 ValueFlow 精确别名闭包的读取身份投影为标量来源；不重建传播图。
fn scalar_value_origins(
    derivation: &FlowStateDerivation,
    procedure: &ProcedureHandle,
    source_hashes: &std::collections::BTreeMap<String, String>,
) -> Vec<Value> {
    if procedure.artifact().key().language().language()
        != brokk_bifrost_core::analyzer::model::Language::Python {
        return Vec::new();
    }
    let semantics = procedure.semantics();
    let result_values = semantics.call_sites().iter()
        .flat_map(|call| call.normal_result_values()).collect::<BTreeSet<_>>();
    let exact_source = |id: ValueId| {
        let value = semantics.value(id)?;
        let evidence = semantics.evidence_row(value.evidence)?;
        let mapping = semantics.source_mapping(value.source)?;
        if evidence.proof != ProofStatus::Proven
            || evidence.completeness != EvidenceCompleteness::Complete
            || mapping.kind != SourceMappingKind::Exact {
            return None;
        }
        let path = mapping.locator.path().as_str();
        let digest = source_hashes.get(path)?;
        Some(json!({"source_path": path, "source_sha256": digest,
            "source_range": source_span_record(mapping.locator.anchor().span()),
            "value_id": id.get(), "kind": value.kind.label()}))
    };
    // 一次联合求解。根仅为确切常量或调用正常结果；普通读取/复制不是新根。
    let roots = derivation.events.iter().filter(|event| {
        event.event_class == StateEventClass::Establish
            && matches!(&event.subject, FlowSubject::Binding { value }
                if semantics.value(*value).is_some_and(|row| row.kind == SemanticValueKind::Local))
            && semantics.value(event.value).is_some_and(|row|
                row.kind.is_constant() || result_values.contains(&event.value))
            && exact_source(event.value).is_some()
    }).map(|event| event.event).collect::<Vec<_>>();
    if roots.is_empty() { return Vec::new(); }
    let closure = derivation.exact_local_value_alias_closure(procedure, &roots);
    if closure.proof_open { return Vec::new(); }
    let root_ids = roots.into_iter().collect::<BTreeSet<_>>();
    let mut reads = closure.reads.iter().copied().collect::<Vec<_>>();
    reads.sort_unstable();
    reads.into_iter().filter_map(|read| {
        let witness = derivation.exact_local_alias_read_identity_witness(procedure, &closure, read)?;
        let root = *witness.first()?;
        if !root_ids.contains(&root) { return None; }
        let origin = derivation.events.get(root)?;
        let target = derivation.events.get(read)?;
        let path = target.site.file.rel_path().to_string_lossy().into_owned();
        Some(json!({"read_event": read, "origin_event": root,
            "source_path": path, "source_sha256": source_hashes.get(&path)?,
            "source_range": source_range(&target.site.range),
            "origin": exact_source(origin.value)?, "witness_events": witness,
            "proof": "NATIVE_EXACT_LOCAL_VALUE_IDENTITY"}))
    }).collect()
}

fn procedure_record(
    derivation: &FlowStateDerivation,
    procedure: &ProcedureHandle,
    procedure_index: usize,
    source_hashes: &std::collections::BTreeMap<String, String>,
) -> Value {
    let mut property_event_ids = BTreeSet::new();
    let events = derivation
        .events
        .iter()
        .filter_map(|event| {
            let FlowSubject::Property { base, member } = &event.subject else {
                return None;
            };
            property_event_ids.insert(event.event);
            let source_path = event.site.file.rel_path().to_string_lossy().into_owned();
            Some(json!({
                "event": event.event,
                "event_class": event.event_class.label(),
                "base_value_id": base.get(),
                "member": member,
                "value_id": event.value.get(),
                "point_id": event.point_id,
                "source_path": source_path,
                "source_sha256": source_hashes[&source_path],
                "source_range": source_range(&event.site.range),
                "ast_id": event.site.ast_id,
                "read_cause": event.read_cause.map(|cause| cause.label()),
                "generation": event.generation,
            }))
        })
        .collect::<Vec<_>>();
    let semantics = procedure.semantics();
    let object_identities = semantics
        .allocations()
        .iter()
        .filter(|allocation| matches!(allocation.kind, AllocationKind::Object))
        .map(|allocation| {
            // An allocation result is connected to a local object only when
            // the same native ValueId is established into a local binding.
            // No source spelling or variable-name heuristic participates.
            let root_establishments = derivation
                .events
                .iter()
                .filter(|event| {
                    event.event_class.label() == "establish"
                        && event.value == allocation.result
                        && matches!(
                            &event.subject,
                            FlowSubject::Binding { value }
                                if semantics.value(*value).is_some_and(|row| {
                                    row.kind == SemanticValueKind::Local
                                })
                        )
                })
                .map(|event| event.event)
                .collect::<Vec<_>>();
            let closure =
                derivation.exact_local_value_alias_closure(procedure, &root_establishments);
            let mut establishment_ids = closure.establishments.iter().copied().collect::<Vec<_>>();
            establishment_ids.sort_unstable();
            let aliases = establishment_ids
                .iter()
                .filter_map(|event_id| {
                    let event = derivation.events.get(*event_id)?;
                    let FlowSubject::Binding { value } = event.subject else {
                        return None;
                    };
                    let source_path = event.site.file.rel_path().to_string_lossy().into_owned();
                    Some(json!({
                        "event": event.event,
                        "value_id": value.get(),
                        "assigned_value_id": event.value.get(),
                        "source_path": source_path,
                        "source_sha256": source_hashes[&source_path],
                        "source_range": source_range(&event.site.range),
                    }))
                })
                .collect::<Vec<_>>();
            let alias_value_ids = closure
                .establishments
                .iter()
                .filter_map(
                    |event_id| match &derivation.events.get(*event_id)?.subject {
                        FlowSubject::Binding { value } => Some(*value),
                        FlowSubject::Property { .. } => None,
                    },
                )
                .collect::<std::collections::HashSet<_>>();
            let property_uses = derivation
                .events
                .iter()
                .filter_map(|event| {
                    let FlowSubject::Property { base, member } = &event.subject else {
                        return None;
                    };
                    alias_value_ids.contains(base).then(|| {
                        let source_path = event.site.file.rel_path().to_string_lossy().into_owned();
                        json!({
                            "event": event.event,
                            "event_class": event.event_class.label(),
                            "base_value_id": base.get(),
                            "member": member,
                            "source_path": source_path,
                            "source_sha256": source_hashes[&source_path],
                            "source_range": source_range(&event.site.range),
                        })
                    })
                })
                .collect::<Vec<_>>();
            let mut read_event_ids = closure.reads.iter().copied().collect::<Vec<_>>();
            read_event_ids.sort_unstable();
            let read_witnesses = read_event_ids
                .iter()
                .map(|read_event| {
                    let witness = derivation.exact_local_alias_read_identity_witness(
                        procedure,
                        &closure,
                        *read_event,
                    );
                    json!({
                        "read_event": read_event,
                        "identity_closed": witness.is_some(),
                        "witness_events": witness.unwrap_or_default(),
                    })
                })
                .collect::<Vec<_>>();
            let mut uncertain_reads = closure.uncertain_reads.iter().copied().collect::<Vec<_>>();
            uncertain_reads.sort_unstable();
            let mut uncertain_transfers = closure
                .uncertain_transfers
                .iter()
                .copied()
                .collect::<Vec<_>>();
            uncertain_transfers.sort_unstable();
            let mut unclosed_transfers = closure
                .unclosed_transfers
                .iter()
                .copied()
                .collect::<Vec<_>>();
            unclosed_transfers.sort_unstable();
            let allocation_mapping = semantics.source_mapping(allocation.source);
            let (source_path, source_sha256, allocation_range) =
                if let Some(mapping) = allocation_mapping {
                    let path = mapping
                        .locator
                        .path()
                        .as_path()
                        .to_string_lossy()
                        .into_owned();
                    let range = source_span_record(mapping.locator.anchor().span());
                    let hash = source_hashes[&path].clone();
                    (Some(path), Some(hash), Some(range))
                } else {
                    (None, None, None)
                };
            let proof_open = closure.proof_open || root_establishments.is_empty();
            let identity_status = if proof_open {
                "unknown"
            } else if !uncertain_reads.is_empty()
                || !uncertain_transfers.is_empty()
                || !unclosed_transfers.is_empty()
            {
                "partial"
            } else {
                "proven"
            };
            json!({
                "allocation_id": allocation.id.get(),
                "allocation_kind": allocation.kind.label(),
                "result_value_id": allocation.result.get(),
                "identity_status": identity_status,
                "source_path": source_path,
                "source_sha256": source_sha256,
                "source_range": allocation_range,
                "root_establishments": root_establishments,
                "establishment_events": establishment_ids,
                "aliases": aliases,
                "property_uses": property_uses,
                "read_identity_witnesses": read_witnesses,
                "uncertain_reads": uncertain_reads,
                "uncertain_transfers": uncertain_transfers,
                "unclosed_transfers": unclosed_transfers,
                "proof_open": proof_open,
            })
        })
        .collect::<Vec<_>>();
    let relations = derivation
        .relations
        .iter()
        .filter(|relation| {
            property_event_ids.contains(&relation.source_event)
                && property_event_ids.contains(&relation.target_event)
        })
        .map(|relation| {
            json!({
                "relation": relation.relation.label(),
                "certainty": relation.certainty.label(),
                "source_event": relation.source_event,
                "target_event": relation.target_event,
                "generation": relation.generation,
            })
        })
        .collect::<Vec<_>>();
    let property_path_proofs = property_path_proof_records(derivation, source_hashes);
    let incomplete_reasons = derivation
        .completeness
        .reasons()
        .iter()
        .map(|reason| format!("{reason:?}"))
        .collect::<Vec<_>>();
    let mut record = json!({
        "procedure_index": procedure_index,
        "procedure_id": derivation.procedure.get(),
        "procedure_wire_id": brokk_bifrost_flow::flow_state::procedure_wire_id(procedure),
        "generation": derivation.generation,
        "status": property_status(derivation),
        "axes": property_axes(derivation),
        "property_events": events,
        "property_relations": relations,
        "property_path_proofs": property_path_proofs,
        "object_identities": object_identities,
        "incomplete_reasons": incomplete_reasons,
    });
    let mut binding_event_ids = BTreeSet::new();
    let binding_events = derivation
        .events
        .iter()
        .filter_map(|event| {
            let FlowSubject::Binding { value } = &event.subject else {
                return None;
            };
            binding_event_ids.insert(event.event);
            let path = event.site.file.rel_path().to_string_lossy().into_owned();
            Some(json!({
                "event": event.event, "event_class": event.event_class.label(),
                "binding_value_id": value.get(), "value_id": event.value.get(),
                "point_id": event.point_id, "source_path": path,
                "source_sha256": source_hashes.get(&path),
                "source_range": source_range(&event.site.range), "ast_id": event.site.ast_id,
                "read_cause": event.read_cause.map(|cause| cause.label()),
                "generation": event.generation,
                "value_source": binding_value_source(procedure, event.value),
            }))
        })
        .collect::<Vec<_>>();
    let binding_relations = derivation.relations.iter().filter(|relation| {
        binding_event_ids.contains(&relation.source_event)
            && binding_event_ids.contains(&relation.target_event)
    }).map(|relation| {
        let axis = relation.relation.axis_for_subject(FlowSubjectKind::Binding);
        json!({"relation": relation.relation.label(), "certainty": relation.certainty.label(),
            "source_event": relation.source_event, "target_event": relation.target_event,
            "generation": relation.generation, "axis": axis.label(),
            "axis_complete": derivation.completeness.covers(axis)})
    }).collect::<Vec<_>>();
    record["binding_axes"] = json!({
        "binding_events": derivation.completeness.covers(FlowStateAxis::BindingEvents),
        "reaching_relation": derivation.completeness.covers(FlowStateAxis::ReachingRelation),
        "dominance_relation": derivation.completeness.covers(FlowStateAxis::DominanceRelation),
        "same_evaluation_relation": derivation.completeness.covers(FlowStateAxis::SameEvaluationRelation),
    });
    record["binding_events"] = json!(binding_events);
    let semantics = procedure.semantics();
    record["binding_declarations"] = json!(semantics
        .values()
        .iter()
        .filter_map(|value| {
            let (kind, name) = match &value.kind {
                SemanticValueKind::Local => ("local", None),
                SemanticValueKind::Parameter { name, .. } => ("parameter", name.as_deref()),
                SemanticValueKind::Receiver { .. } => ("receiver", None),
                _ => return None,
            };
            Some(json!({
                "binding_value_id": value.id.get(),
                "kind": kind,
                "name": name,
                "source": binding_value_source(procedure, value.id),
            }))
        })
        .collect::<Vec<_>>());
    record["incoming_parameters"] = json!(semantics
        .values()
        .iter()
        .filter_map(|value| {
            let brokk_bifrost_analysis::analyzer::semantic::SemanticValueKind::Parameter {
                ordinal, name, ..
            } = &value.kind else { return None; };
            let reads = crate::contract_evidence_closure::exact_incoming_reads(
                procedure, derivation, value.id,
            );
            Some(json!({
                "ordinal": ordinal,
                "name": name,
                "value_id": value.id.get(),
                "source": binding_value_source(procedure, value.id),
                "exact_read_values": reads.iter().map(|read| read.get()).collect::<Vec<_>>(),
            }))
        })
        .collect::<Vec<_>>());
    record["binding_relations"] = json!(binding_relations);
    record["scalar_value_origins"] =
        json!(scalar_value_origins(derivation, procedure, source_hashes));
    record
}

pub(crate) fn document(arguments: Arguments, local_origins: bool, parameter_ports: bool, target_id: Option<&str>, parameter_read_at: Option<(usize, usize)>) -> Result<Value, Box<dyn Error>> {
    let mut results = run_files(arguments.repository, vec![arguments.file], arguments.python_only, local_origins, parameter_ports, target_id, parameter_read_at)?;
    Ok(results.remove(0))
}

/// Evaluate independent files against one verified session workspace.
pub(crate) fn batch(repository: PathBuf, paths: Vec<PathBuf>, local_origins: bool) -> Result<Value, Box<dyn Error>> {
    if paths.is_empty() || paths.len() > 32 {
        return Err("flow-state batch requires 1..32 files".into());
    }
    let results = run_files(repository, paths, true, local_origins, false, None, None)?;
    let model = &results[0]["provider_run"]["semantic_model_sha256"];
    if results.iter().any(|r| &r["provider_run"]["semantic_model_sha256"] != model)
        || !provider_panic_diagnostics().is_empty() {
        return Err("flow-state batch lost provider consistency".into());
    }
    let mut reply = json!({"schema":"rqg.graph.flow_batch.v1","provider_run":{"semantic_model_sha256":model}});
    reply["items"] = Value::Array(results);
    Ok(reply)
}

fn run_files(repository: PathBuf, paths: Vec<PathBuf>, python_only: bool, local_origins: bool, parameter_ports: bool, target_id: Option<&str>, parameter_read_at: Option<(usize, usize)>) -> Result<Vec<Value>, Box<dyn Error>> {
    for path in &paths { validate_relative_path(path)?; }
    let project = FilesystemProject::new(repository)?;
    let (files, omissions) = project.all_files_with_omissions()?;
    let store = crate::query_store(project.root());
    let project: Arc<dyn Project> = Arc::new(project);
    let workspace = open_workspace_with_language_scope(
        Arc::clone(&project),
        AnalyzerConfig::default(),
        python_only,
    )?;
    let source_snapshot = source_snapshot_for_query(project.as_ref())?;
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

    let source_hashes = source_snapshot
        .files
        .iter()
        .map(|file| (file.path.clone(), file.sha256.clone()))
        .collect::<std::collections::BTreeMap<_, _>>();
    let evaluate = |path: &Path| -> Result<Value, Box<dyn Error>> {
        let file = files.iter().find(|file| file.rel_path() == path)
            .ok_or_else(|| format!("source file not found in workspace: {}", path.display()))?;
        if python_only && file.language() != brokk_bifrost_core::analyzer::model::Language::Python {
            return Err("Python analysis scope requires a Python source file".into());
        }
        let analyzer = workspace.analyzer();
        let adapter = FactsAdapter::new(analyzer);
        let cancellation = CancellationToken::default();
        let flow_state = catch_unwind(AssertUnwindSafe(|| {
            let mut semantic_budget =
                SemanticBudget::new(SemanticWork::default_limits()).expect("valid semantic budget");
            let outcome = workspace.materialize_program_semantics(
                file,
                &mut SemanticRequest::new(&mut semantic_budget, &cancellation),
            )?;
            // Keep this exact artifact allocation alive: ProcedureHandle equality
            // and FlowStateDerivation deliberately reject same-key rematerialized
            // artifacts. The alias proof must use the handle minted by this very
            // outcome, not a second lookup by durable procedure ID.
            let materialization = outcome.label();
            let artifact = outcome.available_value().cloned();
            let mut request = FlowStateRequest::new(&cancellation);
            if local_origins {
                request = request.for_local_origins();
            }
            let selected = if let Some(target_id) = target_id {
                let artifact = artifact.as_ref().ok_or("variable flow has no semantic artifact")?;
                let declarations = adapter.declarations(file);
                let mut matches = declarations.iter().filter(|unit| {
                    matches!(unit.kind().identity_label(), "function" | "method")
                        && unit.declaration_id().to_string() == target_id
                });
                let (Some(target), None) = (matches.next(), matches.next()) else {
                    return Err("variable flow could not resolve a unique declaration".into());
                };
                Some(crate::contract_evidence_cli::procedure_for_declaration(analyzer, artifact, target)
                    .ok_or("variable flow could not resolve a unique procedure")?)
            } else {
                None
            };
            // The binding read inventory is built from the same immutable IR
            // before applying its control mask. Property Flow adds property
            // events and kills, never additional ordinary binding reads.
            let probe = selected.as_ref().zip(parameter_read_at).and_then(|(procedure, span)| {
                if procedure.semantics().properties().is_async || !procedure.semantics().captures().is_empty() {
                    return None;
                }
                let mut local = FlowStateRequest::new(&cancellation).for_local_origins();
                let state = flow_state_for_materialized_procedure(&workspace, file, outcome.clone(), procedure, &mut local);
                let [row] = state.procedures.as_slice() else { return None };
                if crate::native_semantics_cli::flow_query_termination(&state, &cancellation).is_some() {
                    return None;
                }
                let mut bindings = row.events.iter().filter_map(|event| {
                    (event.event_class == StateEventClass::Read
                        && &event.site.file == file
                        && (event.site.range.start_byte, event.site.range.end_byte) == span)
                        .then_some(&event.subject)
                }).filter_map(|subject| match subject {
                    FlowSubject::Binding { value } => Some(*value),
                    _ => None,
                });
                let (Some(binding), None) = (bindings.next(), bindings.next()) else { return None };
                procedure.semantics().value(binding)
                    .is_some_and(|value| value.kind == SemanticValueKind::Local)
                    .then_some(state)
            });
            let used_read_probe = probe.is_some();
            let state = probe.unwrap_or_else(|| match &selected {
                Some(procedure) => flow_state_for_materialized_procedure(&workspace, file, outcome, procedure, &mut request),
                None => flow_state_for_materialized_artifact(&workspace, file, outcome, &mut request),
            });
            Ok::<_, Box<dyn Error>>((state, artifact, materialization, selected.map(|procedure| procedure.id()), used_read_probe))
        }));

        let analyzed = analyzer.is_analyzed(file);
        let parse_completeness = if analyzed {
            adapter.parse_completeness(file).label()
        } else {
            "unsupported"
        };
        let mut native_semantics = json!({"outcome": "unavailable"});
        let execution_failure;
        let mut read_probe_used = false;
        let (procedures, mut status, mut diagnostics) = match flow_state {
            Ok(Ok((flow_state, artifact, materialization, selected, used_read_probe))) => {
                read_probe_used = used_read_probe;
                execution_failure = crate::native_semantics_cli::flow_query_termination(&flow_state, &cancellation);
                native_semantics = catch_unwind(AssertUnwindSafe(|| {
                    use crate::native_semantics_cli::Projection;
                    let projection = if parameter_ports {
                        Projection::ParameterPorts
                    } else if local_origins {
                        Projection::LocalOrigins
                    } else if let Some(procedure) = selected {
                        Projection::Variable(procedure)
                    } else {
                        Projection::Full
                    };
                    crate::native_semantics_cli::inventory(
                        &workspace, artifact.as_ref(), materialization, &flow_state,
                        &source_hashes, &cancellation, projection,
                    )
                })).unwrap_or_else(|_| json!({"outcome": "error", "diagnostic": "native semantic provider panicked"}));
                if artifact.is_none() {
                    // 无值 Unknown/Unsupported 仍属于本次固定文件；这里只
                    // 附来源身份，不为任何 witness 补造 artifact 匹配。
                    native_semantics["source_sha256"] = json!(source_hashes
                        .get(path.to_string_lossy().as_ref()));
                }
                let procedures = flow_state
                    .procedures
                    .iter()
                    .enumerate()
                    .map(|(index, derivation)| {
                        let procedure = artifact
                            .as_ref()
                            .and_then(|artifact| artifact.procedure_handle(derivation.procedure))
                            .expect("flow derivation retains its exact semantic artifact");
                        procedure_record(
                            derivation,
                            &procedure,
                            index,
                            &source_hashes,
                        )
                    })
                    .collect::<Vec<_>>();
                let statuses = procedures
                    .iter()
                    .map(|procedure| procedure["status"].as_str().expect("status string"))
                    .collect::<BTreeSet<_>>();
                let object_identity_statuses = procedures
                    .iter()
                    .flat_map(|procedure| {
                        procedure["object_identities"]
                            .as_array()
                            .expect("object identities array")
                    })
                    .map(|identity| {
                        identity["identity_status"]
                            .as_str()
                            .expect("identity status")
                    })
                    .collect::<BTreeSet<_>>();
                let status = if !analyzed {
                    "unsupported"
                } else if procedures.is_empty()
                    || statuses.contains("partial")
                    || statuses.contains("unsupported")
                    || object_identity_statuses.contains("partial")
                    || object_identity_statuses.contains("unknown")
                {
                    "partial"
                } else {
                    "complete"
                };
                let diagnostics = flow_state
                    .completeness
                    .reasons()
                    .iter()
                    .map(|reason| format!("{reason:?}"))
                    .collect::<Vec<_>>();
                (procedures, status, diagnostics)
            }
            Ok(Err(error)) => {
                execution_failure = Some(QueryTermination::Failed(error.to_string()));
                (Vec::new(), "failed", vec![format!("Bifrost semantic materialization failed: {error}")])
            }
            Err(_) => {
                execution_failure = Some(QueryTermination::Failed("native flow-state provider panicked".to_owned()));
                (Vec::new(), "failed", vec!["Bifrost flow-state provider panicked; no property proof is claimed.".to_owned()])
            }
        };
        let provider_panics = provider_panic_diagnostics();
        if !provider_panics.is_empty() {
            status = "partial";
            diagnostics.extend(provider_panics.iter().cloned());
        }
        let native_failure = crate::native_semantics_cli::query_failure(&native_semantics);
        let termination = if !provider_panics.is_empty() {
            QueryTermination::Failed("native flow-state provider panicked".to_owned())
        } else if let Some(failure) = execution_failure {
            diagnostics.push(format!("native flow query failed: {failure:?}"));
            failure
        } else if let Some(failure) = native_failure {
            diagnostics.push(format!("native semantic subquery failed: {failure:?}"));
            failure
        } else if status == "complete" {
            QueryTermination::Complete
        } else {
            QueryTermination::Partial(format!("flow_state_{status}"))
        };
        status = match &termination {
            QueryTermination::Failed(_) => "failed",
            QueryTermination::Cancelled => "cancelled",
            QueryTermination::BudgetExhausted(_) => "budget_exhausted",
            QueryTermination::Partial(_) | QueryTermination::Complete => status,
        };
        let file_path = path.to_string_lossy();
        let query_scope = if parameter_ports {
            format!("flow-state:parameter-ports:file:{file_path}")
        } else if local_origins {
            format!("flow-state:local-origins:file:{file_path}:language:python")
        } else if python_only {
            format!("flow-state:file:{file_path}:language:python")
        } else {
            format!("flow-state:file:{file_path}")
        };
        let query_scope = match target_id {
            Some(id) => format!("{query_scope}:target:{id}"),
            None => query_scope,
        };
        let query_scope = match parameter_read_at {
            Some((start, end)) => format!("{query_scope}:read:{start}:{end}"),
            None => query_scope,
        };
        let provider_run = ProviderRun::capture(
            project.as_ref(),
            &AnalyzerConfig::default(),
            store.clone(),
            query_scope,
            QueryBudget::default(),
            termination,
            None,
            None,
        ).with_semantic_models(&workspace);
        let property_events = procedures
            .iter()
            .map(|procedure| {
                procedure["property_events"]
                    .as_array()
                    .expect("events array")
                    .len()
            })
            .sum::<usize>();
        let property_relations = procedures
            .iter()
            .map(|procedure| {
                procedure["property_relations"]
                    .as_array()
                    .expect("relations array")
                    .len()
            })
            .sum::<usize>();
        let property_path_proofs = procedures
            .iter()
            .map(|procedure| {
                procedure["property_path_proofs"]
                    .as_array()
                    .expect("property path proofs array")
                    .len()
            })
            .sum::<usize>();
        let object_allocations = procedures
            .iter()
            .map(|procedure| {
                procedure["object_identities"]
                    .as_array()
                    .expect("object identities array")
                    .len()
            })
            .sum::<usize>();
        let object_aliases = procedures
            .iter()
            .flat_map(|procedure| {
                procedure["object_identities"]
                    .as_array()
                    .expect("object identities array")
            })
            .map(|identity| identity["aliases"].as_array().expect("aliases array").len())
            .sum::<usize>();
        let object_property_uses = procedures
            .iter()
            .flat_map(|procedure| {
                procedure["object_identities"]
                    .as_array()
                    .expect("object identities array")
            })
            .map(|identity| {
                identity["property_uses"]
                    .as_array()
                    .expect("property uses array")
                    .len()
            })
            .sum::<usize>();

        let mut document = json!({
            "schema": "rqg.graph.flow_state.v1",
            "provider": "bifrost-native-flow-state",
            "provider_version": rqg_graph::provenance::BIFROST_VERSION,
            "provider_commit": rqg_graph::provenance::BIFROST_COMMIT,
            "status": status,
            "query": {
                "scope": if target_id.is_some() { "single_procedure" } else { "single_file" },
                "file": path.to_string_lossy(),
                "parse_completeness": parse_completeness,
                "procedures": procedures.len(),
                "property_events": property_events,
                "property_relations": property_relations,
                "property_path_proofs": property_path_proofs,
                "object_allocations": object_allocations,
                "object_aliases": object_aliases,
                "object_property_uses": object_property_uses,
            },
            "procedures": procedures,
            "native_semantics": native_semantics,
            "diagnostics": diagnostics,
            "provider_run": provider_run,
            "source_snapshot": source_snapshot_record,
            "provider_panics": provider_panics,
            "omissions": omission_rows,
        });
        if parameter_read_at.is_some() {
            document["query"]["local_read_probe_used"] = json!(read_probe_used);
        }
        Ok(document)
    };
    if paths.len() == 1 { return Ok(vec![evaluate(&paths[0])?]); }
    // Share verified inputs. Dispatch larger files first and return results in request order.
    let workers = std::thread::available_parallelism()?.get().min(paths.len()).min(8);
    let sizes: std::collections::HashMap<_, _> = source_snapshot.files.iter()
        .map(|file| (Path::new(&file.path), file.size_bytes)).collect();
    let mut queue: Vec<_> = paths.iter().enumerate().collect();
    queue.sort_by_key(|(_, path)| sizes.get(path.as_path()).copied());
    let pending = std::sync::Mutex::new(queue);
    let mut results = vec![Value::Null; paths.len()];
    std::thread::scope(|scope| -> Result<(), Box<dyn Error>> {
        let mut tasks = Vec::new();
        for _ in 0..workers {
            tasks.push(scope.spawn(|| -> Result<_, String> {
                let mut rows = Vec::new();
                loop {
                    let job = pending.lock().map_err(|_| "flow-state queue poisoned")?.pop();
                    let Some((index, path)) = job else { break };
                    rows.push((index, evaluate(path).map_err(|error| error.to_string())?));
                }
                Ok(rows)
            }));
        }
        for task in tasks {
            for (index, row) in task.join().map_err(|_| "flow-state worker panicked")?? {
                results[index] = row;
            }
        }
        Ok(())
    })?;
    Ok(results)
}
