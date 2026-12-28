//! Source-bound written callers and callable references, separate from runtime entry.

#[cfg(feature = "flow")]
use std::cell::OnceCell;
use std::cell::RefCell;
use std::collections::{BTreeMap, BTreeSet};
use std::sync::Arc;

use brokk_bifrost_analysis::analyzer::semantic::{
    DispatchOracle, EvidenceCompleteness, ProcedureHandle, ProofStatus, SemanticArtifact,
    SemanticOutcome, SemanticRequest, SourceMappingKind, StableDigest, ValueId,
};
#[cfg(feature = "flow")]
use brokk_bifrost_analysis::analyzer::semantic::{
    CallableTarget, CallableTargetResolution, SemanticEffect, SemanticValueKind,
};
use brokk_bifrost_analysis::analyzer::usages::UsageQueryCompletion;
use brokk_bifrost_analysis::analyzer::structural::reference_edges::SelectedInverseEdgeCache;
use brokk_bifrost_analysis::analyzer::{CodeUnit, IAnalyzer, ProjectFile, Range};
use brokk_bifrost_core::analyzer::usages::model::{
    FuzzyResult, UsageHit, UsageHitKind, UsageProof, UsageProofAuthority,
};
#[cfg(feature = "flow")]
use brokk_bifrost_flow::flow_state::{
    FileFlowState, FlowRelation, FlowStateAxis, FlowStateRequest, FlowSubject, SameEvaluationAnswer,
    StateEventClass,
    flow_state_for_materialized_procedure,
};
use rqg_graph::provenance::CoverageScope;
use rqg_graph::semantic_source::SemanticSourceEvidence;
use rqg_graph::{FactsAdapter, SourceSnapshot, WorkspaceAnalyzer};
use serde::Serialize;
use serde_json::Value;

use crate::contract_evidence_cli::procedure_for_declaration;

mod written_invocations;
use written_invocations::WrittenInvocationCoverage;

#[derive(Serialize)]
pub(crate) struct EntryCoverage {
    declaration_id: String,
    source_path: String,
    source_sha256: Option<String>,
    source_snapshot_sha256: String,
    written_caller_inventory: &'static str,
    /// The native inverse covers written source only.
    written_caller_scope: Option<CoverageScope>,
    callable_argument_references: Vec<CallableArgumentReference>,
    reference_invocations: Option<ReferenceInvocations>,
    pub(crate) written_invocation_coverage: WrittenInvocationCoverage,
    /// A negative or unknown language hook leaves external entry open.
    pub(crate) implicit_runtime_entry: Option<bool>,
    entry_inventory: &'static str,
    open_reasons: Vec<&'static str>,
}

#[derive(Serialize)]
struct CallableArgumentReference {
    source_path: String,
    source_sha256: String,
    enclosing_declaration_id: String,
    source_range: Value,
    call_range: Value,
    argument_position: usize,
}

#[derive(Serialize)]
struct ReferenceInvocations {
    /// Counts refer to the native reference query, independently of call
    /// inventory and runtime entry coverage.
    native_reference_query_complete: bool,
    proven_reference_count: usize,
    unclassified_reference_count: usize,
    sites: Vec<WrittenInvocation>,
}

#[derive(Clone, Serialize)]
struct WrittenInvocation {
    source_path: String,
    source_sha256: String,
    caller_declaration_id: String,
    caller_qualified_name: String,
    call_range: Value,
    dispatch_coverage: &'static str,
    #[serde(skip)]
    dispatch_outcome_complete: bool,
    #[serde(skip)]
    caller_procedure_id: String,
    #[serde(skip)]
    target_procedure_id: String,
    #[serde(skip)]
    call_site_id: u32,
    #[serde(skip)]
    exact_call_range: Range,
}

pub(crate) struct EntryReferences {
    pub(crate) hits: Vec<UsageHit>,
    complete: bool,
    admission_complete: bool,
    completion: UsageQueryCompletion,
    candidate_files_truncated: bool,
    source_bytes_truncated: bool,
    result_truncated: bool,
    max_files: usize,
    max_references: usize,
}

