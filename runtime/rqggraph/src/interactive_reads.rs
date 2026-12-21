//! Replay bounded Graph products against the new workspace using native read keys.
//! The caller stores the JSON envelope. Unknown read kinds and unverifiable
//! budget, coverage or artifact inputs always leave the ordinary query in charge.

use std::collections::BTreeMap;
use std::error::Error;
use std::path::Path;
use std::sync::Arc;

use brokk_bifrost_analysis::analyzer::content_identity::WorkspaceContentIdentity;
use brokk_bifrost_analysis::analyzer::i_analyzer::{capture_query_reads, current_model_set_read_digest};
use brokk_bifrost_analysis::analyzer::invalidation::{DerivedArtifactId, DerivedArtifactKind};
use brokk_bifrost_analysis::analyzer::read_ledger::{LookupKind, LookupQuestion, ReadKey};
use brokk_bifrost_analysis::analyzer::semantic::ids::StableDigest;
use brokk_bifrost_analysis::analyzer::semantic::read_ledger::PersistedDerivationFamily;
use brokk_bifrost_analysis::analyzer::AnalyzerQueryScope;
use brokk_bifrost_core::cancellation::CancellationToken;
use brokk_bifrost_analysis::analyzer::{
    ChangedFacts, HeadInputs, LookupMemo, LookupReplayLimits, NoSummaryAnswers, Oid, ReadVerdict,
    analysis_epoch_digest, verify_read_set_for_artifact,
};
use brokk_bifrost_core::analyzer::project::Project;
use brokk_bifrost_core::gitblob::ParseVariant;
use brokk_bifrost_core::analyzer::Language;
use rqg_graph::{AnalyzerConfig, FactsAdapter, FilesystemProject, SourceSnapshot};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

type Answer = Result<Value, Box<dyn Error>>;

#[derive(Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
enum Key {
    File { language: Language, path: Box<str>, blob: String, variant: Option<[u8; 32]> },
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

fn verify_current(
    workspace: &brokk_bifrost_analysis::analyzer::WorkspaceAnalyzer,
    head: &HeadInputs,
    identity: DerivedArtifactId,
    reads: &[ReadKey],
) -> bool {
    let deadline = CancellationToken::default().with_timeout(std::time::Duration::from_secs(2));
    let _scope = AnalyzerQueryScope::with_cancellation(workspace.analyzer(), &deadline);
    let verdict = verify_read_set_for_artifact(
        identity, workspace, &ChangedFacts::without_base(), head, reads,
        LookupReplayLimits::default(), &NoSummaryAnswers, &mut LookupMemo::new(),
    );
    if std::env::var_os("RQG_GRAPH_PROFILE").is_some() {
        eprintln!("[RQG-PROFILE] verified read receipt keys={} verdict={:?}", reads.len(), verdict.changed());
    }
    matches!(verdict, ReadVerdict::Unchanged) && !deadline.is_cancelled()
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
    let coverage = StableDigest::sha256(serde_json::to_vec(
        &files.iter().map(|file| (file.rel_path(), adapter.parse_completeness(file).label(), analyzer.is_analyzed(file))).collect::<Vec<_>>(),
    )?);
    let current = source_record(snapshot);
    let selector = json!(selector);
    let hashes = snapshot.files.iter().map(|file| (file.path.as_str(), file.sha256.as_str())).collect();
    let empty = StableDigest::sha256([]);
    let epoch = analysis_epoch_digest();
    let head = HeadInputs {
        models: current_model_set_read_digest(analyzer).unwrap_or(empty),
        policy_semantic_hash: empty, policy_source: empty, configuration: empty, epoch,
    };
    if let Some(mut old) = prior.and_then(|value| serde_json::from_value::<Receipt>(value).ok())
        && old.selector == selector && old.scope == scope && old.coverage == coverage
        && old.source["analysis_generation"] == current["analysis_generation"]
        && old.source["coverage"] == current["coverage"]
        && reusable_answer(&old.document)
        && output_sources(&old.document, &hashes)
    {
        let identity = DerivedArtifactId::new(DerivedArtifactKind::DerivedQueryLayer, old.read_digest);
        if let Some(reads) = std::mem::take(&mut old.reads).into_iter().map(Key::decode).collect::<Option<Vec<_>>>()
            && !reads.is_empty()
            && brokk_bifrost_analysis::analyzer::read_ledger::read_set_digest(&reads).digest() == old.read_digest
            && verify_current(&workspace, &head, identity, &reads)
            && refresh_source(&mut old.document, &old.source, &current).is_some()
        {
            if std::env::var_os("RQG_GRAPH_PROFILE").is_some() {
                eprintln!("[RQG-PROFILE] interactive read reuse {operation} keys={}", reads.len());
            }
            return Ok(old.document);
        }
    }

    let (result, ledger) = capture_query_reads(analyzer, execute);
    let mut document = result?;
    let keys = ledger.publishable_keys();
    let encoded = keys.as_ref().and_then(|keys| keys.iter().map(Key::encode).collect::<Option<Vec<_>>>());
    if std::env::var_os("RQG_GRAPH_PROFILE").is_some() {
        let unsupported = keys.as_ref().and_then(|keys| keys.iter().find(|key| Key::encode(key).is_none()));
        eprintln!("[RQG-PROFILE] interactive reads {operation} keys={} channels={:?} unsupported={unsupported:?}", ledger.len(), ledger.channels());
    }
    if let Some(reads) = encoded && !reads.is_empty() && ledger.budget_dependences() == 0
        && reusable_answer(&document) && output_sources(&document, &hashes)
    {
        let receipt = Receipt {
            selector, scope: scope.to_owned(), source: current, coverage, read_digest: ledger.digest().digest(),
            reads, document: document.clone(),
        };
        document["rqg_interactive_read_receipt"] = serde_json::to_value(receipt)?;
    }
    Ok(document)
}
