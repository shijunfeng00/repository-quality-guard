//! 复用已选 import、声明环境校验与 active-model 匹配，认证同范围标准库调用。

use super::*;
use crate::analyzer::python::runtime_environment::CheckedPythonDeclaredEnvironment;
use crate::analyzer::python::runtime_provider::PythonRuntimeProviderContext;
use brokk_bifrost_analysis::analyzer::common::{QueryCacheBuildReceipt, capture_query_cache_build};
use brokk_bifrost_analysis::analyzer::store::StoreError;
use std::sync::Mutex;
use brokk_bifrost_analysis::analyzer::lexical_definitions::FormalParameterSlot;
use brokk_bifrost_analysis::analyzer::semantic_model::{SemanticModelOverlayDisposition, SemanticModelSymbolKind};
use brokk_bifrost_analysis::analyzer::store::active_models::PythonStdlibCallSelection;
use brokk_bifrost_analysis::analyzer::store::resolution_operation::PythonStdlibClassCallEvidence;

#[derive(PartialEq, Eq)]
struct StdlibEnvironmentKey {
    publication: PythonRuntimeProviderPublication,
    environment_id: i64,
    workspace_root: std::path::PathBuf,
    project_generation: u64,
}

struct PublishedStdlibEnvironment {
    key: StdlibEnvironmentKey,
    checked: Arc<CheckedPythonDeclaredEnvironment>,
    receipt: QueryCacheBuildReceipt,
}

#[derive(Default)]
struct StdlibEnvironmentRequestMemo(Mutex<Option<Arc<PublishedStdlibEnvironment>>>);

pub struct PythonCheckedStdlibIdentity {
    canonical: Vec<String>,
    symbol: Arc<SemanticModelSymbol>,
    kind: PythonExternalIdentityKind,
    selected: PythonStdlibCallSelection,
    formals: Box<[FormalParameterSlot]>,
    context: Box<PythonExternalRefusalContext>,
}

impl PythonCheckedStdlibIdentity {
    pub(super) fn canonical(&self) -> &[String] { &self.canonical }
    pub(super) fn kind(&self) -> PythonExternalIdentityKind { self.kind }

    pub(super) fn binding_fact(&self, file: &ProjectFile, module: &[String], member: &str) -> EnvironmentBindingFact {
        use brokk_bifrost_analysis::analyzer::canonical_hash::CanonicalHasher;
        use brokk_bifrost_analysis::analyzer::semantic::ids::StableDigest;
        let configuration = self.selected.evidence().configuration.as_deref().expect("已核对的配置摘要");
        let mut digest = CanonicalHasher::new(b"bifrost-python-stdlib-binding/v1");
        for value in [self.symbol.provenance.active_model_set_hash.as_str(), configuration,
            self.selected.model_manifest_sha256(), self.symbol.qualified_name.as_str()] {
            digest.value(value.as_bytes());
        }
        for path in [self.selected.source_scope(), self.selected.source_path(), self.selected.module_path()] {
            digest.value(path.to_str().expect("已核对的相对路径").as_bytes());
        }
        EnvironmentBindingFact::Proven {
            subject: brokk_bifrost_analysis::analyzer::FactSubject::FileNamedMember {
                rel_path: brokk_bifrost_core::path_utils::rel_path_string(file).into(),
                owner: module.join(".").into(), member: member.into(),
                environment: Some(StableDigest::sha256(configuration.as_bytes())),
            },
            answer: StableDigest::from_array(digest.finish()),
        }
    }

    pub(super) fn call_proof(&self, count: u32) -> Option<ExactExternalCallProof> {
        if !matches!(self.kind, PythonExternalIdentityKind::Callable | PythonExternalIdentityKind::Class) { return None; }
        let mut proof = ExactExternalCallProof::python_imported_call(self.canonical.join("."), count);
        proof.python_stdlib_selection = Some(self.selected.clone());
        proof.python_model_manifest_sha256 = Some(self.selected.model_manifest_sha256().into());
        proof.python_formal_slots = Some(self.formals.clone());
        Some(proof)
    }

