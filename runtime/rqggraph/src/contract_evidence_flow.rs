//! RQG contract endpoints over the Bifrost ValueFlow solver.

use std::cell::RefCell;
use std::collections::{BTreeMap, BTreeSet, HashMap, VecDeque};
use std::error::Error;
use std::sync::Arc;

use brokk_bifrost_analysis::analyzer::semantic::{
    AllocationKind, CallBinding, CandidateCoverage, EvidenceCompleteness, IcfgEdgeKind,
    ProcedureHandle, ProcedurePortKind, ProgramPointHandle, ProofStatus, SemanticArtifact,
    SemanticBudget, SemanticEffect, SemanticExecutionBudget, SemanticOutcome, SemanticRequest,
    SemanticValueKind, SourceMapping, SourceMappingKind, ValueFlowKind, ValueHandle, ValueId,
};
use brokk_bifrost_analysis::analyzer::usages::call_relations::CallerInventoryCoverage;
use brokk_bifrost_analysis::analyzer::usages::{DEFAULT_MAX_FILES, DEFAULT_MAX_USAGES};
use brokk_bifrost_analysis::analyzer::{CodeUnit, IAnalyzer};
use brokk_bifrost_core::analyzer::prepared_syntax::PreparedSyntaxTree;
use brokk_bifrost_core::analyzer::usages::model::{UsageHit, UsageProof, UsageProofAuthority};
use brokk_bifrost_core::cancellation::CancellationToken;
use brokk_bifrost_flow::analyzer::semantic::cfg_algorithms::CfgAlgorithmBudget;
use brokk_bifrost_flow::composition::{
    LocalTransferDiscovery, UnitCallModels, WorkspaceCompositionDiscovery, callers,
};
use brokk_bifrost_flow::dataflow::{
    DataflowError, DataflowRequest, SemanticInputStatus, SolverBudget, SolverTermination,
    SummaryWitnessStepKind,
    UnmodeledCallBehavior, WitnessReconstructionLimits, WitnessRetentionLimits,
};
use brokk_bifrost_flow::flow_state::{
    FlowStateAxis, FlowStateRequest, FlowSubject, StateEventClass,
    flow_state_for_materialized_procedure, procedure_continuation_projection, proven_call_inputs,
};
use brokk_bifrost_flow::value_flow::{
    BindingCoverage, ClosureLimits, DiscoveredClosure, DispatchStatus, SkipReason,
    ValueFlowCache, ValueFlowCarrier,
    ValueFlowEventKey, ValueFlowEventKind, ValueFlowMayStatus, ValueFlowObservationPhase,
    ValueFlowPlan, ValueFlowPlanError, ValueFlowProvider, ValueFlowSinkOutcome, ValueFlowSinkSpec,
    ValueFlowSolveError, ValueFlowSourceSpec,
    WorkspaceValueFlowProvider, discover_closure, solve_value_flow_with_witnesses,
};
use rqg_graph::{FactsAdapter, QueryTermination, SourceSnapshot, WorkspaceAnalyzer};
use serde_json::{Value, json};

use crate::contract_evidence_cli::{
    ConsumerBinding, find_native_parameter, prepared_python_source, procedure_for_declaration,
};
use crate::contract_evidence_closure::{ConsumerClosureInput, certify_consumer_usage};
use crate::contract_evidence_observations::{
    CallObservationContext, bound_call_actuals, collect_procedure_observations,
};
use crate::entry_coverage::{EntryCoverage, EntryEvidence, EntryReferences, entry_references};

#[path = "contract_evidence_returns.rs"]
pub(crate) mod returns;
use returns::producer_return_coverage;

pub(crate) const MAX_PROCEDURES: usize = 256;

/// A non-cancelling soft stop still leaves exhaustive closure claims open.
/// Positive retained routes may survive, but must not close an unfinished query.
pub(crate) fn request_is_active(cancellation: &CancellationToken) -> bool {
    !cancellation.is_cancelled() && !cancellation.soft_deadline_passed()
}

/// 语义开放域与执行中断分别记账；合法 Unknown/Unsupported 不升级为故障。
pub(crate) fn semantic_query_termination(status: SemanticInputStatus) -> Option<QueryTermination> {
    match status {
        SemanticInputStatus::Cancelled => Some(QueryTermination::Cancelled),
        SemanticInputStatus::ExceededBudget { exceeded } => Some(QueryTermination::BudgetExhausted(
            format!("native semantic budget: {exceeded:?}"),
        )),
        _ => None,
    }
}

pub(crate) use crate::native_semantics_cli::flow_query_termination;

/// 发现器会保留非根 provider 失败及 typed 状态；查询门面必须消费这些账目。
fn closure_query_termination(closure: &DiscoveredClosure) -> Option<QueryTermination> {
    for (_, reason) in &closure.skipped {
        match reason {
            SkipReason::ProviderError { detail } => return Some(QueryTermination::Failed(detail.clone())),
            SkipReason::RelationsUnavailable { status } => {
                if let Some(reason) = semantic_query_termination(*status) { return Some(reason); }
            }
        }
    }
    for input in &closure.snapshots {
        if let Some(reason) = semantic_query_termination(input.status()) { return Some(reason); }
    }
    for coverage in closure.coverage.values() {
        match &coverage.dispatch {
            DispatchStatus::ProviderError { detail } => return Some(QueryTermination::Failed(detail.clone())),
            DispatchStatus::Resolved { status, .. } | DispatchStatus::Unavailable { status } => {
                if let Some(reason) = semantic_query_termination(*status) { return Some(reason); }
            }
        }
        for binding in &coverage.bindings {
            match binding {
                BindingCoverage::ProviderError { detail } => return Some(QueryTermination::Failed(detail.clone())),
                BindingCoverage::Answered { status } => {
                    if let Some(reason) = semantic_query_termination(*status) { return Some(reason); }
                }
            }
        }
    }
    closure.truncated.then(|| QueryTermination::BudgetExhausted("native closure procedure budget".to_owned()))
}

#[derive(Default)]
pub(crate) struct FlowEvidence {
    pub(crate) paths: Vec<ProducerPath>,
    pub(crate) call_arguments: Vec<CallArgumentUsage>,
    pub(crate) observations: Vec<Value>,
    pub(crate) observation_inventories: Vec<Value>,
    pub(crate) consumer_scopes: Vec<Value>,
    pub(crate) open_reasons: BTreeSet<String>,
    pub(crate) caller_inventory_open: bool,
    pub(crate) entry_coverage: Vec<EntryCoverage>,
    pub(crate) candidate_roots: Vec<Value>,
    pub(crate) native_queries: Vec<Value>,
    pub(crate) producer_return_inventories: Vec<Value>,
    pub(crate) query_termination: Option<QueryTermination>,
}

impl FlowEvidence {
    /// 请求级失败撤回完整性和证明输出；来源诊断与候选范围仍可供排障。
    pub(crate) fn stop(&mut self, termination: QueryTermination) {
        if self.query_termination.is_none() || matches!(&termination, QueryTermination::Failed(_)) {
            self.query_termination = Some(termination);
        }
        self.caller_inventory_open = true;
        self.paths.clear();
        self.call_arguments.clear();
        self.observations.clear();
        self.consumer_scopes.clear();
        self.producer_return_inventories.clear();
        for entry in &mut self.entry_coverage { entry.invalidate_after_query_stop(); }
        for inventory in &mut self.observation_inventories { inventory["complete"] = json!(false); }
        self.open_reasons.insert("native contract query did not finish; certificates withdrawn".to_owned());
    }
}

