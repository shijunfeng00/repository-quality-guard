//! Replay bounded Graph products against the new workspace using native read keys.
//! The caller stores the JSON envelope. Unknown read kinds and unverifiable
//! budget, coverage or artifact inputs always leave the ordinary query in charge.

use std::collections::{BTreeMap, BTreeSet};
use std::error::Error;
use std::cell::RefCell;
use std::path::Path;
use std::process::Command;
use std::sync::Arc;

use brokk_bifrost_analysis::analyzer::content_identity::WorkspaceContentIdentity;
use brokk_bifrost_analysis::analyzer::i_analyzer::{capture_query_reads, current_model_set_read_digest};
use brokk_bifrost_analysis::analyzer::invalidation::{DerivedArtifactId, DerivedArtifactKind};
use brokk_bifrost_analysis::analyzer::read_ledger::{LookupKind, LookupQuestion, ReadKey, read_set_digest};
use brokk_bifrost_analysis::analyzer::semantic::ids::StableDigest;
use brokk_bifrost_analysis::analyzer::semantic::read_ledger::PersistedDerivationFamily;
use brokk_bifrost_analysis::analyzer::AnalyzerQueryScope;
use brokk_bifrost_core::cancellation::CancellationToken;
use brokk_bifrost_analysis::analyzer::{
    ChangedFacts, HeadInputs, LookupMemo, LookupReplayLimits, NoSummaryAnswers, Oid, ReadVerdict,
    analysis_epoch_digest, verify_read_set_for_artifact,
};
use brokk_bifrost_core::analyzer::project::Project;
use brokk_bifrost_core::gitblob::{self, ParseVariant};
use brokk_bifrost_analysis::analyzer::{IndexFamily, WorkspaceAnalyzer};
use brokk_bifrost_core::analyzer::Language;
use rqg_graph::{AnalyzerConfig, FactsAdapter, FilesystemProject, SourceSnapshot};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

type Answer = Result<Value, Box<dyn Error>>;

#[derive(Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
enum Key {
    File { language: Language, path: Box<str>, blob: String, variant: Option<[u8; 32]> },
    Index { family: String, name: Box<[u8]> },
    Absent { language: Language, path: Box<str> },
    Lookup { family: String, question: Box<LookupQuestion>, digest: StableDigest },
    Artifact { kind_name: String, path: Option<Box<str>>, digest: StableDigest },
    Scope { languages: Box<[Language]>, digest: StableDigest },
    Models { digest: StableDigest },
}

const LOOKUPS: &[LookupKind] = &[
    LookupKind::CertifiedDefinitionAnswer,
    LookupKind::StoredSemanticIrPublication,
    LookupKind::ResolvedName,
    LookupKind::Definitions,
    LookupKind::IdentifierCandidates,
    LookupKind::ShortNameCandidates,
    LookupKind::DeclarationFacts,
    LookupKind::DeclarationCandidates,
    LookupKind::SignatureMetadata,
    LookupKind::Callers,
    LookupKind::Callees,
    LookupKind::Usages,
    LookupKind::Importers,
    LookupKind::ReferenceCandidates,
    LookupKind::Descendants,
    LookupKind::Dispatch,
    LookupKind::ProcedureDispatch,
    LookupKind::WorkspaceFact,
    LookupKind::StructuralNameInventory,
    LookupKind::StructuralRoleNameInventory,
    LookupKind::StructuralRecoveredInventory,
    LookupKind::ExternalSelection,
];

fn lookup_kind(label: &str) -> Option<LookupKind> {
    LOOKUPS.iter().copied().find(|kind| kind.stable_label() == label)
        .or_else(|| PersistedDerivationFamily::of(label).filter(|family| !family.memory_only)
            .map(|family| LookupKind::Derivation(family.id)))
}

const ARTIFACTS: &[DerivedArtifactKind] = &[
    DerivedArtifactKind::SemanticArtifact,
    DerivedArtifactKind::ProcedureSummary,
    DerivedArtifactKind::FlowSnapshot,
    DerivedArtifactKind::DerivedQueryLayer,
    DerivedArtifactKind::StructuralIndex,
];