/// Reuse the native reference index even for languages whose caller inventory
/// is open. A reference proves identity at a site, never invocation.
pub(crate) fn entry_references(
    analyzer: &dyn IAnalyzer,
    target: &CodeUnit,
    max_files: usize,
    max_references: usize,
) -> Option<EntryReferences> {
    let references = FactsAdapter::new(analyzer).references(
        std::slice::from_ref(target),
        max_files,
        max_references,
    );
    project_entry_references(&references, max_files, max_references)
}

pub(crate) fn project_entry_references(
    references: &brokk_bifrost_analysis::analyzer::usages::QueryResult,
    max_files: usize,
    max_references: usize,
) -> Option<EntryReferences> {
    if references.proof_authority != UsageProofAuthority::Native
        || references.graph_failure.is_some()
    {
        return None;
    }
    let admission_complete = matches!(references.completion, UsageQueryCompletion::Complete)
        && !references.candidate_files_truncated
        && !references.source_bytes_truncated
        && matches!(&references.result, FuzzyResult::Success { .. } | FuzzyResult::Incomplete { .. });
    let complete = admission_complete
        && matches!(&references.result, FuzzyResult::Success {
            unproven_total_by_overload, ..
        } if unproven_total_by_overload.is_empty());
    Some(EntryReferences {
        complete,
        admission_complete,
        completion: references.completion,
        candidate_files_truncated: references.candidate_files_truncated,
        source_bytes_truncated: references.source_bytes_truncated,
        result_truncated: matches!(&references.result, FuzzyResult::TooManyCallsites { .. }),
        max_files,
        max_references,
        hits: references
            .result
            .all_hits()
            .into_iter()
            .filter(|hit| hit.proof == UsageProof::Proven)
            .collect(),
    })
}

struct ReferenceProcedure {
    handle: ProcedureHandle,
    source_sha256: String,
    #[cfg(feature = "flow")]
    materialization: SemanticOutcome<Arc<SemanticArtifact>>,
    #[cfg(feature = "flow")]
    flow: OnceCell<FileFlowState>,
}

pub(crate) struct EntryEvidence<'a> {
    workspace: &'a WorkspaceAnalyzer,
    snapshot: &'a SourceSnapshot,
    source: SemanticSourceEvidence<'a>,
    selected_inverse: RefCell<SelectedInverseEdgeCache>,
}

impl<'a> EntryEvidence<'a> {
    pub(crate) fn new(
        workspace: &'a WorkspaceAnalyzer,
        snapshot: &'a SourceSnapshot,
        cancellation: &'a brokk_bifrost_core::cancellation::CancellationToken,
    ) -> Self {
        Self {
            workspace,
            snapshot,
            source: SemanticSourceEvidence::new(workspace, cancellation),
            selected_inverse: RefCell::new(SelectedInverseEdgeCache::default()),
        }
    }