/// 调用前的值流与独立原生参数绑定共同证明一次交付。
pub(crate) struct CallArgumentUsage {
    pub(crate) path: ProducerPath,
    pub(crate) call_site: Value,
}

pub(crate) struct ProducerPath {
    pub(crate) producer: String,
    pub(crate) binding: usize,
    pub(crate) source: Value,
    pub(crate) steps: Vec<Value>,
    pub(crate) native_path_proven: bool,
    pub(crate) identity_path_closed: bool,
    pub(crate) unique_native_return_path: bool,
}

pub(crate) struct ReturnProducer<'a> {
    pub(crate) declaration: &'a CodeUnit,
    pub(crate) schema_id: &'a str,
    pub(crate) literal_return_lines: BTreeSet<usize>,
    pub(crate) declared_return: bool,
}

pub(crate) struct ModuleProducer {
    pub(crate) declaration: CodeUnit,
    pub(crate) schema_id: String,
    pub(crate) source: Value,
}

/// Join a native reference to the exact ValueId of the actual argument.
/// The initializer is a source-bound MAY origin; the call binding and
/// all subsequent value-flow edges still come from Bifrost.
fn module_arguments<'a>(
    root: &ProcedureHandle,
    caller: &CodeUnit,
    producers: &[(&'a ModuleProducer, BTreeSet<UsageHit>)],
) -> Vec<(&'a ModuleProducer, ProgramPointHandle, ValueHandle)> {
    let semantics = root.semantics();
    let mut arguments = Vec::new();
    for call in semantics.call_sites() {
        for argument in &call.arguments {
            let Some(mapping) = semantics
                .value(argument.value)
                .and_then(|value| semantics.source_mapping(value.source))
                .filter(|mapping| mapping.kind == SourceMappingKind::Exact)
            else {
                continue;
            };
            let span = mapping.locator.anchor().span();
            let matching = producers.iter().filter(|(producer, references)| {
                producer.declaration.source() == caller.source()
                    && references.iter().any(|hit| {
                        &hit.enclosing == caller
                            && &hit.file == caller.source()
                            && hit.start_offset == span.start_byte() as usize
                            && hit.end_offset == span.end_byte() as usize
                    })
            });
            let mut matching = matching.map(|(producer, _)| *producer);
            let (Some(producer), None) = (matching.next(), matching.next()) else {
                continue;
            };
            let (Some(point), Some(value)) = (
                root.point_handle(call.point),
                root.value_handle(argument.value),
            ) else {
                continue;
            };
            arguments.push((producer, point, value));
        }
    }
    arguments
}

fn incoming_roots(
    analyzer: &dyn IAnalyzer,
    declaration: &CodeUnit,
    roots: &mut BTreeSet<CodeUnit>,
    reasons: &mut BTreeSet<String>,
) -> bool {
    let incoming = FactsAdapter::new(analyzer).incoming_calls(
        declaration,
        DEFAULT_MAX_FILES,
        DEFAULT_MAX_USAGES,
    );
    let open = incoming.cancelled
        || incoming.truncated
        || incoming.proof_authority != UsageProofAuthority::Native
        || incoming.caller_inventory != CallerInventoryCoverage::Complete
        || incoming
            .sites
            .iter()
            .any(|site| site.proof != UsageProof::Proven);
    if open {
        reasons.insert(format!(
            "open caller inventory for {}",
            declaration.fq_name_str()
        ));
    }
    // A root only schedules native closure discovery. A legacy call-site
    // claim cannot close the inventory or substitute for the native path.
    if !incoming.cancelled {
        roots.extend(incoming.sites.into_iter().map(|site| site.caller));
    }
    open
}

/// Schedule roots confirmed by Bifrost's caller composition. When the
/// reverse inventory remains open, legacy candidates may still seed a native
/// value-flow search but never close that inventory.
fn composed_incoming_roots(
    discovery: &WorkspaceCompositionDiscovery<'_>,
    declaration: &CodeUnit,
    hashes: &BTreeMap<&str, &str>,
    execution_budget: &SemanticExecutionBudget,
    request: &mut SemanticRequest<'_>,
    evidence: &mut FlowEvidence,
    roots: &mut BTreeSet<CodeUnit>,
    references: &mut Option<EntryReferences>,
) -> Result<bool, brokk_bifrost_analysis::analyzer::semantic::SemanticProviderError> {
    let workspace = discovery.workspace();
    let analyzer = workspace.analyzer();
    let outcome = workspace.materialize_program_semantics(declaration.source(), request)?;
    let Some(artifact) = outcome
        .available_value()
        .filter(|artifact| artifact_matches_snapshot(artifact, hashes))
    else {
        return Ok(false);
    };
    let Some(procedure) = procedure_for_declaration(analyzer, artifact, declaration) else {
        return Ok(false);
    };
    let target = procedure.durable_key();
    let inventory = callers(
        discovery,
        &UnitCallModels::new(workspace),
        &target,
        MAX_PROCEDURES,
        execution_budget,
        &RefCell::default(),
        request,
    )?;
    let mut complete = inventory.completeness.is_complete();
    if !complete {
        evidence.open_reasons.insert(format!(
            "Bifrost caller composition for {}: {:?}",
            declaration.fq_name_str(),
            inventory.completeness
        ));
    }
    for (caller_key, _) in inventory.calls {
        let caller = discovery.procedure(&caller_key, request)?;
        let artifact = caller.artifact();
        let caller_file = analyzer
            .project()
            .file_by_rel_path(artifact.key().path().as_path());
        let matches_snapshot = artifact_matches_snapshot(artifact, hashes);
        let Some(caller_file) = caller_file.filter(|_| matches_snapshot) else {
            complete = false;
            continue;
        };
        let declarations = analyzer.declarations(&caller_file);
        let mut candidates = declarations.iter().filter(|unit| {
            unit.is_callable()
                && procedure_for_declaration(analyzer, artifact, unit)
                    .is_some_and(|handle| handle.id() == caller.id())
        });
        if let (Some(unit), None) = (candidates.next(), candidates.next()) {
            roots.insert(unit.clone());
        } else {
            complete = false;
        }
    }
    // Native references can locate module bodies omitted by the caller
    // relation service, including references through cross-file imports.
    // Only forward dispatch establishes that an invocation targets this unit.
    let mut modules: BTreeSet<_> = analyzer
        .declarations(declaration.source())
        .iter()
        .filter(|unit| unit.is_module())
        .cloned()
        .collect();
    if !complete {
        *references = entry_references(analyzer, declaration, DEFAULT_MAX_FILES, MAX_PROCEDURES);
        modules.extend(
            references.iter()
                .flat_map(|query| &query.hits)
                .filter(|hit| hit.enclosing.is_module() && hit.enclosing.source() == &hit.file)
                .map(|hit| hit.enclosing.clone()),
        );
    }
    for module in modules {
        let module_outcome = if module.source() == declaration.source() {
            outcome.clone()
        } else {
            workspace.materialize_program_semantics(module.source(), request)?
        };
        let Some(body) = module_outcome
            .available_value()
            .filter(|artifact| artifact_matches_snapshot(artifact, hashes))
            .and_then(|artifact| procedure_for_declaration(analyzer, artifact, &module))
        else {
            continue;
        };
        for row in body.semantics().call_sites() {
            let Some(call) = body.call_site_handle(row.id) else {
                continue;
            };
            if discovery
                .resolve_call(&call, request)?
                .available_value()
                .is_some_and(|dispatch| {
                    dispatch.candidates().iter().any(|candidate| {
                        candidate.target().durable_key() == target
                            && candidate.proof() == &ProofStatus::Proven
                            && candidate.completeness() == &EvidenceCompleteness::Complete
                    })
                })
            {
                roots.insert(module);
                complete = false;
                evidence.open_reasons.insert(
                    "a source-bound module body does not certify the external entry inventory"
                        .to_owned(),
                );
                break;
            }
        }
    }
    Ok(complete)
}

pub(crate) fn point_anchor(
    point: &ProgramPointHandle,
    source_hashes: &BTreeMap<&str, &str>,
) -> Option<Value> {
    let semantics = point.procedure().semantics();
    let mapping = semantics.source_mapping(semantics.point(point.id())?.source)?;
    let path = mapping.locator.path().as_str();
    let sha256 = source_hashes.get(path)?;
    let span = mapping.locator.anchor().span();
    Some(json!({
        "path": path,
        "source_sha256": sha256,
        "range": {
            "start_byte": span.start_byte(), "end_byte": span.end_byte(),
            "start_line": span.start().line() + 1, "end_line": span.end().line() + 1,
            "start_column": span.start().byte_column(), "end_column": span.end().byte_column(),
        },
    }))
}

pub(crate) fn artifact_matches_snapshot(
    artifact: &SemanticArtifact,
    source_hashes: &BTreeMap<&str, &str>,
) -> bool {
    source_hashes
        .get(artifact.key().path().as_str())
        .is_some_and(|expected| artifact.key().revision().content().to_string() == *expected)
}

fn exact_dictionary_span(
    prepared: &PreparedSyntaxTree,
    mapping: &SourceMapping,
    path: &str,
) -> Option<(usize, usize)> {
    if mapping.kind != SourceMappingKind::Exact || mapping.locator.path().as_str() != path {
        return None;
    }
    let span = mapping.locator.anchor().span();
    let (start, end) = (span.start_byte() as usize, span.end_byte() as usize);
    let node = prepared
        .tree()
        .root_node()
        .named_descendant_for_byte_range(start, end)?;
    (node.kind() == "dictionary"
        && node.start_byte() == start
        && node.end_byte() == end
        && !node.has_error())
    .then_some((start, end))
}

/// Project a local dictionary identity from the original allocation to the exact read.
/// Exact binding reads supply the returned ValueId; source only establishes
/// that the allocation was a dictionary literal.
fn dictionary_alias_reads(
    workspace: &WorkspaceAnalyzer,
    producer: &ReturnProducer<'_>,
    procedure: &ProcedureHandle,
    prepared: &PreparedSyntaxTree,
    root_outcome: &SemanticOutcome<Arc<SemanticArtifact>>,
    request: &mut SemanticRequest<'_>,
) -> Result<Option<BTreeSet<ValueId>>, QueryTermination> {
    let semantics = procedure.semantics();
    if !producer.declared_return
        || !semantics.call_sites().is_empty()
        || !semantics.gaps().is_empty()
    {
        return Ok(None);
    }
    let path = procedure.artifact().key().path().as_str();
    let mut dictionaries = semantics.allocations().iter().filter_map(|allocation| {
        if allocation.kind != AllocationKind::Object
            || !semantics
                .evidence_row(allocation.evidence)
                .is_some_and(|row| {
                    row.proof == ProofStatus::Proven
                        && row.completeness == EvidenceCompleteness::Complete
                })
        {
            return None;
        }
        let mapping = semantics.source_mapping(allocation.source)?;
        let (start, end) = exact_dictionary_span(prepared, mapping, path)?;
        Some((allocation.result, start, end))
    });
    let (Some((literal, start, end)), None) = (dictionaries.next(), dictionaries.next()) else {
        return Ok(None);
    };
    // A property initialization belongs to the dictionary source span.
    // A later mutation requires a separate shape/state proof.
    if semantics
        .points()
        .iter()
        .flat_map(|point| &point.events)
        .any(|event| {
            matches!(event.effect, SemanticEffect::MemoryStore { .. })
                && !semantics
                    .source_mapping(event.source)
                    .is_some_and(|mapping| {
                        let span = mapping.locator.anchor().span();
                        mapping.kind == SourceMappingKind::Exact
                            && mapping.locator.path().as_str() == path
                            && start <= span.start_byte() as usize
                            && (span.end_byte() as usize) <= end
                    })
        })
    {
        return Ok(None);
    }
    let file = producer.declaration.source();
    let is_same_artifact =
        |artifact: &Arc<SemanticArtifact>| Arc::ptr_eq(artifact, procedure.artifact());
    let materialized = if root_outcome.available_value().is_some_and(is_same_artifact) {
        root_outcome.clone()
    } else {
        workspace.materialize_program_semantics(file, request)
            .map_err(|error| QueryTermination::Failed(error.to_string()))?
    };
    if let Some(termination) = semantic_query_termination(SemanticInputStatus::from_outcome(&materialized)) {
        return Err(termination);
    }
    if !matches!(&materialized, SemanticOutcome::Complete { .. })
        || !materialized.available_value().is_some_and(is_same_artifact)
    {
        return Ok(None);
    }
    let state = flow_state_for_materialized_procedure(
        workspace,
        file,
        materialized,
        procedure,
        &mut FlowStateRequest::new(request.cancellation),
    );
    if let Some(termination) = flow_query_termination(&state, request.cancellation) { return Err(termination); }
    let Some(state) = state.procedures.iter().find(|row| row.procedure == procedure.id()) else {
        return Ok(None);
    };
    if ![
        FlowStateAxis::BindingEvents,
        FlowStateAxis::ReachingRelation,
        FlowStateAxis::DominanceRelation,
    ]
    .into_iter()
    .all(|axis| state.completeness.covers(axis))
    {
        return Ok(None);
    }
    let mut roots = state.events.iter().filter(|event| {
        event.event_class == StateEventClass::Establish
            && event.value == literal
            && matches!(&event.subject, FlowSubject::Binding { value }
                if semantics.value(*value).is_some_and(|row| row.kind == SemanticValueKind::Local))
    });
    let (Some(root), None) = (roots.next(), roots.next()) else {
        return Ok(None);
    };
    let aliases = state.exact_local_value_alias_closure(procedure, &[root.event]);
    if aliases.proof_open
        || !aliases.uncertain_reads.is_empty()
        || !aliases.uncertain_transfers.is_empty()
        || !aliases.unclosed_transfers.is_empty()
    {
        return Ok(None);
    }
    Ok(Some(
        aliases
            .reads
            .iter()
            .filter_map(|read| {
                let event = state.events.get(*read)?;
                let witness =
                    state.exact_local_alias_read_identity_witness(procedure, &aliases, *read)?;
                (witness.first() == Some(&root.event) && &event.site.file == file)
                    .then_some(event.value)
            })
            .collect(),
    ))
}

/// Schedule both endpoint families and their native upstream callers.
/// A shared ancestor can connect producer and consumer through separate helpers.
pub(crate) fn trace_producers(
    workspace: &WorkspaceAnalyzer,
    snapshot: &SourceSnapshot,
    consumer: &CodeUnit,
    bindings: &[ConsumerBinding],
    producers: &[ReturnProducer<'_>],
    module_producers: &[ModuleProducer],
) -> Result<FlowEvidence, Box<dyn Error>> {
    let mut evidence = FlowEvidence::default();
    if bindings.is_empty() || (producers.is_empty() && module_producers.is_empty()) {
        evidence.caller_inventory_open = true;
        evidence
            .open_reasons
            .insert("source or consumer endpoint inventory is empty".to_owned());
        return Ok(evidence);
    }
    let analyzer = workspace.analyzer();
    let hashes = snapshot
        .files
        .iter()
        .map(|file| (file.path.as_str(), file.sha256.as_str()))
        .collect::<BTreeMap<_, _>>();
    let mut roots = BTreeSet::new();
    let cancellation = CancellationToken::default();
    let mut semantic_budget = SemanticBudget::default();
    let entries = EntryEvidence::new(workspace, snapshot, &cancellation);
    let execution_budget = SemanticExecutionBudget::new(MAX_PROCEDURES);
    let discovery = WorkspaceCompositionDiscovery::new(
        workspace,
        WorkspaceValueFlowProvider::new(workspace, ValueFlowCache::default()),
    );
    let endpoints: BTreeSet<_> = std::iter::once(consumer.clone())
        .chain(producers.iter().map(|row| row.declaration.clone()))
        .collect();
    let mut scheduled = endpoints.clone();
    let mut pending: VecDeque<_> = endpoints.iter().cloned().collect();
    let mut examined = 0;
    while let Some(declaration) = pending.pop_front() {
        if !request_is_active(&cancellation) || semantic_budget.first_refusal().is_some()
            || execution_budget.work().exhausted
        {
            evidence.stop(if cancellation.is_cancelled() { QueryTermination::Cancelled } else {
                QueryTermination::BudgetExhausted("native caller discovery request stopped".to_owned())
            });
            return Ok(evidence);
        }
        if examined == MAX_PROCEDURES {
            evidence.stop(QueryTermination::BudgetExhausted("caller inventory traversal budget exhausted".to_owned()));
            return Ok(evidence);
        }
        examined += 1;
        let mut native_callers = BTreeSet::new();
        let mut references = None;
        let inventory = composed_incoming_roots(
            &discovery,
            &declaration,
            &hashes,
            &execution_budget,
            &mut SemanticRequest::new(&mut semantic_budget, &cancellation),
            &mut evidence,
            &mut native_callers,
            &mut references,
        );
        let inventory_cover = if matches!(inventory, Ok(true)) {
            "complete"
        } else {
            "unknown"
        };
        let (entry, proven_callers) = entries.coverage(
            &declaration,
            inventory_cover,
            matches!(inventory, Ok(true)),
            references.as_ref(),
            &mut SemanticRequest::new(&mut semantic_budget, &cancellation),
        );
        if entry.implicit_runtime_entry == Some(true) {
            roots.insert(declaration.clone());
        }
        evidence.entry_coverage.push(entry);
        native_callers.extend(proven_callers);
        for caller in native_callers {
            if caller.is_callable() && scheduled.insert(caller.clone()) {
                pending.push_back(caller.clone());
            }
            roots.insert(caller);
        }
        if !matches!(inventory, Ok(true)) {
            evidence.caller_inventory_open = true;
            if let Err(error) = inventory {
                let detail = format!(
                    "Bifrost caller composition unavailable for {}: {error}",
                    declaration.fq_name_str()
                );
                evidence.open_reasons.insert(detail.clone());
                evidence.stop(QueryTermination::Failed(detail));
                return Ok(evidence);
            }
            // Keep the existing endpoint fallback for positive searches. Only
            // callers corroborated by native composition seed further traversal.
            if endpoints.contains(&declaration) {
                incoming_roots(
                    analyzer,
                    &declaration,
                    &mut roots,
                    &mut evidence.open_reasons,
                );
            }
        }
    }
    if roots.is_empty() {
        evidence.caller_inventory_open = true;
        evidence
            .open_reasons
            .insert("no caller candidate to validate with Bifrost".to_owned());
    }
    if roots.len() > MAX_PROCEDURES {
        evidence.stop(QueryTermination::BudgetExhausted("caller root budget exhausted".to_owned()));
        return Ok(evidence);
    }
    evidence.candidate_roots = roots
        .iter()
        .map(|declaration| {
            json!({
                "declaration_id": declaration.declaration_id().to_string(),
                "qualified_name": declaration.fq_name_str(),
                "path": declaration.source().rel_path(),
            })
        })
        .collect();
    let mut solver_budget = SolverBudget::default();
    let retention = WitnessRetentionLimits::best_effort(1, 100_000, 32 * 1024 * 1024)?;
    let mut seen = BTreeSet::new();
    let facts = FactsAdapter::new(analyzer);
    let module_references: Vec<_> = module_producers
        .iter()
        .filter_map(|producer| {
            let query = facts.references(
                std::slice::from_ref(&producer.declaration),
                DEFAULT_MAX_FILES,
                DEFAULT_MAX_USAGES,
            );
            (query.proof_authority == UsageProofAuthority::Native && query.graph_failure.is_none())
                .then(|| {
                    let mut references = query.result.all_hits();
                    references.retain(|hit| hit.proof == UsageProof::Proven);
                    (producer, references)
                })
        })
        .collect();

    for root_declaration in roots.into_iter().take(MAX_PROCEDURES) {
        if !request_is_active(&cancellation) || semantic_budget.first_refusal().is_some() {
            evidence.stop(if cancellation.is_cancelled() { QueryTermination::Cancelled } else {
                QueryTermination::BudgetExhausted("native contract semantic request stopped".to_owned())
            });
            break;
        }
        let outcome = workspace.materialize_program_semantics(
            root_declaration.source(),
            &mut SemanticRequest::new(&mut semantic_budget, &cancellation),
        )?;
        if let Some(termination) = semantic_query_termination(SemanticInputStatus::from_outcome(&outcome)) {
            evidence.stop(termination);
            break;
        }
        let artifact = outcome
            .available_value()
            .filter(|artifact| artifact_matches_snapshot(artifact, &hashes));
        let Some(root) = artifact
            .and_then(|artifact| procedure_for_declaration(analyzer, artifact, &root_declaration))
        else {
            evidence.open_reasons.insert(format!(
                "caller semantics unavailable for {}",
                root_declaration.fq_name_str()
            ));
            continue;
        };
        let mut closure = match discover_closure(
            workspace,
            &root,
            ClosureLimits {
                max_procedures: MAX_PROCEDURES,
            },
            &mut semantic_budget,
            &cancellation,
        ) {
            Ok(closure) => closure,
            Err(error) => {
                evidence.stop(QueryTermination::Failed(format!("Bifrost closure failed: {error}")));
                break;
            }
        };
        if let Some(termination) = closure_query_termination(&closure) {
            evidence.stop(termination);
            break;
        }
        if closure.truncated || !closure.skipped.is_empty() || !closure.boundaries.is_empty() {
            evidence
                .open_reasons
                .insert("open Bifrost call closure".to_owned());
        }
        if closure
            .procedures
            .iter()
            .any(|procedure| !artifact_matches_snapshot(procedure.artifact(), &hashes))
        {
            evidence.stop(QueryTermination::Failed("Bifrost closure source does not match snapshot".to_owned()));
            break;
        }
        let find_procedure = |declaration: &CodeUnit| {
            closure.procedures.iter().find(|procedure| {
                procedure_for_declaration(analyzer, procedure.artifact(), declaration)
                    .is_some_and(|handle| &handle == *procedure)
            })
        };
        let Some(target) = find_procedure(consumer).cloned() else {
            evidence
                .open_reasons
                .insert("consumer is outside the materialized Bifrost call closure".to_owned());
            continue;
        };
        let Some(entry) = target.point_handle(target.semantics().entry_point()) else {
            evidence
                .open_reasons
                .insert("consumer entry endpoint unavailable".to_owned());
            continue;
        };
        let mut sinks = Vec::new();
        let mut binding_by_key = HashMap::new();
        let mut formal_by_key = HashMap::new();
        let mut binding_by_formal = BTreeMap::new();
        for (binding_index, binding) in bindings.iter().enumerate() {
            let Some(value) = find_native_parameter(&target, binding) else {
                evidence.open_reasons.insert(format!(
                    "native consumer parameter unavailable for binding {binding_index}"
                ));
                continue;
            };
            let Some(SemanticValueKind::Parameter { ordinal, .. }) =
                target.semantics().value(value.id()).map(|row| &row.kind)
            else {
                evidence
                    .open_reasons
                    .insert("consumer endpoint is not a native parameter".to_owned());
                continue;
            };
            binding_by_formal.insert(*ordinal, binding_index);
            let spec = ValueFlowSinkSpec::at_point(
                &entry,
                u32::try_from(binding_index)?,
                ValueFlowCarrier::for_value(value.clone()),
            )?;
            binding_by_key.insert(spec.key().clone(), binding_index);
            formal_by_key.insert(spec.key().clone(), value);
            sinks.push(spec);
        }
        // 交付发生在调用前；形参在被调函数内的后续覆盖不能撤销这条事实。
        // 原生求解器仍负责证明 Producer 到 actual 的值流，CallBindings
        // 只补充已经解析的 actual/call/callee/formal 边界，不推断新的传播边。
        let mut call_argument_by_key = HashMap::new();
        let mut call_observation_cache = HashMap::new();
        for input in &closure.bindings {
            let call_bindings = input.value();
            if call_bindings.callee() != &target {
                continue;
            }
            let candidate = call_bindings.candidate();
            if candidate.proof() != &ProofStatus::Proven
                || candidate.completeness() != &EvidenceCompleteness::Complete
            {
                evidence
                    .open_reasons
                    .insert("call argument target proof remains open".to_owned());
                continue;
            }
            let call = call_bindings.call();
            let caller = call.procedure();
            let call_actuals = call_observation_cache.entry(call.durable_key()).or_insert_with(|| {
                bound_call_actuals(caller, call.id(), &hashes, &mut CallObservationContext {
                    workspace, discovered: &closure, budget: &mut semantic_budget,
                    cancellation: &cancellation,
                })
            });
            let Some(call_row) = caller.semantics().call_site(call.id()) else {
                evidence
                    .open_reasons
                    .insert("native call argument site unavailable".to_owned());
                continue;
            };
            if !caller
                .semantics()
                .source_mapping(call_row.source)
                .is_some_and(|mapping| mapping.kind == SourceMappingKind::Exact)
            {
                evidence
                    .open_reasons
                    .insert("exact call argument source mapping unavailable".to_owned());
                continue;
            }
            if input.status() != SemanticInputStatus::Complete
                || !call_bindings.coverage().is_exhaustive()
                || !closure
                    .coverage
                    .get(&call.durable_key())
                    .is_some_and(|coverage| {
                        !coverage.has_uncovered_boundary
                            && !coverage.truncated
                            && matches!(
                                coverage.dispatch,
                                DispatchStatus::Resolved {
                                    status: SemanticInputStatus::Complete,
                                    coverage: CandidateCoverage::Exhaustive,
                                }
                            )
                    })
            {
                evidence
                    .open_reasons
                    .insert("call argument candidate coverage remains open".to_owned());
            }
            let Some(call_point) = caller.point_handle(call_row.point) else {
                evidence
                    .open_reasons
                    .insert("native call argument point unavailable".to_owned());
                continue;
            };
            let (Some(call_anchor), Some(callee_anchor)) = (
                point_anchor(&call_point, &hashes),
                point_anchor(&entry, &hashes),
            ) else {
                evidence
                    .open_reasons
                    .insert("call or consumer entry source anchor unavailable".to_owned());
                continue;
            };
            for group in call_bindings.bindings() {
                let CallBinding::ArgumentGroup(group) = group else {
                    continue;
                };
                if !group.coverage().is_exhaustive() {
                    evidence
                        .open_reasons
                        .insert("call argument group coverage remains open".to_owned());
                }
                for candidate_mapping in group.mappings() {
                    if !candidate_mapping.is_proven_complete() {
                        evidence
                            .open_reasons
                            .insert("call argument mapping proof remains open".to_owned());
                        continue;
                    }
                    let mapping = candidate_mapping.value();
                    let ProcedurePortKind::Parameter { ordinal } = mapping.formal().kind() else {
                        continue;
                    };
                    let Some(&binding) = binding_by_formal.get(&ordinal) else {
                        continue;
                    };
                    let actual = mapping.actual().value();
                    let Some(source_mapping) = caller
                        .semantics()
                        .value(actual.id())
                        .and_then(|value| caller.semantics().source_mapping(value.source))
                        .filter(|mapping| mapping.kind == SourceMappingKind::Exact)
                    else {
                        evidence
                            .open_reasons
                            .insert("exact actual argument source mapping unavailable".to_owned());
                        continue;
                    };
                    let source_path = source_mapping.locator.path().as_str();
                    let Some(source_sha256) = hashes.get(source_path) else {
                        evidence
                            .open_reasons
                            .insert("actual argument is outside the source snapshot".to_owned());
                        continue;
                    };
                    let span = source_mapping.locator.anchor().span();
                    let spec = ValueFlowSinkSpec::new(
                        ValueFlowEventKey::at_point(
                            &call_point,
                            u32::try_from(sinks.len())?,
                            ValueFlowEventKind::Sink,
                        )?,
                        call_point.clone(),
                        ValueFlowObservationPhase::BeforeEffects,
                        ValueFlowCarrier::for_value(actual.clone()),
                        ProofStatus::Proven,
                        EvidenceCompleteness::Complete,
                    );
                    let call_site = json!({
                        "caller_procedure_id": brokk_bifrost_flow::flow_state::procedure_wire_id(caller),
                        "target_procedure_id": brokk_bifrost_flow::flow_state::procedure_wire_id(&target),
                        "native_argument_evaluation_complete": call_actuals.as_ref()
                            .is_ok_and(|actuals| actuals.contains(&actual.id())),
                        "actual_argument": {
                            "path": source_path,
                            "source_sha256": source_sha256,
                            "range": {
                                "start_byte": span.start_byte(), "end_byte": span.end_byte(),
                                "start_line": span.start().line() + 1,
                                "end_line": span.end().line() + 1,
                                "start_column": span.start().byte_column(),
                                "end_column": span.end().byte_column(),
                            },
                        },
                        "call_site": call_anchor,
                        "callee": callee_anchor,
                        "call_site_id": call.id().get(),
                        "actual_value_id": actual.id().get(),
                        "formal_ordinal": ordinal,
                        "proof": format!("{:?}", candidate_mapping.proof()),
                        "completeness": format!("{:?}", candidate_mapping.completeness()),
                        "candidate_proof": format!("{:?}", candidate.proof()),
                        "candidate_completeness": format!("{:?}", candidate.completeness()),
                        "input_status": format!("{:?}", input.status()),
                        "binding_coverage": call_bindings.coverage().label(),
                        "argument_coverage": group.coverage().label(),
                        "dispatch": closure.coverage.get(&call.durable_key())
                            .map(|coverage| format!("{:?}", coverage.dispatch)),
                    });
                    call_argument_by_key.insert(spec.key().clone(), (binding, call_site));
                    sinks.push(spec);
                }
            }
        }
        // FlowState must retain the exact artifact allocation which minted the
        // closure's consumer handle. A separately materialized mismatching Arc
        // leaves the proof open; it must never be relabeled as the same input.
        let target_outcome = if outcome
            .available_value()
            .is_some_and(|artifact| Arc::ptr_eq(artifact, target.artifact()))
        {
            Ok(outcome.clone())
        } else {
            workspace.materialize_program_semantics(
                consumer.source(),
                &mut SemanticRequest::new(&mut semantic_budget, &cancellation),
            )
        };
        let target_state = match target_outcome {
            Ok(materialized)
                if materialized
                    .available_value()
                    .is_some_and(|artifact| Arc::ptr_eq(artifact, target.artifact())) =>
            {
                Some(flow_state_for_materialized_procedure(
                    workspace,
                    consumer.source(),
                    materialized,
                    &target,
                    &mut FlowStateRequest::new(&cancellation),
                ))
            }
            _ => {
                evidence.open_reasons.insert(
                    "consumer FlowState does not retain the closure's exact artifact".to_owned(),
                );
                None
            }
        };
        if let Some(termination) = target_state.as_ref().and_then(|state| flow_query_termination(state, &cancellation)) {
            evidence.stop(termination);
            break;
        }
        let derivation = target_state.as_ref().and_then(|state| {
            state
                .procedures
                .iter()
                .find(|row| row.procedure == target.id())
        });
        let prepared = hashes
            .get(target.artifact().key().path().as_str())
            .and_then(|hash| prepared_python_source(workspace, consumer.source(), hash));
        let inventory = collect_procedure_observations(
            &target,
            derivation,
            prepared.as_deref(),
            &hashes,
            sinks.len(),
            &mut CallObservationContext {
                workspace, discovered: &closure, budget: &mut semantic_budget,
                cancellation: &cancellation,
            },
        )?;
        evidence
            .open_reasons
            .extend(inventory.open_reasons.iter().cloned());
        evidence.observation_inventories.push(json!({
            "root": root_declaration.fq_name_str(),
            "consumer": consumer.fq_name_str(),
            "scope": "NATIVE_CONSUMER_OBSERVATION_PROJECTION",
            "complete": inventory.complete,
            "observations": inventory.observations.iter().map(|row| {
                json!({"kind": row.kind, "source": row.source,
                       "phase": format!("{:?}", row.sink.phase())})
            }).collect::<Vec<_>>(),
            "open_reasons": inventory.open_reasons,
        }));
        let observation_by_key = inventory
            .observations
            .iter()
            .map(|row| (row.sink.key().clone(), row))
            .collect::<HashMap<_, _>>();
        sinks.extend(inventory.observations.iter().map(|row| row.sink.clone()));
        let mut sources = Vec::new();
        let mut producer_by_key = HashMap::new();
        let mut producer_returns = Vec::new();
        for producer in producers {
            let Some(procedure) = find_procedure(producer.declaration) else {
                evidence.open_reasons.insert(format!(
                    "producer is outside the call closure: {}",
                    producer.declaration.fq_name_str()
                ));
                continue;
            };
            let Some(hash) = hashes.get(procedure.artifact().key().path().as_str()) else {
                continue;
            };
            let Some(prepared) =
                prepared_python_source(workspace, producer.declaration.source(), hash)
            else {
                evidence
                    .open_reasons
                    .insert("producer source tree unavailable for the snapshot".to_owned());
                continue;
            };
            let semantics = procedure.semantics();
            let mut seen_return_values = BTreeSet::new();
            let mut matched_return_lines = BTreeSet::new();
            let mut native_return_values = BTreeSet::new();
            let mut represented_literals = 0;
            let mut alias_reads = None;
            let path = procedure.artifact().key().path().as_str();
            for point in semantics.points() {
                for event in &point.events {
                    let SemanticEffect::ValueFlow {
                        kind: ValueFlowKind::Return | ValueFlowKind::IndexedReturn { ordinal: 0 },
                        source: value,
                        ..
                    } = event.effect
                    else {
                        continue;
                    };
                    native_return_values.insert((point.id, value));
                    if !semantics
                        .evidence_row(event.evidence)
                        .is_some_and(|evidence| {
                            evidence.proof == ProofStatus::Proven
                                && evidence.completeness == EvidenceCompleteness::Complete
                        })
                    {
                        continue;
                    }
                    let Some(mapping) = semantics.source_mapping(point.source) else {
                        continue;
                    };
                    let line = mapping.locator.anchor().span().start().line() as usize + 1;
                    let direct_literal = producer.literal_return_lines.contains(&line)
                        && semantics
                            .value(value)
                            .and_then(|value| semantics.source_mapping(value.source))
                            .and_then(|mapping| exact_dictionary_span(&prepared, mapping, path))
                            .is_some();
                    if !direct_literal && alias_reads.is_none() {
                        match dictionary_alias_reads(
                            workspace, producer, procedure, &prepared, &outcome,
                            &mut SemanticRequest::new(&mut semantic_budget, &cancellation),
                        ) {
                            Ok(reads) => alias_reads = Some(reads.unwrap_or_default()),
                            Err(termination) => {
                                evidence.stop(termination);
                                return Ok(evidence);
                            }
                        }
                    }
                    let alias = !direct_literal && alias_reads.as_ref().is_some_and(|reads| reads.contains(&value));
                    if !(direct_literal || alias) || seen_return_values.contains(&(point.id, value))
                    {
                        continue;
                    }
                    let (Some(point), Some(value)) = (
                        procedure.point_handle(point.id),
                        procedure.value_handle(value),
                    ) else {
                        continue;
                    };
                    let return_key = (point.id(), value.id());
                    let spec = ValueFlowSourceSpec::at_point(
                        &point,
                        u32::try_from(sources.len())?,
                        ValueFlowCarrier::for_value(value),
                    )?;
                    let Some(anchor) = point_anchor(&point, &hashes) else {
                        continue;
                    };
                    producer_by_key.insert(
                        spec.key().clone(),
                        (
                            producer.declaration.fq_name_str(),
                            producer.schema_id,
                            point.id().get(),
                            anchor,
                            true,
                        ),
                    );
                    seen_return_values.insert(return_key);
                    if direct_literal {
                        matched_return_lines.insert(line);
                        represented_literals += 1;
                    }
                    sources.push(spec);
                }
            }
            // The request identifies literal returns by line. Several distinct
            // native sources on the same line cannot certify an exact inventory.
            let literal_inventory_matches = represented_literals == matched_return_lines.len()
                && matched_return_lines == producer.literal_return_lines;
            let return_coverage = producer_return_coverage(
                workspace, producer, procedure, &seen_return_values, literal_inventory_matches,
                &closure, &hashes, &cancellation,
            );
            if let Some(termination) = return_coverage.query_termination.clone() {
                evidence.stop(termination);
                return Ok(evidence);
            }
            producer_returns.push(return_coverage);
            if seen_return_values != native_return_values
                || native_return_values.is_empty()
                || !literal_inventory_matches
            {
                evidence.open_reasons.insert(format!(
                    "producer return endpoint inventory remains open: {}",
                    producer.declaration.fq_name_str()
                ));
            }
        }
        for (producer, point, value) in
            module_arguments(&root, &root_declaration, &module_references)
        {
            let spec = ValueFlowSourceSpec::at_point(
                &point,
                u32::try_from(sources.len())?,
                ValueFlowCarrier::for_value(value),
            )?;
            producer_by_key.insert(
                spec.key().clone(),
                (
                    producer.declaration.fq_name_str(),
                    producer.schema_id.as_str(),
                    point.id().get(),
                    producer.source.clone(),
                    false,
                ),
            );
            sources.push(spec);
        }
        if sources.is_empty() {
            evidence
                .open_reasons
                .insert("no source-bound producer literal in the call closure".to_owned());
        }
        if sinks.is_empty() {
            evidence
                .open_reasons
                .insert("no source-bound consumer parameter in the call closure".to_owned());
        }
        if sources.is_empty() || sinks.is_empty() {
            evidence.producer_return_inventories.extend(producer_returns.iter().map(|family| {
                let mut row = family.render(None);
                row["root"] = json!(root_declaration.fq_name_str());
                row
            }));
            continue;
        }
        let evaluation_inputs = proven_call_inputs(&closure.bindings);
        let plan = match ValueFlowPlan::with_call_behavior(
            root.clone(),
            std::mem::take(&mut closure.snapshots),
            std::mem::take(&mut closure.bindings),
            sources,
            sinks,
            UnmodeledCallBehavior::RequireModel,
        ) {
            Ok(plan) => plan,
            Err(error) => {
                evidence
                    .open_reasons
                    .insert(format!("Bifrost ValueFlow plan incomplete: {error}"));
                match error {
                    ValueFlowPlanError::ContextSensitiveInputUnsupported => {}
                    ValueFlowPlanError::LimitExceeded => evidence.stop(QueryTermination::BudgetExhausted(error.to_string())),
                    _ => evidence.stop(QueryTermination::Failed(error.to_string())),
                }
                if evidence.query_termination.is_some() { break; }
                continue;
            }
        };
        let result = match solve_value_flow_with_witnesses(
            &root,
            &workspace.icfg_provider(),
            &plan,
            retention,
            &mut semantic_budget,
            &mut DataflowRequest::new(&mut solver_budget, &cancellation),
        ) {
            Ok(result) => result,
            Err(error) => {
                evidence
                    .open_reasons
                    .insert(format!("Bifrost ValueFlow solve incomplete: {error}"));
                let termination = match &error {
                    ValueFlowSolveError::CaptureProjectionCancelled => Some(QueryTermination::Cancelled),
                    ValueFlowSolveError::CaptureProjectionBudgetExceeded(_) => Some(QueryTermination::BudgetExhausted(error.to_string())),
                    ValueFlowSolveError::CallContextRequired => None,
                    ValueFlowSolveError::Snapshot(DataflowError::MissingIcfgSnapshot { status }) => semantic_query_termination(*status),
                    _ => Some(QueryTermination::Failed(error.to_string())),
                };
                if let Some(termination) = termination {
                    evidence.stop(termination);
                    break;
                }
                continue;
            }
        };
        let termination = match result.result().termination() {
            SolverTermination::FixedPoint => semantic_query_termination(result.result().coverage().semantic_status()),
            SolverTermination::Cancelled => Some(QueryTermination::Cancelled),
            SolverTermination::ExceededBudget(exceeded) => Some(QueryTermination::BudgetExhausted(format!("{exceeded:?}"))),
        };
        if let Some(termination) = termination {
            evidence.stop(termination);
            break;
        }
        if !result.is_complete() {
            evidence.open_reasons.insert(format!(
                "open Bifrost ValueFlow: {:?}",
                result.result().termination()
            ));
        }
        let continuations = (!target.semantics().call_sites().is_empty()).then(|| {
            procedure_continuation_projection(
                &workspace.icfg_provider(),
                &target,
                &mut semantic_budget,
                &mut CfgAlgorithmBudget::default(),
                &cancellation,
            )
        });
        for (formal_sink, spec) in plan.sinks() {
            let Some(&binding_index) = binding_by_key.get(spec.key()) else {
                continue;
            };
            let Some(formal) = formal_by_key.get(spec.key()) else {
                continue;
            };
            let (scope, termination) = certify_consumer_usage(ConsumerClosureInput {
                workspace,
                source_snapshot_sha256: &snapshot.sha256,
                source_hashes: &hashes,
                plan: &plan,
                result: &result,
                discovered: &closure,
                evaluation_inputs: &evaluation_inputs,
                inventory: &inventory,
                derivation,
                continuations: continuations.as_ref(),
                formal,
                formal_sink,
                binding_index,
                schema_id: &bindings[binding_index].schema_symbol_id,
                producer_returns: &producer_returns,
                cancellation: &cancellation,
            });
            if let Some(termination) = termination {
                evidence.stop(termination);
                return Ok(evidence);
            }
            evidence.consumer_scopes.push(scope);
        }
        evidence.producer_return_inventories.extend(producer_returns.iter().map(|family| {
            let mut row = family.render(Some(&plan));
            row["root"] = json!(root_declaration.fq_name_str());
            row["plan_fingerprint"] = json!(plan.public_fingerprint().to_string());
            row
        }));
        // Record the raw native outcome before MAY filtering or witness
        // deduplication. Unproven meetings are still Reached, and an absent
        // retained witness is never a negative reachability proof.
        let source_inventory = plan
            .sources()
            .map(|(id, spec)| {
                let producer = producer_by_key.get(spec.key());
                json!({
                    "source_id": id.get(),
                    "source": point_anchor(spec.point(), &hashes),
                    "producer": producer.map(|row| row.0),
                    "schema_symbol_id": producer.map(|row| row.1),
                    "origin_kind": if producer.is_some_and(|row| row.4) {
                        "NATIVE_RETURN_LITERAL"
                    } else {
                        "SOURCE_BOUND_MODULE_ARGUMENT"
                    },
                    "phase": format!("{:?}", spec.phase()),
                })
            })
            .collect::<Vec<_>>();
        let sink_outcomes = plan
            .sinks()
            .map(|(id, spec)| {
                let call_argument = call_argument_by_key.get(spec.key());
                let observation = observation_by_key.get(spec.key());
                let binding_index = binding_by_key
                    .get(spec.key())
                    .copied()
                    .or_else(|| call_argument.map(|(binding, _)| *binding));
                let (status, meetings) = match result.sink_outcome(id) {
                    ValueFlowSinkOutcome::Reached(meetings) => (
                        "REACHED",
                        meetings
                            .iter()
                            .map(|meeting| {
                                json!({
                                    "source_id": meeting.source().get(),
                                    "may_status": format!("{:?}", meeting.may_status()),
                                    "proven_complete_path": meeting.path_qualities().iter()
                                        .any(|quality| quality.is_proven() && quality.is_complete()),
                                })
                            })
                            .collect::<Vec<_>>(),
                    ),
                    ValueFlowSinkOutcome::NotReached => ("NOT_REACHED", Vec::new()),
                    ValueFlowSinkOutcome::Inconclusive => ("INCONCLUSIVE", Vec::new()),
                };
                json!({
                    "sink_id": id.get(),
                    "source": point_anchor(spec.point(), &hashes),
                    "binding_index": binding_index,
                    "schema_symbol_id": binding_index.map(|index| &bindings[index].schema_symbol_id),
                    "call_site": call_argument.map(|(_, site)| site),
                    "observation": observation.map(|row| &row.source),
                    "kind": if call_argument_by_key.contains_key(spec.key()) {
                        "CALL_ARGUMENT_BINDING"
                    } else {
                        observation.map(|row| row.kind).unwrap_or("FORMAL_ENTRY")
                    },
                    "phase": format!("{:?}", spec.phase()),
                    "native_outcome": status,
                    "meetings": meetings,
                })
            })
            .collect::<Vec<_>>();
        evidence.native_queries.push(json!({
            "plan_fingerprint": plan.public_fingerprint().to_string(),
            "root_procedure_id": brokk_bifrost_flow::flow_state::procedure_wire_id(plan.root()),
            "root_declaration_id": root_declaration.declaration_id().to_string(),
            "root": root_declaration.fq_name_str(),
            "scope": "EXPLICIT_VALUE_FLOW_ENDPOINTS",
            "native_complete": result.is_complete(),
            "termination": format!("{:?}", result.result().termination()),
            "proven_by_authored_summaries": result.is_proven_by_authored_summaries(),
            "authored_arm_closure_count": result.authored_arm_closures().len(),
            "closure_truncated": closure.truncated,
            "skipped_procedure_count": closure.skipped.len(),
            "boundary_count": closure.boundaries.len(),
            "sources": source_inventory,
            "producer_return_inventory": producer_returns.iter().map(|family| family.render(Some(&plan))).collect::<Vec<_>>(),
            "sinks": sink_outcomes,
        }));
        for meeting in result.meetings() {
            if meeting.may_status() != ValueFlowMayStatus::Proven {
                continue;
            }
            let (Some(source), Some(sink)) =
                (plan.source(meeting.source()), plan.sink(meeting.sink()))
            else {
                continue;
            };
            let endpoint = binding_by_key
                .get(sink.key())
                .map(|&binding| (binding, None))
                .or_else(|| {
                    call_argument_by_key
                        .get(sink.key())
                        .map(|(binding, call_site)| (*binding, Some(call_site)))
                });
            let Some((fqn, schema_id, origin, source, from_return)) =
                producer_by_key.get(source.key())
            else {
                continue;
            };
            let observation = observation_by_key.get(sink.key());
            if endpoint.is_none() && observation.is_none() {
                continue;
            }
            let binding = endpoint.map(|(binding, _)| binding);
            let call_site = endpoint.and_then(|(_, call_site)| call_site);
            if binding.is_some_and(|binding| *schema_id != bindings[binding].schema_symbol_id) {
                continue;
            }
            let id = (
                (*fqn).to_owned(),
                binding,
                *origin,
                observation
                    .map(|row| format!("{}:{}", row.kind, row.source))
                    .or_else(|| call_site.map(|site| site["actual_argument"].to_string())),
            );
            if seen.contains(&id) {
                continue;
            }
            let Some(quality) = meeting
                .path_qualities()
                .iter()
                .filter(|quality| quality.is_proven())
                .max_by_key(|quality| quality.is_complete())
            else {
                continue;
            };
            let Ok(witness) = result.source_witness_for_meeting(
                meeting,
                quality,
                WitnessReconstructionLimits::default(),
            ) else {
                evidence
                    .open_reasons
                    .insert("Bifrost witness reconstruction incomplete".to_owned());
                continue;
            };
            if witness.truncation_cause().is_some() || witness.steps().is_empty() {
                evidence
                    .open_reasons
                    .insert("Bifrost value witness was not retained completely".to_owned());
                continue;
            }
            let steps = witness
                .steps()
                .iter()
                .map(|step| {
                    Some(json!({
                        "kind": format!("{:?}", step.kind()),
                        "source": point_anchor(step.source(), &hashes)?,
                        "target": match step.target() {
                            Some(target) => Some(point_anchor(target, &hashes)?),
                            None => None,
                        },
                        "proof": format!("{:?}", step.proof()),
                        "completeness": format!("{:?}", step.completeness()),
                    }))
                })
                .collect::<Option<Vec<_>>>();
            if let Some(steps) = steps {
                let native_path_proven = witness.quality().is_proven();
                if !native_path_proven {
                    evidence
                        .open_reasons
                        .insert("source witness includes an unproven caller prefix".to_owned());
                }
                let identity_path_closed = native_path_proven
                    && witness.quality().is_complete()
                    && witness.steps().iter().all(|step| {
                        step.proof() == &ProofStatus::Proven
                            && step.completeness() == &EvidenceCompleteness::Complete
                    });
                // This describes identity/dispatch on one retained route.
                // It does not establish all-path MUST or close other roots.
                let unique_native_return_path = *from_return
                    && identity_path_closed
                    && witness.steps().iter().any(|step| {
                        step.kind() == SummaryWitnessStepKind::Edge(IcfgEdgeKind::NormalReturn)
                    })
                    && witness
                        .steps()
                        .iter()
                        .filter(|step| {
                            matches!(
                                step.kind(),
                                SummaryWitnessStepKind::Edge(
                                    IcfgEdgeKind::Call | IcfgEdgeKind::NormalReturn
                                )
                            )
                        })
                        .all(|step| {
                            step.origin().is_some_and(|origin| {
                                closure
                                    .coverage
                                    .get(&origin.durable_key())
                                    .is_some_and(|site| {
                                        !site.has_uncovered_boundary
                                            && !site.truncated
                                            && site.entered.len() == 1
                                            && matches!(
                                                site.dispatch,
                                                DispatchStatus::Resolved {
                                                    status: SemanticInputStatus::Complete,
                                                    coverage: CandidateCoverage::Exhaustive,
                                                }
                                            )
                                            && site.bindings.as_slice()
                                                == [BindingCoverage::Answered {
                                                    status: SemanticInputStatus::Complete,
                                                }]
                                    })
                            })
                        });
                seen.insert(id);
                if let Some(observation) = observation {
                    if native_path_proven {
                        evidence.observations.push(json!({
                            "producer": fqn,
                            "consumer": consumer.fq_name_str(),
                            "proof": "SOURCE_BOUND_MAY",
                            "boundary": {
                                "kind": if observation.kind == "CALL_ARGUMENT_BINDING" {
                                    "CALL_ARGUMENT_OBSERVATION"
                                } else { observation.kind },
                                "native_observation_kind": observation.kind,
                                "path": observation.source["path"],
                                "source_sha256": observation.source["source_sha256"],
                                "line": observation.source["line"],
                                "column": observation.source["column"],
                                "observation": observation.source,
                            },
                            "value_flow": {
                                "source": source,
                                "steps": steps,
                                "native_path_proven": native_path_proven,
                                "identity_path_closed": identity_path_closed,
                                "unique_native_return_path": unique_native_return_path,
                            },
                        }));
                    }
                    continue;
                }
                let Some(binding) = binding else { continue };
                let path = ProducerPath {
                    producer: (*fqn).to_owned(),
                    binding,
                    source: source.clone(),
                    steps,
                    native_path_proven,
                    identity_path_closed,
                    unique_native_return_path,
                };
                if let Some(call_site) = call_site {
                    evidence.call_arguments.push(CallArgumentUsage {
                        path,
                        call_site: call_site.clone(),
                    });
                } else {
                    evidence.paths.push(path);
                }
            }
        }
    }
    if !request_is_active(&cancellation) || semantic_budget.first_refusal().is_some() {
        evidence.stop(if cancellation.is_cancelled() { QueryTermination::Cancelled } else {
            QueryTermination::BudgetExhausted("native contract semantic request stopped".to_owned())
        });
    }
    Ok(evidence)
}
