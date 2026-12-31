//! Replay bounded Graph products against the new workspace using native read keys.
//! The caller stores the JSON envelope. Unknown read kinds and unverifiable
//! budget, coverage or artifact inputs always leave the ordinary query in charge.

use std::collections::{BTreeMap, BTreeSet};
use std::error::Error;
use std::cell::RefCell;
use std::path::Path;
use std::process::Command;
use std::sync::{Arc, OnceLock, Weak};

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
use brokk_bifrost_core::analyzer::common::language_for_file;
use brokk_bifrost_core::analyzer::{Language, ProjectFile};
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

// The session host only transports these keys. Keep them opaque until
// native verification, while accepting existing structured receipts.
impl Receipt {
    fn encode(self, opaque: bool) -> Option<Value> {
        if opaque {
            serde_json::to_string(&self).ok().map(Value::String)
        } else {
            serde_json::to_value(self).ok()
        }
    }

    fn decode(value: Value) -> Option<Self> {
        match value {
            Value::String(raw) => serde_json::from_str(&raw).ok(),
            other => serde_json::from_value(other).ok(),
        }
    }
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
    mut reads: Vec<ReadKey>,
    changed: Option<&ChangedFacts>,
    memo: &mut LookupMemo,
    budget: std::time::Duration,
    prepare_dispatch: bool,
) -> bool {
    let start = std::time::Instant::now();
    let deadline = CancellationToken::default().with_timeout(budget);
    let _scope = AnalyzerQueryScope::with_cancellation(workspace.analyzer(), &deadline);
    let unknown = ChangedFacts::without_base();
    // Check cheap structural inputs before replaying expensive workspace lookups.
    // The receipt is authenticated in its canonical order before this replay.
    if variable_first_enabled() {
        reads.sort_by_key(|key| match key {
            ReadKey::File { .. } | ReadKey::PathAbsent { .. } | ReadKey::Index { .. } | ReadKey::Models(_) => 0,
            ReadKey::Scope { .. } => 1,
            _ => 2,
        });
    }
    let previous_time = memo.replay_elapsed();
    let previous_count = memo.len();
    let verdict = brokk_bifrost_js_ts_analysis::analyzer::usages::get_definition::js_ts::with_recursive_projection(false, || {
        // Structural guards have passed on the partition frontier. The
        // native verifier still checks every recorded answer, including misses.
        let limits = LookupReplayLimits::default();
        if prepare_dispatch && reads.iter().filter(|key| matches!(key, ReadKey::Lookup {
            kind: LookupKind::ProcedureDispatch, ..
        })).take(2).count() == 2 {
            let prepared = memo.prepare_procedure_reads(workspace, &reads, limits, &deadline);
            if std::env::var_os("RQG_GRAPH_PROFILE").is_some() {
                eprintln!("[RQG-PROFILE] prepared dispatch answers={prepared}");
            }
        }
        verify_read_set_for_artifact(
            identity, workspace, changed.unwrap_or(&unknown), head, &reads,
            limits, &NoSummaryAnswers, memo,
        )
    });
    if std::env::var_os("RQG_GRAPH_PROFILE").is_some() {
        eprintln!("[RQG-PROFILE] verified read receipt keys={} verdict={:?} elapsed_ms={} replay_ms={} deadline={} lookup_count={}",
            reads.len(), verdict.changed(), start.elapsed().as_millis(), (memo.replay_elapsed() - previous_time).as_millis(),
            deadline.soft_deadline_passed() || deadline.is_cancelled(), memo.len() - previous_count);
    }
    // A failed Store read can look like an unchanged empty answer.
    let complete = _scope.read_completion().is_ok() && _scope.store_error().is_none();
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
    complete && matches!(verdict, ReadVerdict::Unchanged)
        && !deadline.soft_deadline_passed() && !deadline.is_cancelled()
}

pub(super) fn clear_replay() {
    REPLAY.set(None);
    WORKSPACE_COVERAGE.set(None);
}