    pub(crate) fn coverage(
        &self,
        target: &CodeUnit,
        written_caller_inventory: &'static str,
        written_caller_complete: bool,
        references: Option<&EntryReferences>,
        request: &mut SemanticRequest<'_>,
    ) -> (EntryCoverage, BTreeSet<CodeUnit>) {
        let file = target.source();
        let path = file.rel_path().to_string_lossy().replace('\\', "/");
        let indexed_source = self.indexed_hash(file, &path);
        let mut open_reasons = vec!["external_and_reflective_entries_not_certified"];
        let implicit_runtime_entry = if indexed_source.is_some() {
            rqg_graph::language_support(file.language())
                .and_then(|support| support.implicit_entry_point(self.workspace.analyzer(), target))
        } else {
            open_reasons.push("entry_source_snapshot_unverified");
            None
        };
        if implicit_runtime_entry.is_none() {
            open_reasons.push("implicit_entry_not_certified_by_provider");
        }
        let mut callable_argument_references = Vec::new();
        let mut callers = BTreeSet::new();
        let reference_invocations = references.map(|references| {
            let target_procedure = indexed_source
                .as_ref()
                .and_then(|source| self.indexed_procedure(target, source, request));
            let mut sites = BTreeMap::new();
            let mut procedures = BTreeMap::new();
            #[cfg(feature = "flow")]
            let mut flow_request = FlowStateRequest::new(request.cancellation);
            let mut proven_reference_count = 0;
            let mut unclassified_reference_count = 0;
            for hit in references
                .hits
                .iter()
                .filter(|hit| hit.kind == UsageHitKind::Reference)
            {
                proven_reference_count += 1;
                if &hit.file != hit.enclosing.source() {
                    unclassified_reference_count += 1;
                    continue;
                }
                let caller = procedures
                    .entry(hit.enclosing.clone())
                    .or_insert_with(|| self.reference_procedure(hit, request));
                let Some(caller) = caller else {
                    unclassified_reference_count += 1;
                    continue;
                };
                let hash = &caller.source_sha256;
                if let Some(reference) = Self::callable_argument(hit, &caller.handle, hash) {
                    callable_argument_references.push(reference);
                } else if let Some((invocations, unaccounted)) =
                    target_procedure.as_ref().and_then(|(target, _)| {
                        let invocations = self
                            .written_invocation(hit, &caller.handle, hash, target, request)
                            .map(|direct| (vec![direct], false));
                        #[cfg(feature = "flow")]
                        let invocations = invocations.or_else(|| {
                            self.alias_invocations(hit, caller, target, request, &mut flow_request)
                        });
                        invocations
                    })
                {
                    callers.insert(hit.enclosing.clone());
                    if unaccounted {
                        unclassified_reference_count += 1;
                    }
                    for (id, site) in invocations {
                        sites.insert((hit.enclosing.clone(), id), site);
                    }
                } else {
                    unclassified_reference_count += 1;
                }
            }
            ReferenceInvocations {
                native_reference_query_complete: references.complete,
                proven_reference_count,
                unclassified_reference_count,
                sites: sites.into_values().collect(),
            }
        });
        if !callable_argument_references.is_empty() {
            open_reasons.push("callable_passed_as_argument");
        }
        let unclassified_references = reference_invocations
            .as_ref()
            .is_some_and(|references| references.unclassified_reference_count != 0);
        if unclassified_references {
            open_reasons.push("unclassified_callable_reference");
        }
        let snapshot_scope = &self.snapshot.coverage;
        let written_caller_scope = (written_caller_complete
            && !unclassified_references
            && indexed_source.is_some()
            && callable_argument_references.is_empty()
            && snapshot_scope.listing_complete
            && snapshot_scope.omitted_files == 0
            && snapshot_scope.scope == CoverageScope::WholeWorkspace)
            .then_some(CoverageScope::WholeWorkspace);
        let (written_invocation_coverage, written_callers) = self.written_invocations(
            target,
            indexed_source.as_deref(),
            references,
            reference_invocations.as_ref(),
            request,
        );
        callers.extend(written_callers);
        (
            EntryCoverage {
                declaration_id: target.declaration_id().to_string(),
                source_path: path,
                source_sha256: indexed_source,
                source_snapshot_sha256: self.snapshot.sha256.clone(),
                written_caller_inventory,
                written_caller_scope,
                callable_argument_references,
                reference_invocations,
                written_invocation_coverage,
                implicit_runtime_entry,
                entry_inventory: "open",
                open_reasons,
            },
            callers,
        )
    }

    fn indexed_hash(&self, file: &ProjectFile, path: &str) -> Option<String> {
        let analyzer = self.workspace.analyzer();
        let index = self
            .snapshot
            .files
            .binary_search_by(|record| record.path.as_str().cmp(path))
            .ok()?;
        let expected = &self.snapshot.files[index].sha256;
        let current = analyzer.project().read_file_snapshot(file).ok()?;
        let source = std::str::from_utf8(current.bytes()).ok()?;
        (StableDigest::sha256(current.bytes()).to_string() == *expected
            && analyzer.indexed_source_matches(file, source))
        .then(|| expected.clone())
    }