const INDEX_FAMILIES: &[IndexFamily] = &[
    IndexFamily::DefinitionExact, IndexFamily::DefinitionNormalizedTail,
    IndexFamily::DefinitionIdentifier, IndexFamily::ReferenceIdentifier,
    IndexFamily::ImportPathSegment, IndexFamily::PackageMembership,
    IndexFamily::Supertype, IndexFamily::SupertypeLookupPath, IndexFamily::PathSymbol,
];

impl Key {
    fn encode(key: &ReadKey) -> Option<Self> {
        match key {
            ReadKey::File { language, rel_path, blob, parse_variant } => Some(Self::File {
                language: *language, path: rel_path.clone(), blob: blob.to_string(),
                variant: match parse_variant {
                    ParseVariant::Empty => None,
                    ParseVariant::Digest(bytes) => Some(*bytes),
                },
            }),
            ReadKey::Index { family, key } if crate::dependency_frontier_enabled() => Some(Self::Index {
                family: family.stable_label().to_owned(), name: key.clone(),
            }),
            ReadKey::PathAbsent { language, rel_path } => Some(Self::Absent { language: *language, path: rel_path.clone() }),
            ReadKey::Lookup { kind, question, digest } => {
                lookup_kind(kind.stable_label())?;
                Some(Self::Lookup { family: kind.stable_label().to_owned(), question: Box::new(question.clone()), digest: *digest })
            }
            ReadKey::Artifact { id, rel_path } if ARTIFACTS.contains(&id.kind()) => Some(Self::Artifact {
                kind_name: id.kind().stable_label().to_owned(), path: rel_path.clone(), digest: id.fingerprint(),
            }),
            ReadKey::Scope { languages, identity } => Some(Self::Scope { languages: languages.clone(), digest: identity.digest() }),
            ReadKey::Models(digest) => Some(Self::Models { digest: *digest }),
            // A plain CLI request has no certified index delta or policy identity.
            _ => None,
        }
    }