#[derive(Clone)]
pub(super) struct WorkspaceCoverage {
    pub(super) rows: Vec<(std::path::PathBuf, &'static str)>,
    pub(super) digest: StableDigest,
    pub(super) unsupported: usize,
    pub(super) partial: bool,
}

struct CachedWorkspaceCoverage {
    workspace: Weak<WorkspaceAnalyzer>,
    snapshot: Weak<SourceSnapshot>,
    analyzed_content: WorkspaceContentIdentity,
    files: BTreeSet<ProjectFile>,
    coverage: WorkspaceCoverage,
}

thread_local! {
    static WORKSPACE_COVERAGE: RefCell<Option<CachedWorkspaceCoverage>> = const { RefCell::new(None) };
}

pub(super) fn session_workspace_coverage(
    workspace: &Arc<WorkspaceAnalyzer>,
    adapter: &FactsAdapter<'_>,
    snapshot: &Arc<SourceSnapshot>,
    files: &BTreeSet<ProjectFile>,
    has_omissions: bool,
) -> Result<WorkspaceCoverage, serde_json::Error> {
    let analyzer = workspace.analyzer();
    let can_reuse = || {
        !brokk_bifrost_analysis::analyzer::i_analyzer::read_attribution_records_reads(|| {
            analyzer.read_ledger_attached()
        })
            && crate::SESSION_ACTIVE.with(std::cell::Cell::get)
            && crate::SESSION_VERIFIED_SNAPSHOT.with(|verified| {
                verified.borrow().as_ref().is_some_and(|verified| Arc::ptr_eq(verified, snapshot))
            })
            && crate::SESSION_WORKSPACE.with(|active| {
                active.borrow().as_ref().is_some_and(|(_, python_only, _, packs, active, _)| {
                    !*python_only && packs.is_none() && Arc::ptr_eq(active, workspace)
                })
            })
            && !has_omissions
            && snapshot.coverage.listing_complete
            && snapshot.coverage.scope == rqg_graph::provenance::CoverageScope::WholeWorkspace
            && snapshot.coverage.listed_files == files.len()
            && snapshot.files.len() == files.len()
            && snapshot.coverage.omitted_files == 0
            && snapshot.coverage.omissions.is_empty()
            && analyzer.project().analysis_generation() == snapshot.analysis_generation
            && analyzer.project().overlay_content().is_none()
            && analyzer.active_query_cancellation().is_none()
            && analyzer.active_query_semantic_model_overlay().is_none()
            && analyzer.active_query_semantic_model_snapshot().is_none()
            && analyzer.active_semantic_model_snapshot().is_none()
            && analyzer.current_query_read_completion().is_ok()
            && crate::provider_panic_diagnostics().is_empty()
    };
    if !can_reuse() {
        return workspace_coverage(analyzer, adapter, files);
    }
    let Some(analyzed_content) = analyzer.workspace_content_identity() else {
        return workspace_coverage(analyzer, adapter, files);
    };
    let cached = WORKSPACE_COVERAGE.with_borrow(|cached| {
        cached.as_ref().filter(|cached| {
            std::ptr::eq(cached.workspace.as_ptr(), Arc::as_ptr(workspace))
                && std::ptr::eq(cached.snapshot.as_ptr(), Arc::as_ptr(snapshot))
                && cached.analyzed_content == analyzed_content
                && cached.files == *files
        }).map(|cached| cached.coverage.clone())
    });
    if let Some(coverage) = cached {
        return Ok(coverage);
    }

    let scope = AnalyzerQueryScope::capturing_read_incompleteness(analyzer);
    let coverage = workspace_coverage(analyzer, adapter, files)?;
    let complete = scope.captured_read_incompleteness().is_empty();
    drop(scope);
    // An unanalyzed source might be admitted by later native work. Cache
    // only fully analyzed source rows and intrinsic non-source entries.
    let stable_rows = files.iter().zip(&coverage.rows).all(|(file, (_, status))| match *status {
        "complete" => true,
        "unsupported" => language_for_file(file) == Language::None,
        _ => false,
    });
    let listed_paths = || {
        use brokk_bifrost_core::path_utils::workspace_relative_slash_path;

        let paths = files.iter().map(|file| workspace_relative_slash_path(file.rel_path()))
            .collect::<BTreeSet<_>>();
        paths.len() == files.len()
            && snapshot.files.iter().all(|source| {
                source.origin == "disk" && paths.contains(source.path.as_str())
            })
    };
    if complete
        && stable_rows
        && listed_paths()
        && can_reuse()
        && analyzer.workspace_content_identity() == Some(analyzed_content)
    {
        WORKSPACE_COVERAGE.set(Some(CachedWorkspaceCoverage {
            workspace: Arc::downgrade(workspace),
            snapshot: Arc::downgrade(snapshot),
            analyzed_content,
            files: files.clone(),
            coverage: coverage.clone(),
        }));
    }
    Ok(coverage)
}

pub(super) fn workspace_coverage(
    analyzer: &dyn brokk_bifrost_analysis::analyzer::i_analyzer::IAnalyzer,
    adapter: &FactsAdapter<'_>,
    files: &std::collections::BTreeSet<brokk_bifrost_core::analyzer::ProjectFile>,
) -> Result<WorkspaceCoverage, serde_json::Error> {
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
            (file.rel_path().to_path_buf(), status)
        })
        .collect();
    Ok(WorkspaceCoverage {
        digest: StableDigest::sha256(serde_json::to_vec(&coverage)?),
        unsupported: files.len() - analyzed.len(),
        partial: coverage.iter().any(|(_, status)| *status == "partial"),
        rows: coverage,
    })
}