    fn indexed_procedure(
        &self,
        unit: &CodeUnit,
        expected_hash: &str,
        request: &mut SemanticRequest<'_>,
    ) -> Option<(ProcedureHandle, SemanticOutcome<Arc<SemanticArtifact>>)> {
        let outcome = self
            .workspace
            .materialize_program_semantics(unit.source(), request)
            .ok()?;
        let artifact = outcome.available_value()?;
        if self.source.sha256(artifact)? != expected_hash {
            return None;
        }
        let procedure = procedure_for_declaration(self.workspace.analyzer(), artifact, unit)?;
        Some((procedure, outcome))
    }

    fn reference_procedure(
        &self,
        hit: &UsageHit,
        request: &mut SemanticRequest<'_>,
    ) -> Option<ReferenceProcedure> {
        let relative = hit.file.rel_path().to_string_lossy().replace('\\', "/");
        let source_sha256 = self.indexed_hash(&hit.file, &relative)?;
        let indexed = self.indexed_procedure(&hit.enclosing, &source_sha256, request)?;
        Some(ReferenceProcedure {
            handle: indexed.0,
            source_sha256,
            #[cfg(feature = "flow")]
            materialization: indexed.1,
            #[cfg(feature = "flow")]
            flow: OnceCell::new(),
        })
    }

    fn written_invocation(
        &self,
        hit: &UsageHit,
        caller: &ProcedureHandle,
        source_sha256: &str,
        target: &ProcedureHandle,
        request: &mut SemanticRequest<'_>,
    ) -> Option<(u32, WrittenInvocation)> {
        let semantics = caller.semantics();
        let mut matches = semantics.call_sites().iter().filter(|row| {
            let Some(range) = Self::exact_value_range(caller, row.callee) else {
                return false;
            };
            // A qualified callee can contain the referenced member token.
            range.start_byte <= hit.start_offset && hit.end_offset <= range.end_byte
        });
        let (Some(site), None) = (matches.next(), matches.next()) else {
            return None;
        };
        self.proven_invocation(
            hit,
            caller,
            source_sha256,
            target,
            site,
            (hit.start_offset, hit.end_offset),
            request,
        )
    }

