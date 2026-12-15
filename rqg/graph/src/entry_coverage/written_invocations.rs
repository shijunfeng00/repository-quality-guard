//! 组合原生逆向清单、源码身份与逐站派发，认证明确的书面调用域。

use std::collections::{BTreeMap, BTreeSet};

use brokk_bifrost_analysis::analyzer::multi_analyzer::resolve_analyzer;
use brokk_bifrost_analysis::analyzer::semantic::SemanticRequest;
use brokk_bifrost_analysis::analyzer::structural::selected_inverse::SelectedInverseFailure;
use brokk_bifrost_analysis::analyzer::usages::UsageQueryCompletion;
use brokk_bifrost_analysis::analyzer::{CodeUnit, ProjectFile, Range};
use brokk_bifrost_core::analyzer::Language;
use brokk_bifrost_core::analyzer::usages::model::{UsageHit, UsageHitKind, UsageProof};
use brokk_bifrost_python_analysis::analyzer::PythonAnalyzer;
#[cfg(feature = "flow")]
use brokk_bifrost_flow::flow_state::FlowStateRequest;
use rqg_graph::provenance::CoverageScope;
use serde::Serialize;
use serde_json::Value;

use super::{EntryCoverage, EntryEvidence, EntryReferences, ReferenceInvocations, WrittenInvocation};

/// 只覆盖选定原生绑定环境中的显式源码引用，不声明运行时入口完整。
#[derive(Serialize)]
pub(crate) struct WrittenInvocationCoverage {
    domain: &'static str,
    status: &'static str,
    closed_empty: bool,
    source_snapshot_sha256: String,
    target_declaration_id: String,
    target_source_sha256: Option<String>,
    native_reference_query_complete: bool,
    native_reference_admission_complete: bool,
    reference_query_completion: &'static str,
    candidate_files_truncated: bool,
    source_bytes_truncated: bool,
    result_truncated: bool,
    max_files: Option<usize>,
    max_references: Option<usize>,
    execution: InvocationExecution,
    native_inverse_complete: bool,
    native_generation: Option<u64>,
    reference_count: usize,
    non_invocation_binding_count: usize,
    excluded_import_alias_bindings: Vec<ImportAliasBinding>,
    sites: Vec<WrittenInvocation>,
    open_reasons: BTreeSet<&'static str>,
    native_diagnostics: Vec<String>,
    excluded_entry_domains: [&'static str; 3],
}

#[derive(Default, Serialize)]
struct InvocationExecution {
    cancelled: bool,
    soft_deadline_passed: bool,
    semantic_request_stopped: bool,
}

#[derive(Serialize)]
struct ImportAliasBinding {
    source_path: String,
    source_sha256: String,
    source_range: Value,
    native_role: &'static str,
    native_class: &'static str,
}

/// 供合同组合精确关联原生 plan/call 的只读位置，不以站点数量代替覆盖。
pub(crate) struct WrittenInvocationSite<'a> {
    pub(crate) target_declaration_id: &'a str,
    pub(crate) source_path: &'a str,
    pub(crate) source_sha256: &'a str,
    pub(crate) caller_declaration_id: &'a str,
    pub(crate) caller_procedure_id: &'a str,
    pub(crate) target_procedure_id: &'a str,
    pub(crate) call_site_id: u32,
    pub(crate) call_range: Range,
}

impl EntryCoverage {
    /// 外层合同查询后来失败时，保留已见站点但撤回本次请求的闭合声明。
    pub(crate) fn invalidate_after_query_stop(&mut self) {
        self.written_caller_inventory = "unknown";
        self.written_caller_scope = None;
        let coverage = &mut self.written_invocation_coverage;
        if coverage.status != "not_requested" { coverage.status = "open"; }
        coverage.closed_empty = false;
        coverage.execution.semantic_request_stopped = true;
        coverage.open_reasons.insert("enclosing_contract_query_stopped");
    }

    pub(crate) fn target_declaration_id(&self) -> &str {
        &self.declaration_id
    }

    /// 该判断不能关闭外部入口或整程序的 caller inventory。
    pub(crate) fn written_invocations_complete(&self) -> bool {
        self.written_invocation_coverage.status == "complete"
    }