pub(super) fn query(
    root: &Path,
    snapshot: &Arc<SourceSnapshot>,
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
    let (files, omissions) = project.all_files_with_omissions()?;
    let workspace = crate::open_workspace_with_progress(project, config)?;
    let analyzer = workspace.analyzer();
    let adapter = FactsAdapter::new(analyzer);
    let coverage = session_workspace_coverage(
        &workspace, &adapter, snapshot, &files, !omissions.is_empty(),
    )?;
    let selector = json!(selector);
    let context = Context::new(root, snapshot, &workspace, &coverage);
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
    additions: Option<BTreeSet<String>>,
}

// One memo per verified workspace. No lookup answer is carried to another
// snapshot, workspace instance, model context, or coverage state.
struct Replay {
    workspace: Weak<WorkspaceAnalyzer>,
    snapshot: String,
    head: HeadInputs,
    coverage: StableDigest,
    memo: LookupMemo,
}

thread_local! {
    static REPLAY: RefCell<Option<Replay>> = const { RefCell::new(None) };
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
        // Record additions only for an exact extension of the committed input.
        // A modification, deletion, path ambiguity or incomplete native delta
        // requires the normal whole-workspace coverage check.
        let additions = (facts.is_complete() && snapshot.files.len() > blobs.len()).then(|| {
            let mut live = snapshot.files.iter().map(|file| {
                (file.origin == "disk").then_some((file.path.as_str(), file.bifrost_blob_oid.as_str()))
            }).collect::<Option<BTreeMap<_, _>>>()?;
            if live.len() != snapshot.files.len() { return None; }
            for (path, oid) in &blobs {
                if live.remove(path.as_ref())? != oid.to_string() { return None; }
            }
            Some(live.into_keys().map(str::to_owned).collect())
        }).flatten();
        *slot = Some(BaseDelta { additions, root: snapshot.root.clone(), current: snapshot.sha256.clone(),
            tree: tree.to_owned(), facts: Arc::clone(&facts) });
        Some(facts)
    })
}

const JS_TS_SCOPE: [Language; 2] = [Language::JavaScript, Language::TypeScript];