    fn decode(self) -> Option<ReadKey> {
        Some(match self {
            Self::File { language, path, blob, variant } => ReadKey::file(
                language, path, Oid::from_str(&blob).ok()?, variant.map_or(ParseVariant::Empty, ParseVariant::Digest),
            ),
            Self::Index { family, name } => ReadKey::Index {
                family: *INDEX_FAMILIES.iter().find(|item| item.stable_label() == family)?,
                key: name,
            },
            Self::Absent { language, path } => ReadKey::path_absent(language, path),
            Self::Lookup { family, question, digest } => ReadKey::lookup(lookup_kind(&family)?, *question, digest),
            Self::Artifact { kind_name, path, digest } => {
                let kind = ARTIFACTS.iter().copied().find(|kind| kind.stable_label() == kind_name)?;
                ReadKey::artifact(DerivedArtifactId::new(kind, digest), path.as_deref())
            }
            Self::Scope { languages, digest } => ReadKey::Scope { languages, identity: WorkspaceContentIdentity::from_digest(digest) },
            Self::Models { digest } => ReadKey::Models(digest),
        })
    }
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Receipt {
    selector: Value,
    scope: String,
    source: Value,
    coverage: StableDigest,
    read_digest: StableDigest,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    committed_tree: Option<String>,
    reads: Vec<Key>,
    document: Value,
}

fn source_record(snapshot: &SourceSnapshot) -> Value {
    json!({"sha256":snapshot.sha256, "root_kind":snapshot.root_kind,
        "git_head":snapshot.git_head, "git_tree":snapshot.git_tree,
        "analysis_generation":snapshot.analysis_generation, "files":snapshot.files.len(),
        "coverage":snapshot.coverage})
}

fn output_sources(value: &Value, hashes: &BTreeMap<&str, &str>) -> bool {
    match value {
        Value::Object(fields) => {
            if let (Some(path), Some(sha)) = (
                fields.get("source_path").and_then(Value::as_str)
                    .or_else(|| fields.get("source").and_then(|s| s["source_path"].as_str())),
                fields.get("source_sha256").and_then(Value::as_str),
            ) && hashes.get(path) != Some(&sha) {
                return false;
            }
            for (file_key, hash_key) in [("caller_path", "caller_sha256"), ("callee_path", "callee_sha256")] {
                if let (Some(path), Some(sha)) = (
                    fields.get(file_key).and_then(Value::as_str),
                    fields.get(hash_key).and_then(Value::as_str),
                ) && hashes.get(path) != Some(&sha) {
                    return false;
                }
            }
            fields.values().all(|child| output_sources(child, hashes))
        }
        Value::Array(rows) => rows.iter().all(|child| output_sources(child, hashes)),
        _ => true,
    }
}

fn refresh_source(document: &mut Value, previous: &Value, current: &Value) -> Option<()> {
    if let Some(items) = document.get_mut("items").and_then(Value::as_array_mut) {
        for row in items {
            refresh_source(row.get_mut("result")?, previous, current)?;
        }
        if document["sha256"] != previous["sha256"] {
            return None;
        }
        document["sha256"] = current["sha256"].clone();
    } else {
        if document["source_snapshot"] != *previous {
            return None;
        }
        document["source_snapshot"] = current.clone();
        if let Some(entries) = document.get_mut("entry_coverage").and_then(Value::as_array_mut) {
            for entry in entries {
                if entry["source_snapshot_sha256"] != previous["sha256"]
                    || entry["written_invocation_coverage"]["source_snapshot_sha256"] != previous["sha256"] {
                    return None;
                }
                entry["source_snapshot_sha256"] = current["sha256"].clone();
                entry["written_invocation_coverage"]["source_snapshot_sha256"] = current["sha256"].clone();
            }
        }
    }
    Some(())
}

fn reusable_answer(document: &Value) -> bool {
    if let Some(items) = document.get("items").and_then(Value::as_array) {
        return !items.is_empty() && items.iter().all(|item| item.get("result").is_some_and(reusable_answer));
    }
    let run = &document["provider_run"];
    matches!(run["termination"]["status"].as_str(), Some("complete" | "partial"))
        && matches!(document["status"].as_str(), Some("complete" | "partial"))
        && run["semantic_model_sha256"].is_null()
        && document["provider_panics"].as_array().is_some_and(Vec::is_empty)
        && document["native_semantics"]["query_stopped"] != true
}

fn variable_first_enabled() -> bool {
    std::env::var_os("RQG_EXPERIMENT_VARIABLE_FIRST").as_deref()
        != Some(std::ffi::OsStr::new("0"))
}

fn verify_current(
    workspace: &brokk_bifrost_analysis::analyzer::WorkspaceAnalyzer,
    head: &HeadInputs,
    identity: DerivedArtifactId,
    reads: &[ReadKey],
    changed: Option<&ChangedFacts>,
) -> bool {
    let start = std::time::Instant::now();
    let deadline = CancellationToken::default().with_timeout(std::time::Duration::from_secs(2));
    let _scope = AnalyzerQueryScope::with_cancellation(workspace.analyzer(), &deadline);
    let unknown = ChangedFacts::without_base();
    // Check cheap structural inputs before replaying expensive workspace lookups.
    // The receipt is authenticated in its canonical order before this replay.
    let mut ordered;
    let reads = if variable_first_enabled() {
        ordered = reads.to_vec();
        ordered.sort_by_key(|key| match key {
            ReadKey::File { .. } | ReadKey::PathAbsent { .. } | ReadKey::Index { .. } | ReadKey::Models(_) => 0,
            ReadKey::Scope { .. } => 1,
            _ => 2,
        });
        ordered.as_slice()
    } else {
        reads
    };
    let mut memo = LookupMemo::new();
    let verdict = verify_read_set_for_artifact(
        identity, workspace, changed.unwrap_or(&unknown), head, reads,
        LookupReplayLimits::default(), &NoSummaryAnswers, &mut memo,
    );
    if std::env::var_os("RQG_GRAPH_PROFILE").is_some() {
        eprintln!("[RQG-PROFILE] verified read receipt keys={} verdict={:?} elapsed_ms={} replay_ms={} deadline={} lookup_count={}",
            reads.len(), verdict.changed(), start.elapsed().as_millis(), memo.replay_elapsed().as_millis(),
            deadline.soft_deadline_passed() || deadline.is_cancelled(), memo.len());
    }
    if std::env::var_os("RQG_DIAGNOSE_SPELLINGS").is_some()
        && let Some((kind, question, expected)) = reads.iter().find_map(|key| match key {
            ReadKey::Lookup { kind, question, digest } if matches!(question,
                LookupQuestion::WorkspaceFact { family: brokk_bifrost_analysis::analyzer::read_ledger::WorkspaceFactFamily::PythonModuleSpellings, .. })
                => Some((*kind, question, *digest)),
            _ => None,
        })
    {
        drop(_scope);
        let start = std::time::Instant::now();
        let answer = LookupMemo::new().answer(workspace, kind, question, LookupReplayLimits::default(), &NoSummaryAnswers);
        eprintln!("[RQG-PROFILE] independent PythonModuleSpellings replay present={} equal={} elapsed_ms={}",
            answer.is_some(), answer == Some(expected), start.elapsed().as_millis());
    }
    matches!(verdict, ReadVerdict::Unchanged) && !deadline.is_cancelled()
}

pub(super) fn workspace_coverage(
    analyzer: &dyn brokk_bifrost_analysis::analyzer::i_analyzer::IAnalyzer,
    adapter: &FactsAdapter<'_>,
    files: &std::collections::BTreeSet<brokk_bifrost_core::analyzer::ProjectFile>,
) -> Result<StableDigest, serde_json::Error> {
    let _profile = brokk_bifrost_core::profiling::scope("rqg.read_receipt.coverage");
    // Match the public declaration coverage: only an analyzed file has a
    // parse status. Asking for an unsupported file's state may hydrate its
    // configured variants even though that status cannot certify coverage.
    let candidates: Vec<_> = files.iter().cloned().collect();
    let analyzed: BTreeSet<_> = analyzer.retain_analyzed(&candidates).into_iter().collect();
    let coverage: Vec<_> = files
        .iter()
        .map(|file| {
            let status = if analyzed.contains(file) {
                adapter.parse_completeness(file).label()
            } else {
                "unsupported"
            };
            (file.rel_path(), status)
        })
        .collect();
    Ok(StableDigest::sha256(serde_json::to_vec(&coverage)?))
}

pub(super) fn query(
    root: &Path,
    snapshot: &SourceSnapshot,
    selector: &[Value],
    scope: &str,
    prior: Option<Value>,
    execute: impl FnOnce() -> Answer,
) -> Answer {
    let Some(operation) = selector.first().and_then(Value::as_str) else { return execute() };
    if !matches!(operation, "calls" | "calls-batch" | "flow-state")
        || !crate::plain_source_session(root)?
        || !snapshot.coverage.listing_complete
        || selector.iter().any(|arg| arg == "--language")
    {
        return execute();
    }
    let project = Arc::new(FilesystemProject::new(root.to_path_buf())?);
    let config = AnalyzerConfig::default();
    let files = project.all_files_with_omissions()?.0;
    let workspace = crate::open_workspace_with_progress(project, config)?;
    let analyzer = workspace.analyzer();
    let adapter = FactsAdapter::new(analyzer);
    let coverage = workspace_coverage(analyzer, &adapter, &files)?;
    let selector = json!(selector);
    let context = Context::new(root, snapshot, &workspace, coverage);
    let reusable = prior.and_then(|value| context.replay(selector.clone(), scope, value));
    if let Some(document) = reusable {
        return Ok(document);
    }
    context.capture(selector, scope, operation, execute, false)
}

struct BaseDelta {
    root: String,
    current: String,
    tree: String,
    facts: Arc<ChangedFacts>,
}

thread_local! {
    static DELTA: RefCell<Option<BaseDelta>> = const { RefCell::new(None) };
    static CLEAN: RefCell<Option<(String, Option<String>)>> = const { RefCell::new(None) };
}

fn committed_input(root: &Path, snapshot: &SourceSnapshot) -> Option<String> {
    if !crate::dependency_frontier_enabled() {
        return None;
    }
    CLEAN.with(|slot| {
        let mut slot = slot.borrow_mut();
        if let Some((identity, tree)) = &*slot && identity == &snapshot.sha256 {
            return tree.clone();
        }
        let tree = snapshot.git_tree.as_ref().cloned().filter(|_| {
            let status = Command::new("git").args(["--no-optional-locks", "status", "--porcelain=v1", "--untracked-files=all"])
                .current_dir(root).output();
            status.is_ok_and(|out| out.status.success() && out.stdout.is_empty())
                && snapshot.files.iter().all(|source| source.origin == "disk")
        });
        *slot = Some((snapshot.sha256.clone(), tree.clone()));
        tree
    })
}

fn base_delta(root: &Path, snapshot: &SourceSnapshot, workspace: &WorkspaceAnalyzer, tree: &str) -> Option<Arc<ChangedFacts>> {
    if !crate::dependency_frontier_enabled() || snapshot.git_tree.as_deref() != Some(tree)
        || tree.len() != 40 || !tree.bytes().all(|b| b.is_ascii_hexdigit())
    {
        return None;
    }
    DELTA.with(|slot| {
        let mut slot = slot.borrow_mut();
        if let Some(delta) = &*slot && delta.current == snapshot.sha256 && delta.root == snapshot.root
            && delta.tree == tree
        {
            return Some(Arc::clone(&delta.facts));
        }
        let repo = gitblob::discover(root)?;
        if repo.workdir()?.canonicalize().ok()? != root {
            return None;
        }
        let listing = Command::new("git").args(["ls-tree", "-rz", "--full-tree", tree])
            .current_dir(root).output().ok()?;
        if !listing.status.success() {
            return None;
        }
        let mut blobs = Vec::new();
        for entry in listing.stdout.split(|byte| *byte == 0).filter(|entry| !entry.is_empty()) {
            let (metadata, path) = std::str::from_utf8(entry).ok()?.split_once('\t')?;
            let mut metadata = metadata.split(' ');
            let mode = metadata.next()?;
            let kind = metadata.next()?;
            let oid = metadata.next()?;
            if kind == "commit" || mode == "120000" {
                return None;
            }
            if kind == "blob" {
                blobs.push((Box::from(path), Oid::from_str(oid).ok()?));
            }
        }
        let started = std::time::Instant::now();
        let facts = Arc::new(ChangedFacts::from_committed_tree(workspace, &blobs, &|oid| {
            String::from_utf8(gitblob::read_blob(&repo, &oid.to_string()).ok()?).ok()
        }));
        if std::env::var_os("RQG_GRAPH_PROFILE").is_some() {
            eprintln!("[RQG-PROFILE] native_index_delta complete={} paths={} ns={} missing={:?}",
                facts.is_complete(), blobs.len(), started.elapsed().as_nanos(), facts.incompleteness());
        }
        *slot = Some(BaseDelta { root: snapshot.root.clone(), current: snapshot.sha256.clone(),
            tree: tree.to_owned(), facts: Arc::clone(&facts) });
        Some(facts)
    })
}

pub(super) struct Context<'a> {
    root: &'a Path,
    snapshot: &'a SourceSnapshot,
    workspace: &'a WorkspaceAnalyzer,
    current: Value,
    hashes: BTreeMap<&'a str, &'a str>,
    coverage: StableDigest,
    head: HeadInputs,
    pub(super) committed_tree: Option<String>,
}