    #[cfg(feature = "flow")]
    fn alias_invocations(
        &self,
        hit: &UsageHit,
        caller: &ReferenceProcedure,
        target: &ProcedureHandle,
        request: &mut SemanticRequest<'_>,
        flow_request: &mut FlowStateRequest<'_>,
    ) -> Option<(Vec<(u32, WrittenInvocation)>, bool)> {
        let handle = &caller.handle;
        let semantics = handle.semantics();
        let target_key = target.durable_key();
        // Anchor the reference in an exact native callable value. An argument,
        // expression yielding another value or merely overlapping statement
        // is insufficient to seed the local alias proof.
        let mut values = BTreeSet::new();
        for event in semantics.points().iter().flat_map(|point| &point.events) {
            let SemanticEffect::CallableReference { result, callable } = &event.effect else {
                continue;
            };
            let CallableTargetResolution::Proven(CallableTarget::Local(id)) = &callable.targets
            else {
                continue;
            };
            if Self::exact_value_range(handle, *result).is_some_and(|range| {
                range.start_byte <= hit.start_offset && hit.end_offset <= range.end_byte
            }) && [event.evidence, callable.target_evidence]
                .into_iter()
                .all(|id| {
                    semantics.evidence_row(id).is_some_and(|evidence| {
                        evidence.proof == ProofStatus::Proven
                            && evidence.completeness == EvidenceCompleteness::Complete
                    })
                })
                && handle
                    .artifact()
                    .procedure_handle(*id)
                    .is_some_and(|procedure| procedure.durable_key() == target_key)
            {
                values.insert(*result);
            }
        }
        let mut values = values.into_iter();
        let (Some(root_value), None) = (values.next(), values.next()) else {
            return None;
        };
        let flow = caller.flow.get_or_init(|| {
            flow_state_for_materialized_procedure(
                self.workspace,
                &hit.file,
                caller.materialization.clone(),
                handle,
                flow_request,
            )
        });
        let state = flow
            .procedures
            .iter()
            .find(|row| row.procedure == handle.id())?;
        if ![
            FlowStateAxis::BindingEvents,
            FlowStateAxis::ReachingRelation,
            FlowStateAxis::DominanceRelation,
        ]
        .into_iter()
        .all(|axis| state.completeness.covers(axis))
        {
            return None;
        }
        let roots = state.events.iter().filter(|event| {
            event.event_class == StateEventClass::Establish
                && event.value == root_value
                && matches!(
                    &event.subject,
                    FlowSubject::Binding { value }
                        if semantics.value(*value).is_some_and(|row| row.kind == SemanticValueKind::Local)
                )
                && event.site.file == hit.file
                && event.site.range.start_byte <= hit.start_offset
                && hit.end_offset <= event.site.range.end_byte
        }).map(|event| event.event).collect::<Vec<_>>();
        let [root] = roots[..] else {
            return None;
        };
        let aliases = state.exact_local_value_alias_closure(handle, &[root]);
        let mut accounted_reads = BTreeSet::new();
        let mut sites = Vec::new();
        let mut unaccounted = aliases.proof_open
            || !aliases.uncertain_reads.is_empty()
            || !aliases.uncertain_transfers.is_empty()
            || !aliases.unclosed_transfers.is_empty();
        for site in semantics.call_sites() {
            let Some(range) = Self::exact_value_range(handle, site.callee) else {
                continue;
            };
            let mut reads = state.events.iter().filter(|event| {
                event.event_class == StateEventClass::Read
                    && event.read_cause.is_none()
                    && event.value == site.callee
                    && event.site.file == hit.file
                    && event.site.range == range
                    && matches!(event.subject, FlowSubject::Binding { .. })
            });
            let (Some(read), None) = (reads.next(), reads.next()) else {
                continue;
            };
            let Some(witness) =
                state.exact_local_alias_read_identity_witness(handle, &aliases, read.event)
            else {
                continue;
            };
            if witness.first() != Some(&root) {
                continue;
            }
            match self.proven_invocation(
                hit,
                handle,
                &caller.source_sha256,
                target,
                site,
                (range.start_byte, range.end_byte),
                request,
            ) {
                Some(invocation) => {
                    accounted_reads.insert(read.event);
                    sites.push(invocation);
                }
                None => unaccounted = true,
            }
        }
        // A native same-evaluation proof can account for a read that only
        // transfers the value to another establishment in this closure.
        if !unaccounted {
            for relation in &state.relations {
                let read = relation.target_event;
                let establishment = relation.source_event;
                if relation.relation == FlowRelation::SameEvaluation
                    && establishment != root
                    && aliases.establishments.contains(&establishment)
                    && aliases.reads.contains(&read)
                    && !accounted_reads.contains(&read)
                    && matches!(
                        state.read_feeds_establishment(handle, read, establishment),
                        SameEvaluationAnswer::Closed
                    )
                {
                    accounted_reads.insert(read);
                }
            }
            unaccounted = aliases.reads.iter().any(|read| !accounted_reads.contains(read));
        }
        (!sites.is_empty()).then_some((sites, unaccounted))
    }