struct JsTsScopeEvidence {
    javascript: WorkspaceContentIdentity,
    typescript: WorkspaceContentIdentity,
    combined: WorkspaceContentIdentity,
    source_listing_matches: OnceLock<bool>,
}

impl JsTsScopeEvidence {
    fn from_workspace(workspace: &WorkspaceAnalyzer) -> Option<Self> {
        let identities = workspace.analyzer().workspace_content_identities()?;
        Some(Self {
            javascript: identities.language(Language::JavaScript)?,
            typescript: identities.language(Language::TypeScript)?,
            combined: identities.scope(|language| JS_TS_SCOPE.contains(&language))?,
            source_listing_matches: OnceLock::new(),
        })
    }
}

fn js_ts_source_listing(workspace: &WorkspaceAnalyzer, snapshot: &SourceSnapshot) -> Option<()> {
    let analyzer = workspace.analyzer();
    let project = analyzer.project();
    if !snapshot.coverage.listing_complete
        || snapshot.coverage.scope != rqg_graph::provenance::CoverageScope::WholeWorkspace
        || project.overlay_content().is_some()
    {
        return None;
    }

    let mut expected: BTreeMap<_, _> = snapshot
        .files
        .iter()
        .filter_map(|source| {
            let file = ProjectFile::new(project.root().to_path_buf(), Path::new(&source.path));
            JS_TS_SCOPE
                .contains(&language_for_file(&file))
                .then_some((file, source.bifrost_blob_oid.as_str()))
        })
        .collect();
    let indexes = analyzer.workspace_fact_indexes();
    for language in JS_TS_SCOPE {
        let mut matching = indexes.iter().filter(|index| index.fact_index_language() == language);
        let index = matching.next()?;
        if matching.next().is_some() || !index.holds_workspace_listing_proof() {
            return None;
        }
        for (file, blob) in index.analyzed_blobs()? {
            if language_for_file(&file) != language
                || expected.remove(&file) != Some(blob.to_string().as_str())
            {
                return None;
            }
        }
    }
    if !expected.is_empty() {
        return None;
    }
    Some(())
}

// An authenticated receipt is still unusable until the caller's exact
// selector and all of its remaining native call questions have been checked.
pub(super) struct Pending {
    receipt: Receipt,
    calls: Vec<ReadKey>,
    pub(super) key_count: usize,
    remaining: std::time::Duration,
}

pub(super) struct Context<'a> {
    root: &'a Path,
    snapshot: &'a SourceSnapshot,
    workspace: &'a Arc<WorkspaceAnalyzer>,
    current: Value,
    hashes: BTreeMap<&'a str, &'a str>,
    parsed: &'a WorkspaceCoverage,
    extended: OnceLock<Option<(usize, StableDigest)>>,
    coverage: StableDigest,
    head: HeadInputs,
    js_ts_scope: OnceLock<Option<JsTsScopeEvidence>>,
    pub(super) opaque: bool,
    pub(super) committed_tree: Option<String>,
}

impl<'a> Context<'a> {
    pub(super) fn new(root: &'a Path, snapshot: &'a SourceSnapshot, workspace: &'a Arc<WorkspaceAnalyzer>,
        parsed: &'a WorkspaceCoverage,
    ) -> Self {
        let empty = StableDigest::sha256([]);
        Self {
            root, snapshot, workspace, current: source_record(snapshot), coverage: parsed.digest,
            parsed, extended: OnceLock::new(),
            hashes: snapshot.files.iter().map(|file| (file.path.as_str(), file.sha256.as_str())).collect(),
            head: HeadInputs {
                models: current_model_set_read_digest(workspace.analyzer()).unwrap_or(empty),
                policy_semantic_hash: empty, policy_source: empty, configuration: empty, epoch: analysis_epoch_digest(),
            },
            js_ts_scope: OnceLock::new(),
            opaque: false,
            committed_tree: committed_input(root, snapshot),
        }
    }