impl<'a> Context<'a> {
    pub(super) fn new(root: &'a Path, snapshot: &'a SourceSnapshot, workspace: &'a WorkspaceAnalyzer,
        coverage: StableDigest,
    ) -> Self {
        let empty = StableDigest::sha256([]);
        Self {
            root, snapshot, workspace, current: source_record(snapshot), coverage,
            hashes: snapshot.files.iter().map(|file| (file.path.as_str(), file.sha256.as_str())).collect(),
            head: HeadInputs {
                models: current_model_set_read_digest(workspace.analyzer()).unwrap_or(empty),
                policy_semantic_hash: empty, policy_source: empty, configuration: empty, epoch: analysis_epoch_digest(),
            },
            committed_tree: committed_input(root, snapshot),
        }
    }

    pub(super) fn replay(&self, selector: Value, scope: &str, prior: Value) -> Option<Value> {
        let mut old: Receipt = serde_json::from_value(prior).ok()?;
        if old.selector != selector || old.scope != scope || old.coverage != self.coverage
            || old.source["analysis_generation"] != self.current["analysis_generation"]
            || old.source["coverage"] != self.current["coverage"]
            || !reusable_answer(&old.document)
            || !output_sources(&old.document, &self.hashes)
        {
            return None;
        }
        let identity = DerivedArtifactId::new(DerivedArtifactKind::DerivedQueryLayer, old.read_digest);
        let reads = std::mem::take(&mut old.reads).into_iter().map(Key::decode).collect::<Option<Vec<_>>>()?;
        if reads.is_empty()
            || read_set_digest(&reads).digest() != old.read_digest
        {
            return None;
        }
        let changed = reads.iter().any(|key| matches!(key, ReadKey::Index { .. }))
            .then(|| old.committed_tree.as_deref()
                .and_then(|tree| base_delta(self.root, self.snapshot, self.workspace, tree))).flatten();
        if !verify_current(self.workspace, &self.head, identity, &reads, changed.as_deref()) {
            return None;
        }
        refresh_source(&mut old.document, &old.source, &self.current)?;
        if std::env::var_os("RQG_GRAPH_PROFILE").is_some() {
            eprintln!("[RQG-PROFILE] interactive read reuse {} keys={}", selector[0].as_str().unwrap_or("partition"), reads.len());
        }
        Some(old.document)
    }