    pub(super) fn class_call_evidence(&self) -> Option<PythonStdlibClassCallEvidence> {
        (self.kind == PythonExternalIdentityKind::Class).then(|| PythonStdlibClassCallEvidence {
            selection: self.selected.clone(),
            formals: self.formals.clone(),
        })
    }

    pub(super) fn model_symbol(&self, analyzer: &dyn IAnalyzer) -> Result<Arc<SemanticModelSymbol>, PythonExternalRefusal> {
        if analyzer.active_semantic_model_snapshot().as_ref().is_none_or(|active| {
            active.active_models().active_model_set_hash() != self.symbol.provenance.active_model_set_hash
        }) {
            return Err(PythonExternalRefusal {
                kind: PythonExternalRefusalKind::ProviderStale,
                message: "标准库调用的 active-model 快照已改变".into(),
                context: self.context.clone(),
            });
        }
        Ok(self.symbol.clone())
    }
}

impl PythonExternalAuthority<'_> {
    /// Reuse only the checked bytes within one analyzer request. Callers still
    /// select the import, scope, model and formal proof independently.
    fn checked_stdlib_environment(
        &self,
        python: &crate::analyzer::PythonAnalyzer,
        provider: &PythonRuntimeProviderContext<'_>,
        environment_id: i64,
    ) -> Result<Arc<CheckedPythonDeclaredEnvironment>, StoreError> {
        let Some(memo) = python.active_query_request_memo::<StdlibEnvironmentRequestMemo>() else {
            return provider.checked_environment(environment_id).map(Arc::new);
        };
        let key = StdlibEnvironmentKey {
            publication: provider.publication.clone(),
            environment_id,
            workspace_root: provider.workspace_root.to_path_buf(),
            project_generation: self.analyzer.project().analysis_generation(),
        };
        let published = memo.0.lock().expect("stdlib environment memo poisoned").clone();
        if let Some(published) = published.filter(|entry| entry.key == key) {
            provider.store.with_python_runtime_acquisition(
                provider.publication.acquisition_id,
                &provider.publication.snapshot,
                |_| Ok(()),
            )?;
            published.receipt.replay();
            return Ok(Arc::clone(&published.checked));
        }
        // Do not hold the memo lock during acquisition: the caller may own a
        // selected reader, and another request worker may be doing the same read.
        let (checked, receipt) = capture_query_cache_build(self.analyzer, || {
            provider.checked_environment(environment_id)
        });
        let checked = Arc::new(checked?);
        if receipt.is_complete() && receipt.unattributed_reads() == 0
            && !self.cancellation.is_cancelled() && !self.cancellation.soft_deadline_passed()
            && self.analyzer.project().analysis_generation() == key.project_generation
        {
            *memo.0.lock().expect("stdlib environment memo poisoned") =
                Some(Arc::new(PublishedStdlibEnvironment {
                    key, checked: Arc::clone(&checked), receipt,
                }));
        }
        Ok(checked)
    }

    fn stdlib_identity_from_symbol(
        &self,
        symbol: &Arc<SemanticModelSymbol>,
        module: &[String],
        evidence: SemanticModelActivationEvidence,
        manifest: &str,
        source_scope: &str,
        module_file: &std::path::Path,
    ) -> Option<PythonExternalAuthorityResult> {
        use PythonExternalAuthorityResult::{Checked, Open};
        use PythonExternalRefusalKind::{ApplicabilityIncomplete, ProviderIncomplete};
        let overlay = self.snapshot.semantic_model_overlay()?;
        let (kind, callable) = match symbol.kind {
            SemanticModelSymbolKind::Function if symbol.callable_family_complete && symbol.has_complete_callable_shape_evidence() => {
                let owners = overlay.symbols_named_for(&module.join("."), "python");
                let [owner] = owners.records.as_slice() else { return Some(Open(self.refusal(ProviderIncomplete, "标准库函数模块声明不唯一"))) };
                if owner.kind != SemanticModelSymbolKind::Module || symbol.owner_id.as_deref() != Some(owner.id.as_str()) {
                    return Some(Open(self.refusal(ProviderIncomplete, "标准库函数没有精确模块 owner")));
                }
                (PythonExternalIdentityKind::Callable, symbol.clone())
            }
            SemanticModelSymbolKind::Class if symbol.owner_id.is_none() => {
                let Some(initializer) = crate::analyzer::python::python_external_member_declaration(&overlay, &symbol.id, "__init__") else {
                    return Some(Open(self.refusal(ProviderIncomplete, "标准库构造器缺少原生选定的 initializer 声明")));
                };
                let members = overlay.members_of_for(&symbol.id, "python");
                if matches!(members.disposition, SemanticModelOverlayDisposition::Open(_)) {
                    return Some(Open(self.refusal(ProviderIncomplete, "标准库构造器的成员读取未完成")));
                }
                let initializers = members.records.iter().filter(|member| {
                    member.owner_id.as_deref() == Some(symbol.id.as_str())
                        && member.name == "__init__"
                }).collect::<Vec<_>>();
                let [own_initializer] = initializers.as_slice() else {
                    return Some(Open(self.refusal(ProviderIncomplete, "标准库首域只认证唯一的自有 initializer")));
                };
                if own_initializer.id != initializer.id || own_initializer.provenance.ambiguous
                    || initializer.owner_id.as_deref() != Some(symbol.id.as_str())
                    || initializer.provenance.pack_id != symbol.provenance.pack_id
                    || initializer.provenance.pack_digest != symbol.provenance.pack_digest
                    || initializer.kind != SemanticModelSymbolKind::Method
                    || !initializer.has_receiver() || !initializer.has_complete_callable_shape_evidence()
                {
                    return Some(Open(self.refusal(ProviderIncomplete, "标准库构造器的声明或 formal 证据不完整")));
                }
                (PythonExternalIdentityKind::Class, initializer)
            }
            _ => return Some(Open(self.refusal(ProviderIncomplete, "标准库成员不在精确 callable/constructor 支持域"))),
        };
        let Some(signature) = callable.structured_signature() else {
            return Some(Open(self.refusal(ProviderIncomplete, "标准库 callable 缺少结构化 formal")));
        };
        let formals = brokk_bifrost_analysis::analyzer::semantic::workspace_oracle::dispatch::python_external_model_formals(signature).into_boxed_slice();
        let Some(selected) = PythonStdlibCallSelection::from_checked_environment(
            evidence, manifest, source_scope.into(), self.file.rel_path().to_owned(), module_file.to_owned(),
        ) else { return Some(Open(self.refusal(ApplicabilityIncomplete, "标准库调用选择没有合法的来源范围"))) };
        Some(Checked(PythonExternalIdentity::Stdlib(PythonCheckedStdlibIdentity {
            canonical: symbol.qualified_name.split('.').map(str::to_owned).collect(),
            symbol: symbol.clone(), kind, selected, formals, context: Box::new(self.context()),
        })))
    }

    pub(super) fn resolve_stdlib_model(&self, canonical: &[String]) -> Option<PythonExternalAuthorityResult> {
        use PythonExternalAuthorityResult::{Ambiguous, Cancelled, Open, Stale};
        use PythonExternalRefusalKind::{ApplicabilityIncomplete, ProviderIncomplete, ProviderStale};
        let publication = self.publication?;
        let python = resolve_analyzer::<crate::analyzer::PythonAnalyzer>(self.analyzer)?;
        let (store, current) = python.python_runtime_store_snapshot()?;
        if current != publication.snapshot || self.selected_snapshot.as_ref() != Some(&current) {
            return Some(Stale(self.refusal(ProviderStale, "标准库调用的选定快照改变")));
        }
        let overlay = self.snapshot.semantic_model_overlay()?;
        let name = canonical.join(".");
        let matched = overlay.symbols_named_for(&name, "python");
        let [symbol] = matched.records.as_slice() else { return None };
        if matched.disposition != SemanticModelOverlayDisposition::Unique
            || symbol.language != "python" || symbol.provenance.ambiguous
            || (symbol.qualified_name != name && !symbol.aliases.contains(&name))
            || symbol.provenance.active_model_set_hash != self.snapshot.active_models().active_model_set_hash()
        { return None; }
        let shards = self.snapshot.active_models().shards();
        let providers = shards.iter().filter(|shard| {
            shard.manifest.pack_id == symbol.provenance.pack_id
                && shard.manifest.semantic_sha256 == symbol.provenance.pack_digest
                && shard.source_id == symbol.provenance.activation.source_id
                && shard.selectors.iter().any(|selector| selector.package.is_none()
                    && selector.artifact_sha256.is_none()
                    && !selector.configurations.is_empty()
                    && selector.toolchain.as_ref().is_some_and(|toolchain| toolchain.name == "cpython"))
        }).collect::<Vec<_>>();
        if providers.is_empty() { return None; }
        let (module_name, _) = symbol.qualified_name.rsplit_once('.')?;
        let module_path = module_name.split('.').map(str::to_owned).collect::<Vec<_>>();
        let rows = match store.with_python_runtime_acquisition(publication.acquisition_id, &publication.snapshot, |tx| {
            crate::analyzer::python::runtime_provider::python_runtime_provider_lookup(
                tx, publication.acquisition_id, &publication.snapshot, self.file.rel_path(), &module_path.join("."),
            )
        }) {
            Ok(rows) => rows,
            Err(error) => return Some(Stale(self.refusal(ProviderStale, error.to_string()))),
        };
        if self.cancellation.is_cancelled() || self.cancellation.soft_deadline_passed() { return Some(Cancelled); }
        if rows.has_scope_ambiguity {
            return Some(Ambiguous(self.refusal(ProviderIncomplete, "标准库调用存在多个同深度来源环境")));
        }
        let depth = rows.scopes.iter().filter_map(|scope| scope.scope_depth).max();
        let scopes = rows.scopes.iter().filter(|scope| scope.scope_depth == depth).collect::<Vec<_>>();
        let [scope] = scopes.as_slice() else {
            return Some(Open(self.refusal(ProviderIncomplete, "标准库调用没有唯一来源环境")));
        };
        if !rows.unresolved_scopes.is_empty() || !rows.candidates.is_empty() || scope.status != "archive_verified" {
            return Some(Open(self.refusal(ProviderIncomplete, "标准库模块被安装制品或未完成环境遮蔽")));
        }
        let limits = brokk_bifrost_analysis::analyzer::semantic_model::DependencyPackLimits::default();
        let provider = PythonRuntimeProviderContext {
            store: &store, publication, workspace_root: self.analyzer.project().root(),
            limits: &limits, cancellation: self.cancellation,
        };
        let checked = match self.checked_stdlib_environment(python, &provider, scope.environment_id) {
            Ok(checked) => checked,
            Err(error) => return Some(Stale(self.refusal(ProviderStale, error.to_string()))),
        };
        if self.cancellation.is_cancelled() || self.cancellation.soft_deadline_passed() { return Some(Cancelled); }
        let Some(module_file) = checked.selected_stdlib_module(&module_path) else {
            return Some(Open(self.refusal(ProviderIncomplete, "标准库模块目录不唯一、存在源码遮蔽或缺少普通包父级")));
        };
        let Some(evidence) = checked.stdlib_activation_evidence() else {
            return Some(Open(self.refusal(ProviderIncomplete, "标准库环境不是已校验的精确 CPython 环境")));
        };
        let mut manifests = providers.iter().filter(|shard| {
            shard.matching_evidence.binary_search(&evidence).is_ok()
                && shard.selectors.iter().any(|selector| selector.configurations.contains(&checked.project_config().value))
        }).map(|shard| shard.manifest.content_sha256.as_str()).collect::<Vec<_>>();
        manifests.sort_unstable();
        manifests.dedup();
        let [manifest] = manifests.as_slice() else {
            return Some(Open(self.refusal(ApplicabilityIncomplete, "标准库声明模型未绑定本来源的 projectConfig")));
        };
        self.stdlib_identity_from_symbol(symbol, &module_path, evidence, manifest,
            scope.scope_path.as_deref()?, module_file)
    }
}