    fn proven_invocation(
        &self,
        hit: &UsageHit,
        caller: &ProcedureHandle,
        source_sha256: &str,
        target: &ProcedureHandle,
        site: &brokk_bifrost_analysis::analyzer::semantic::ir::SemanticCallSite,
        source_offsets: (usize, usize),
        request: &mut SemanticRequest<'_>,
    ) -> Option<(u32, WrittenInvocation)> {
        let semantics = caller.semantics();
        let path = caller.artifact().key().path().as_str();
        let call = caller.call_site_handle(site.id)?;
        let oracle = self.workspace.semantic_oracle_provider();
        let outcome = oracle.resolve_call(&call, request).ok()?;
        let dispatch = outcome.available_value()?;
        let key = target.durable_key();
        if !dispatch.candidates().iter().any(|candidate| {
            candidate.target().durable_key() == key
                && candidate.proof() == &ProofStatus::Proven
                && candidate.completeness() == &EvidenceCompleteness::Complete
        }) {
            return None;
        }
        let mapping = semantics.source_mapping(site.source)?;
        if mapping.kind != SourceMappingKind::Exact || mapping.locator.path().as_str() != path {
            return None;
        }
        let span = mapping.locator.anchor().span();
        if span.start_byte() as usize > source_offsets.0
            || (span.end_byte() as usize) < source_offsets.1
        {
            return None;
        }
        Some((
            site.id.get(),
            WrittenInvocation {
                source_path: path.to_owned(),
                source_sha256: source_sha256.to_owned(),
                caller_declaration_id: hit.enclosing.declaration_id().to_string(),
                caller_qualified_name: hit.enclosing.fq_name_str().to_owned(),
                call_range: crate::source_span_record(span),
                dispatch_coverage: dispatch.coverage().label(),
                dispatch_outcome_complete: outcome.is_complete(),
                caller_procedure_id: brokk_bifrost_analysis::analyzer::semantic::SemanticProcedureReference::public_digest_for(
                    caller.artifact().key(), caller.semantics().locator(),
                ).to_string(),
                target_procedure_id: brokk_bifrost_analysis::analyzer::semantic::SemanticProcedureReference::public_digest_for(
                    target.artifact().key(), target.semantics().locator(),
                ).to_string(),
                call_site_id: site.id.get(),
                exact_call_range: Range {
                    start_byte: span.start_byte() as usize,
                    end_byte: span.end_byte() as usize,
                    start_line: span.start().line() as usize + 1,
                    end_line: span.end().line() as usize + 1,
                },
            },
        ))
    }

    fn exact_value_range(procedure: &ProcedureHandle, value: ValueId) -> Option<Range> {
        let semantics = procedure.semantics();
        let mapping = semantics.source_mapping(semantics.value(value)?.source)?;
        let path = procedure.artifact().key().path().as_str();
        if mapping.kind != SourceMappingKind::Exact || mapping.locator.path().as_str() != path {
            return None;
        }
        let span = mapping.locator.anchor().span();
        Some(Range {
            start_line: span.start().line() as usize + 1,
            end_line: span.end().line() as usize + 1,
            start_byte: span.start_byte() as usize,
            end_byte: span.end_byte() as usize,
        })
    }

    fn callable_argument(
        hit: &UsageHit,
        procedure: &ProcedureHandle,
        source_sha256: &str,
    ) -> Option<CallableArgumentReference> {
        let path = procedure.artifact().key().path().as_str();
        let semantics = procedure.semantics();
        // The argument value and the native reference must share exact bytes.
        // In particular, a direct callee token or a reference within an
        // expression that computes a different value cannot be joined here.
        let argument_sites = semantics.call_sites().iter().flat_map(|call| {
            call.arguments
                .iter()
                .enumerate()
                .filter_map(move |(position, argument)| {
                    let range = Self::exact_value_range(procedure, argument.value)?;
                    (range.start_byte == hit.start_offset && range.end_byte == hit.end_offset)
                        .then_some((call, position))
                })
        });
        let mut argument_sites = argument_sites;
        let (Some((call, argument_position)), None) =
            (argument_sites.next(), argument_sites.next())
        else {
            return None;
        };
        let mapping = semantics.source_mapping(call.source)?;
        if mapping.kind != SourceMappingKind::Exact || mapping.locator.path().as_str() != path {
            return None;
        }
        let span = mapping.locator.anchor().span();
        if span.start_byte() as usize > hit.start_offset
            || (span.end_byte() as usize) < hit.end_offset
        {
            return None;
        }
        Some(CallableArgumentReference {
            source_path: path.to_owned(),
            source_sha256: source_sha256.to_owned(),
            enclosing_declaration_id: hit.enclosing.declaration_id().to_string(),
            source_range: crate::source_range(&Range {
                start_line: hit.line,
                end_line: hit.line,
                start_byte: hit.start_offset,
                end_byte: hit.end_offset,
            }),
            call_range: crate::source_range(&Range {
                start_line: span.start().line() as usize + 1,
                end_line: span.end().line() as usize + 1,
                start_byte: span.start_byte() as usize,
                end_byte: span.end_byte() as usize,
            }),
            argument_position,
        })
    }
}