    pub(super) fn capture(
        &self, selector: Value, scope: &str, operation: &str, execute: impl FnOnce() -> Answer,
        committed_only: bool,
    ) -> Answer {
        if committed_only && self.committed_tree.is_none() {
            return execute();
        }
        let (result, ledger) = {
            let _profile = brokk_bifrost_core::profiling::scope("rqg.read_receipt.execute");
            capture_query_reads(self.workspace.analyzer(), execute)
        };
        let _profile = brokk_bifrost_core::profiling::scope("rqg.read_receipt.encode");
        let mut document = result?;
        let profile = std::env::var_os("RQG_GRAPH_PROFILE").is_some();
        let reusable = ledger.budget_dependences() == 0 && reusable_answer(&document)
            && output_sources(&document, &self.hashes);
        if !reusable && !profile {
            return Ok(document);
        }
        let keys = ledger.publishable_keys();
        if profile {
            let unsupported = keys.as_ref().and_then(|keys| keys.iter().find(|key| Key::encode(key).is_none()));
            eprintln!("[RQG-PROFILE] interactive reads {operation} keys={} channels={:?} unsupported={unsupported:?} first_refusal={:?}", ledger.len(), ledger.channels(), ledger.first_refusal());
        }
        if reusable && let Some(keys) = keys.filter(|keys| !keys.is_empty())
            && let Some(reads) = keys.iter().map(Key::encode).collect::<Option<Vec<_>>>()
        {
            let receipt = Receipt {
                selector, scope: scope.to_owned(), source: self.current.clone(), coverage: self.coverage,
                read_digest: read_set_digest(&keys).digest(), reads, document: document.clone(),
                committed_tree: self.committed_tree.clone(),
            };
            document["rqg_interactive_read_receipt"] = serde_json::to_value(receipt)?;
        }
        Ok(document)
    }
}