    pub(super) fn replay(&self, selector: Value, scope: &str, prior: Value) -> Option<Value> {
        let pending = self.prepare(Some(&selector), scope, prior)?;
        self.replay_outgoing(&selector, &pending)
    }

    pub(super) fn replay_outgoing(&self, selector: &Value, pending: &Pending) -> Option<Value> {
        let old = self.finish(selector, pending)?;
        let mut document = old.document.clone();
        refresh_source(&mut document, &old.source, &self.current)?;
        Some(document)
    }

    // Only the empty self-edge projection can use this proof. All external
    // callers, entry references and public coverage are rebuilt at the head.
    // Native read validation below must still re-answer negative lookups.
    fn extension_base(&self) -> Option<(usize, StableDigest)> {
        let tree = self.snapshot.git_tree.as_deref()?;
        base_delta(self.root, self.snapshot, self.workspace, tree)?;
        DELTA.with(|slot| {
            let delta = slot.borrow();
            let added = delta.as_ref()?.additions.as_ref()?;
            let mut kept = Vec::with_capacity(self.parsed.rows.len());
            for row in &self.parsed.rows {
                if added.contains(row.0.to_str()?) {
                    // ParseCompleteness only describes published declarations.
                    // A recovered file can have no published declaration at all.
                    let file = ProjectFile::new(self.root.to_path_buf(), &row.0);
                    if row.1 != "complete" || !self.workspace.analyzer().parse_errors(&file)?.is_empty() {
                        return None;
                    }
                } else {
                    kept.push(row);
                }
            }
            if kept.len() + added.len() != self.snapshot.files.len()
                || self.parsed.rows.len() != self.snapshot.files.len()
            {
                return None;
            }
            Some((kept.len(), StableDigest::sha256(serde_json::to_vec(&kept).ok()?)))
        })
    }

    fn covers_prior_inventory(&self, old: &Receipt) -> bool {
        if old.selector[0] != "incoming-recursive-v1"
            || !self.snapshot.coverage.listing_complete
            || self.snapshot.coverage.scope != rqg_graph::provenance::CoverageScope::WholeWorkspace
            || old.committed_tree.is_none() || old.committed_tree != self.snapshot.git_tree
            || old.source["git_tree"] != self.current["git_tree"]
            || old.source["git_head"] != self.current["git_head"]
            || old.source["root_kind"] != self.current["root_kind"]
            || old.source["files"].as_u64().is_none_or(|n| n >= self.snapshot.files.len() as u64)
        {
            return false;
        }
        let Some((count, digest)) = self.extended.get_or_init(|| self.extension_base()) else {
            return false;
        };
        let mut expected = self.current["coverage"].clone();
        expected["listed_files"] = json!(count);
        old.source["coverage"] == expected && old.source["files"] == *count && old.coverage == *digest
    }

    pub(super) fn prepare(&self, selector: Option<&Value>, scope: &str, prior: Value) -> Option<Pending> {
        let mut old = Receipt::decode(prior)?;
        // For recursion the complete list of call ranges only becomes
        // available during native traversal. Check it in finish().
        let matches = selector.map_or_else(
            || old.selector.get(0).and_then(Value::as_str) == Some("incoming-recursive-v1"),
            |expected| *expected == old.selector && reusable_answer(&old.document),
        );
        let same_inventory = old.coverage == self.coverage
            && old.source["coverage"] == self.current["coverage"];
        if !matches || old.scope != scope
            || old.source["analysis_generation"] != self.current["analysis_generation"]
            || !output_sources(&old.document, &self.hashes)
            || !(same_inventory || (selector.is_none() && self.covers_prior_inventory(&old)))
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
        let mut memo = REPLAY.take().filter(|previous| {
            std::ptr::eq(previous.workspace.as_ptr(), self.workspace.as_ref())
                && previous.snapshot == self.snapshot.sha256
                && previous.head == self.head && previous.coverage == self.coverage
        }).map(|previous| previous.memo).unwrap_or_default();
        // Validate cheap file, scope and index guards once against this head.
        // Only the passing partitions may schedule native lookup replay. Do
        // not run an unrelated selector's lookups on the critical path.
        let key_count = reads.len();
        let partition = selector.is_none_or(|s| s.get(0).and_then(Value::as_str) == Some("outgoing"));
        let (calls, reads): (Vec<_>, Vec<_>) = reads.into_iter().partition(|key| {
            partition && matches!(key, ReadKey::Lookup { .. })
        });
        let budget = std::time::Duration::from_secs(2);
        let started = std::time::Instant::now();
        if !verify_current(self.workspace, &self.head, identity, reads, changed.as_deref(), &mut memo, budget, false)
            || !crate::provider_panic_diagnostics().is_empty()
        {
            return None;
        }
        REPLAY.set(Some(Replay {
            workspace: Arc::downgrade(self.workspace),
            snapshot: self.snapshot.sha256.clone(),
            head: self.head, coverage: self.coverage, memo,
        }));
        let remaining = budget.saturating_sub(started.elapsed());
        Some(Pending { receipt: old, calls, key_count, remaining })
    }