    /// 调用次数不代表这些调用在运行时必然执行。
    pub(crate) fn written_invocation_count(&self) -> usize {
        self.written_invocation_coverage.sites.len()
    }

    pub(crate) fn written_invocation_sites(&self) -> impl Iterator<Item = WrittenInvocationSite<'_>> {
        self.written_invocation_coverage.sites.iter().map(|site| WrittenInvocationSite {
            target_declaration_id: &self.declaration_id,
            source_path: &site.source_path,
            source_sha256: &site.source_sha256,
            caller_declaration_id: &site.caller_declaration_id,
            caller_procedure_id: &site.caller_procedure_id,
            target_procedure_id: &site.target_procedure_id,
            call_site_id: site.call_site_id,
            call_range: site.exact_call_range,
        })
    }
}

impl EntryEvidence<'_> {
    pub(super) fn written_invocations(
        &self,
        target: &CodeUnit,
        target_hash: Option<&str>,
        references: Option<&EntryReferences>,
        known: Option<&ReferenceInvocations>,
        request: &mut SemanticRequest<'_>,
    ) -> (WrittenInvocationCoverage, BTreeSet<CodeUnit>) {
        let (mut coverage, callers) = self.derive_written_invocations(
            target, target_hash, references, known, request,
        );
        coverage.execution = InvocationExecution {
            cancelled: request.cancellation.is_cancelled(),
            soft_deadline_passed: request.cancellation.soft_deadline_passed(),
            semantic_request_stopped: request.stop_observed(),
        };
        if coverage.status != "not_requested"
            && (coverage.execution.cancelled
                || coverage.execution.soft_deadline_passed
                || coverage.execution.semantic_request_stopped)
        {
            coverage.status = "open";
            coverage.closed_empty = false;
            coverage.open_reasons.insert("semantic_request_stopped");
        }
        (coverage, callers)
    }

    fn derive_written_invocations(
        &self,
        target: &CodeUnit,
        target_hash: Option<&str>,
        references: Option<&EntryReferences>,
        known: Option<&ReferenceInvocations>,
        request: &mut SemanticRequest<'_>,
    ) -> (WrittenInvocationCoverage, BTreeSet<CodeUnit>) {
        let mut coverage = WrittenInvocationCoverage {
            domain: "selected_native_binding_references",
            status: "open",
            closed_empty: false,
            source_snapshot_sha256: self.snapshot.sha256.clone(),
            target_declaration_id: target.declaration_id().to_string(),
            target_source_sha256: target_hash.map(str::to_owned),
            native_reference_query_complete: references.is_some_and(|query| query.complete),
            native_reference_admission_complete: references.is_some_and(|query| query.admission_complete),
            reference_query_completion: references.map_or("not_requested", |query| match query.completion {
                UsageQueryCompletion::Complete => "complete",
                UsageQueryCompletion::Cancelled => "cancelled",
                UsageQueryCompletion::CandidateFilesBudgetExhausted => "candidate_files_budget_exhausted",
                UsageQueryCompletion::SourceBytesBudgetExhausted => "source_bytes_budget_exhausted",
            }),
            candidate_files_truncated: references.is_some_and(|query| query.candidate_files_truncated),
            source_bytes_truncated: references.is_some_and(|query| query.source_bytes_truncated),
            result_truncated: references.is_some_and(|query| query.result_truncated),
            max_files: references.map(|query| query.max_files),
            max_references: references.map(|query| query.max_references),
            execution: InvocationExecution::default(),
            native_inverse_complete: false,
            native_generation: None,
            reference_count: 0,
            non_invocation_binding_count: 0,
            excluded_import_alias_bindings: Vec::new(),
            sites: known.map_or_else(Vec::new, |known| known.sites.clone()),
            open_reasons: BTreeSet::new(),
            native_diagnostics: Vec::new(),
            excluded_entry_domains: [
                "external_runtime_entries",
                "reflection_and_unrepresented_implicit_invocations",
                "runtime_binding_mutations_outside_selected_environment",
            ],
        };
        let mut callers = BTreeSet::new();
        let Some(references) = references else {
            coverage.status = "not_requested";
            return (coverage, callers);
        };
        // 先尊重已有引擎的文件、结果和源字节预算；不另跑无预算的兜底枚举。
        if !references.admission_complete {
            coverage.open_reasons.insert("native_reference_query_incomplete");
            return (coverage, callers);
        }
        if request.stop_observed() {
            coverage.open_reasons.insert("semantic_request_stopped");
            return (coverage, callers);
        }
        let snapshot = &self.snapshot.coverage;
        if !snapshot.listing_complete
            || snapshot.omitted_files != 0
            || snapshot.scope != CoverageScope::WholeWorkspace
        {
            coverage.open_reasons.insert("source_snapshot_inventory_incomplete");
        }
        let target_procedure = target_hash
            .and_then(|hash| self.indexed_procedure(target, hash, request));
        let Some((target_procedure, _)) = target_procedure else {
            coverage.open_reasons.insert("target_procedure_snapshot_unverified");
            return (coverage, callers);
        };
        let analyzer = self.workspace.analyzer();
        let (inverse, binding_sites) = if target.source().language() == Language::Python {
            let Some(python) = resolve_analyzer::<PythonAnalyzer>(analyzer) else {
                coverage.open_reasons.insert("native_python_analyzer_unavailable");
                return (coverage, callers);
            };
            match python.written_invocation_references(
                target,
                references.max_files,
                references.max_references,
                request.cancellation,
            ) {
                Ok(Some(projected)) => projected,
                Ok(None) => {
                    coverage.open_reasons.insert("native_selected_inverse_unavailable");
                    return (coverage, callers);
                }
                Err(failure) => {
                    coverage.open_reasons.insert("native_selected_inverse_unavailable");
                    coverage.native_diagnostics.push(match failure {
                        SelectedInverseFailure::Unavailable(detail)
                        | SelectedInverseFailure::Stale(detail)
                        | SelectedInverseFailure::StoreError(detail) => detail,
                        SelectedInverseFailure::Cancelled => "原生书面调用域查询已停止".into(),
                    });
                    return (coverage, callers);
                }
            }
        } else if let Some(inverse) = self.selected_inverse.borrow_mut().inverse_for(
            analyzer, target, Some(request.cancellation),
        ) {
            (inverse, Vec::new())
        } else {
            coverage.open_reasons.insert("native_selected_inverse_unavailable");
            return (coverage, callers);
        };
        coverage.native_inverse_complete = inverse.completeness.is_complete();
        coverage.native_generation = Some(inverse.generation);
        if !coverage.native_inverse_complete {
            coverage.open_reasons.insert("native_selected_inverse_incomplete");
            coverage.native_diagnostics.push(format!("{:?}", inverse.completeness));
        }
        let generation = analyzer.project().analysis_generation();
        if inverse.generation != generation {
            coverage.open_reasons.insert("native_generation_mismatch");
        }
        let files = inverse.edges.iter().map(|edge| &edge.site.file).collect::<BTreeSet<_>>();
        if files.len() > references.max_files || inverse.edges.len() > references.max_references {
            coverage.open_reasons.insert("written_reference_budget_exhausted");
            return (coverage, callers);
        }
        let mut hashes = BTreeMap::<ProjectFile, Option<String>>::new();
        for (file, range) in binding_sites {
            let path = file.rel_path().to_string_lossy().replace('\\', "/");
            let Some(hash) = self.indexed_hash(&file, &path) else {
                coverage.open_reasons.insert("binding_source_snapshot_unverified");
                continue;
            };
            coverage.reference_count += 1;
            coverage.non_invocation_binding_count += 1;
            coverage.excluded_import_alias_bindings.push(ImportAliasBinding {
                source_path: path,
                source_sha256: hash,
                source_range: crate::source_range(&range),
                native_role: "import_alias",
                native_class: "non_reference",
            });
        }
        let mut procedures = BTreeMap::new();
        let mut sites = BTreeMap::new();
        #[cfg(feature = "flow")]
        let mut flow_request = FlowStateRequest::new(request.cancellation);
        // 原生 selected inverse 保留 self references；普通用途查询会隐藏它们。
        // 递归目标不能因外部用途列表为空而获得 closed_empty。
        for edge in inverse.edges {
            if request.stop_observed() {
                coverage.open_reasons.insert("semantic_request_stopped");
                break;
            }
            coverage.reference_count += 1;
            if edge.target.declaration_id() != target.declaration_id()
                || edge.generation != generation
            {
                coverage.open_reasons.insert("native_reference_identity_mismatch");
                continue;
            }
            let hash = hashes.entry(edge.site.file.clone()).or_insert_with(|| {
                let path = edge.site.file.rel_path().to_string_lossy().replace('\\', "/");
                self.indexed_hash(&edge.site.file, &path)
            });
            if hash.is_none() {
                coverage.open_reasons.insert("reference_source_snapshot_unverified");
                continue;
            }
            if edge.proof != UsageProof::Proven || edge.ambiguous_candidate {
                coverage.open_reasons.insert("native_reference_binding_unproven");
                continue;
            }
            // 只使用原生分类，不以名称、源码文本或诊断字符串推断调用角色。
            match edge.usage_kind {
                UsageHitKind::Import | UsageHitKind::Reexport | UsageHitKind::Definition => {
                    coverage.non_invocation_binding_count += 1;
                    continue;
                }
                UsageHitKind::Reference | UsageHitKind::SelfReceiver => {}
                UsageHitKind::DeclaredReference | UsageHitKind::OverrideDeclaration => {
                    coverage.open_reasons.insert("declared_or_overriding_reference_open");
                    continue;
                }
            }
            let Some(enclosing) = edge.site.enclosing else {
                coverage.open_reasons.insert("reference_caller_unavailable");
                continue;
            };
            if enclosing.source() != &edge.site.file {
                coverage.open_reasons.insert("reference_caller_source_mismatch");
                continue;
            }
            let hit = UsageHit {
                file: edge.site.file,
                line: edge.site.range.start_line,
                start_offset: edge.site.range.start_byte,
                end_offset: edge.site.range.end_byte,
                enclosing,
                confidence: 1.0,
                snippet: String::new(),
                kind: edge.usage_kind,
                proof: edge.proof,
                reason_kind: None,
                reference_kind: edge.reference_kind,
            };
            let caller = procedures.entry(hit.enclosing.clone())
                .or_insert_with(|| self.reference_procedure(&hit, request));
            let Some(caller) = caller else {
                coverage.open_reasons.insert("caller_procedure_snapshot_unverified");
                continue;
            };
            if Self::callable_argument(&hit, &caller.handle, &caller.source_sha256).is_some() {
                coverage.open_reasons.insert("callable_argument_escape");
                continue;
            }
            let invocations = self.written_invocation(
                &hit,
                &caller.handle,
                &caller.source_sha256,
                &target_procedure,
                request,
            ).map(|site| (vec![site], false));
            #[cfg(feature = "flow")]
            let invocations = invocations.or_else(|| {
                self.alias_invocations(&hit, caller, &target_procedure, request, &mut flow_request)
            });
            let Some((invocations, unaccounted)) = invocations else {
                coverage.open_reasons.insert("unclassified_callable_reference");
                continue;
            };
            if unaccounted {
                coverage.open_reasons.insert("native_alias_reads_not_closed");
            }
            for (id, site) in invocations {
                if site.dispatch_coverage != "exhaustive" || !site.dispatch_outcome_complete {
                    coverage.open_reasons.insert("written_call_dispatch_open");
                }
                sites.insert((hit.enclosing.clone(), id), site);
                callers.insert(hit.enclosing.clone());
            }
        }
        if request.stop_observed() {
            coverage.open_reasons.insert("semantic_request_stopped");
        }
        if analyzer.project().analysis_generation() != generation {
            coverage.open_reasons.insert("native_generation_mismatch");
        }
        coverage.sites = sites.into_values().collect();
        if coverage.open_reasons.is_empty() {
            coverage.status = "complete";
            coverage.closed_empty = coverage.sites.is_empty();
        }
        (coverage, callers)
    }
}