    fn finish<'p>(&self, selector: &Value, pending: &'p Pending) -> Option<&'p Receipt> {
        let old = &pending.receipt;
        if old.selector != *selector || !crate::provider_panic_diagnostics().is_empty() {
            return None;
        }
        if !pending.calls.is_empty() {
            let identity = DerivedArtifactId::new(DerivedArtifactKind::DerivedQueryLayer, old.read_digest);
            if pending.remaining.is_zero()
                || !verify_current(self.workspace, &self.head, identity, pending.calls.clone(), None,
                    &mut LookupMemo::new(), pending.remaining, true)
                || !crate::provider_panic_diagnostics().is_empty()
            {
                return None;
            }
        }
        if std::env::var_os("RQG_GRAPH_PROFILE").is_some() {
            eprintln!("[RQG-PROFILE] interactive read reuse {} keys={}", selector[0].as_str().unwrap_or("partition"), pending.key_count);
        }
        Some(old)
    }

    fn complete_js_ts_scope_reads(&self, keys: &mut Vec<ReadKey>) {
        let mut changed = false;
        for key in keys.iter_mut() {
            let ReadKey::Scope { languages, identity } = key else {
                continue;
            };
            if languages.as_ref() != JS_TS_SCOPE.as_slice() {
                continue;
            }
            let Some(evidence) = self
                .js_ts_scope
                .get_or_init(|| JsTsScopeEvidence::from_workspace(self.workspace))
            else {
                return;
            };
            // Bifrost's JS/TS configuration recorder labels its delegate's
            // singleton fold with both languages. Complete that producer's
            // dependency on this capture's verified workspace.
            if (*identity == evidence.javascript || *identity == evidence.typescript)
                && *evidence.source_listing_matches.get_or_init(|| {
                    js_ts_source_listing(self.workspace, self.snapshot).is_some()
                })
            {
                *identity = evidence.combined;
                changed = true;
            }
        }
        if changed {
            keys.sort_unstable();
            keys.dedup();
        }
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
        if reusable && let Some(keys) = keys
            && let Some(receipt) = self.receipt(selector, scope, keys, document.clone())
        {
            document["rqg_interactive_read_receipt"] = receipt;
        }
        Ok(document)
    }

    fn receipt(&self, selector: Value, scope: &str, mut keys: Vec<ReadKey>, document: Value) -> Option<Value> {
        if keys.is_empty() {
            return None;
        }
        self.complete_js_ts_scope_reads(&mut keys);
        Receipt {
            selector, scope: scope.to_owned(), source: self.current.clone(), coverage: self.coverage,
            read_digest: read_set_digest(&keys).digest(),
            reads: keys.iter().map(Key::encode).collect::<Option<Vec<_>>>()?,
            document, committed_tree: self.committed_tree.clone(),
        }.encode(self.opaque)
    }
}

mod incoming;
pub(super) use incoming::Incoming;
