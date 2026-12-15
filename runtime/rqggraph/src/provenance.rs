use std::collections::{BTreeMap, BTreeSet};
use std::io;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};

use brokk_bifrost_core::analyzer::ProjectFile;
use brokk_bifrost_core::analyzer::config::AnalyzerConfig;
use brokk_bifrost_core::analyzer::project::{
    FilesystemProject, Project, ProjectCoverage, ProjectFileSnapshot, ProjectSourceOrigin,
    WorkspaceFileOmission,
};
use brokk_bifrost_core::cache_db::cache_db_schema_version;
use brokk_bifrost_core::gitblob;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

pub const BIFROST_VERSION: &str = "0.15.2";
pub const BIFROST_COMMIT: &str = "75e40e74aae46ba90cc675dd95ee46f57ffab727";
const STORE_PACKAGE: &str = "brokk-bifrost-store";

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct SourceFileIdentity {
    pub path: String,
    pub size_bytes: u64,
    pub sha256: String,
    pub bifrost_blob_oid: String,
    pub origin: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct FileOmission {
    pub path: String,
    pub reason: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(tag = "kind", content = "files", rename_all = "snake_case")]
pub enum CoverageScope {
    WholeWorkspace,
    Subset(usize),
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct EvidenceCoverage {
    pub scope: CoverageScope,
    pub listed_files: usize,
    pub omitted_files: usize,
    pub listing_complete: bool,
    pub omissions: Vec<FileOmission>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum RootKind {
    Git,
    Directory,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct SourceSnapshot {
    pub root: String,
    pub root_kind: RootKind,
    pub git_head: Option<String>,
    pub git_tree: Option<String>,
    pub analysis_generation: u64,
    pub files: Vec<SourceFileIdentity>,
    pub coverage: EvidenceCoverage,
    pub sha256: String,
}

#[derive(Serialize)]
struct SourceSnapshotIdentity<'a> {
    root: &'a str,
    root_kind: &'a RootKind,
    git_head: &'a Option<String>,
    git_tree: &'a Option<String>,
    analysis_generation: u64,
    files: &'a [SourceFileIdentity],
    coverage: &'a EvidenceCoverage,
}

impl SourceSnapshot {
    /// Capture the exact file view exposed by Bifrost's Project, including omissions.
    ///
    /// Every file is read once through `Project::read_file_snapshot`; the SHA256
    /// and native Bifrost blob OID therefore describe the same byte sequence.
    pub fn capture(project: &dyn Project) -> io::Result<Self> {
        let (listed, omitted) = project.all_files_with_omissions()?;
        let files = visit_source_files(&listed, |file| {
            project
                .read_file_snapshot(file)
                .map(|snapshot| file_identity(file, &snapshot))
        })?;
        Self::from_files(project, files, &omitted)
    }

    fn from_files(
        project: &dyn Project,
        mut files: Vec<SourceFileIdentity>,
        omitted: &[WorkspaceFileOmission],
    ) -> io::Result<Self> {
        let root_path = canonical_path(project.root());
        let root = path_string(&root_path);
        files.sort_by(|left, right| left.path.cmp(&right.path));
        let coverage = file_coverage(project, files.len(), omitted);
        let (root_kind, git_head, git_tree) = git_identity(&root_path);
        let analysis_generation = project.analysis_generation();
        let identity = SourceSnapshotIdentity {
            root: &root,
            root_kind: &root_kind,
            git_head: &git_head,
            git_tree: &git_tree,
            analysis_generation,
            files: &files,
            coverage: &coverage,
        };
        let encoded = serde_json::to_vec(&identity).map_err(io::Error::other)?;

        Ok(Self {
            root,
            root_kind,
            git_head,
            git_tree,
            analysis_generation,
            files,
            coverage,
            sha256: sha256_hex(&encoded),
        })
    }
}

fn file_coverage(
    project: &dyn Project,
    file_count: usize,
    omitted: &[WorkspaceFileOmission],
) -> EvidenceCoverage {
    let mut omissions = omitted
        .iter()
        .map(|item| FileOmission {
            path: path_string(&item.path),
            reason: format!("{:?}", item.reason),
        })
        .collect::<Vec<_>>();
    omissions.sort_by(|left, right| {
        left.path
            .cmp(&right.path)
            .then_with(|| left.reason.cmp(&right.reason))
    });
    let scope = match project.coverage() {
        ProjectCoverage::Whole => CoverageScope::WholeWorkspace,
        ProjectCoverage::Subset(subset) => CoverageScope::Subset(subset.files),
    };
    EvidenceCoverage {
        scope,
        listed_files: file_count,
        omitted_files: omissions.len(),
        listing_complete: omissions.is_empty(),
        omissions,
    }
}

/// Keep the full session identity and reuse retained bytes for exact comparisons.
/// This cache is limited to disk-backed projects. Each request still enumerates
/// the workspace and reads every file, including files outside its selector.
pub struct SessionSourceSnapshot {
    snapshot: Arc<SourceSnapshot>,
    identities: BTreeMap<ProjectFile, SessionFileIdentity>,
}

enum SessionFileIdentity {
    Bytes(ProjectFileSnapshot),
    Digests(SourceFileIdentity),
}

impl SessionSourceSnapshot {
    /// Use the logical repository and captured scope, never a random temp path,
    /// for identity. File hashes and omissions still come from the native listing.
    pub fn bind_image(&mut self, origin: &Path, scope: &str) -> io::Result<()> {
        let source = Arc::make_mut(&mut self.snapshot);
        source.root = path_string(origin);
        let identity = SourceSnapshotIdentity {
            root: &source.root,
            root_kind: &source.root_kind,
            git_head: &source.git_head,
            git_tree: &source.git_tree,
            analysis_generation: source.analysis_generation,
            files: &source.files,
            coverage: &source.coverage,
        };
        let bytes = serde_json::to_vec(&("rqg.audit-image.v1", scope, identity))
            .map_err(io::Error::other)?;
        source.sha256 = sha256_hex(&bytes);
        Ok(())
    }

    /// The owner must check the frozen generation before using this handle.
    pub fn captured(&self) -> Arc<SourceSnapshot> {
        Arc::clone(&self.snapshot)
    }

    pub fn capture(project: &FilesystemProject) -> io::Result<Self> {
        const MAX_CACHED_SOURCE_BYTES: usize = 64 * 1024 * 1024;
        let (listed, omitted) = project.all_files_with_omissions()?;
        let remaining = AtomicUsize::new(MAX_CACHED_SOURCE_BYTES);
        let rows = visit_source_files(&listed, |file| {
            let source = project.read_file_snapshot(file)?;
            let identity = file_identity(file, &source);
            let retained = remaining
                .try_update(Ordering::Relaxed, Ordering::Relaxed, |available| {
                    available.checked_sub(source.bytes().len())
                })
                .is_ok()
                .then_some(source);
            Ok((identity, retained))
        })?;
        let mut files = Vec::with_capacity(rows.len());
        let mut identities = BTreeMap::new();
        for (file, (identity, source)) in listed.iter().zip(rows) {
            let verification = match source {
                Some(bytes) => SessionFileIdentity::Bytes(bytes),
                None => SessionFileIdentity::Digests(identity.clone()),
            };
            identities.insert(file.clone(), verification);
            files.push(identity);
        }
        Ok(Self {
            snapshot: Arc::new(SourceSnapshot::from_files(project, files, &omitted)?),
            identities,
        })
    }

    pub fn verify(&self, project: &FilesystemProject) -> io::Result<Option<Arc<SourceSnapshot>>> {
        let (listed, omitted) = project.all_files_with_omissions()?;
        let snapshot = &self.snapshot;
        let root = canonical_path(project.root());
        let (root_kind, git_head, git_tree) = git_identity(&root);
        if snapshot.root != path_string(&root)
            || snapshot.root_kind != root_kind
            || snapshot.git_head != git_head
            || snapshot.git_tree != git_tree
            || snapshot.analysis_generation != project.analysis_generation()
            || snapshot.coverage != file_coverage(project, listed.len(), &omitted)
        {
            return Ok(None);
        }
        let matches = visit_source_files(&listed, |file| {
            match self.identities.get(file) {
                // FilesystemProject uses these same raw bytes to derive its
                // snapshot. Byte comparison also detects restored mtimes.
                Some(SessionFileIdentity::Bytes(cached)) => {
                    Ok(std::fs::read(file.abs_path())? == cached.bytes())
                }
                Some(SessionFileIdentity::Digests(cached)) => {
                    let current = project.read_file_snapshot(file)?;
                    Ok(cached == &file_identity(file, &current))
                }
                None => Ok(false),
            }
        })?;
        Ok(matches
            .into_iter()
            .all(|same| same)
            .then(|| Arc::clone(snapshot)))
    }
}

/// Keep small workspaces on the caller thread and bound concurrent reads for
/// larger repositories. Collect results in the Project's inventory order.
fn visit_source_files<T: Send>(
    listed: &BTreeSet<ProjectFile>,
    visit: impl Fn(&ProjectFile) -> io::Result<T> + Sync,
) -> io::Result<Vec<T>> {
    let workers = std::thread::available_parallelism()
        .map_or(1, usize::from)
        .min(8)
        .min(listed.len().div_ceil(32));
    if workers <= 1 {
        return listed.iter().map(visit).collect();
    }
    let files = listed.iter().collect::<Vec<_>>();
    let visit = &visit;
    std::thread::scope(|scope| {
        let pending = files
            .chunks(files.len().div_ceil(workers))
            .map(|chunk| {
                scope.spawn(move || {
                    chunk
                        .iter()
                        .map(|file| visit(file))
                        .collect::<io::Result<Vec<_>>>()
                })
            })
            .collect::<Vec<_>>();
        let mut results = Vec::with_capacity(listed.len());
        for worker in pending {
            let batch = worker
                .join()
                .map_err(|_| io::Error::other("source snapshot worker panicked"))??;
            results.extend(batch);
        }
        Ok(results)
    })
}

fn file_identity(file: &ProjectFile, snapshot: &ProjectFileSnapshot) -> SourceFileIdentity {
    SourceFileIdentity {
        path: path_string(file.rel_path()),
        size_bytes: u64::try_from(snapshot.bytes().len()).unwrap_or(u64::MAX),
        sha256: sha256_hex(snapshot.bytes()),
        bifrost_blob_oid: snapshot.oid().to_string(),
        origin: match snapshot.origin() {
            ProjectSourceOrigin::Disk => "disk".to_owned(),
            ProjectSourceOrigin::Overlay(revision) => format!("overlay:{}", revision.get()),
        },
    }
}

fn git_identity(root: &Path) -> (RootKind, Option<String>, Option<String>) {
    let Some(repository) = gitblob::discover(root) else {
        return (RootKind::Directory, None, None);
    };
    let Ok(head) = repository.head() else {
        return (RootKind::Git, None, None);
    };
    let Ok(commit) = head.peel_to_commit() else {
        return (
            RootKind::Git,
            head.target().map(|oid| oid.to_string()),
            None,
        );
    };
    let head_id = commit.id().to_string();
    let tree_id = commit.tree().ok().map(|tree| tree.id().to_string());
    (RootKind::Git, Some(head_id), tree_id)
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum StoreMode {
    Persistent,
    Ephemeral,
    Unavailable,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct StoreIdentity {
    pub mode: StoreMode,
    pub root: Option<String>,
    pub schema_identity: String,
}

impl StoreIdentity {
    pub fn persistent(root: impl AsRef<Path>) -> Self {
        Self::new(StoreMode::Persistent, Some(root.as_ref()))
    }

    pub fn ephemeral(root: impl AsRef<Path>) -> Self {
        Self::new(StoreMode::Ephemeral, Some(root.as_ref()))
    }

    pub fn unavailable() -> Self {
        Self::new(StoreMode::Unavailable, None)
    }

    fn new(mode: StoreMode, root: Option<&Path>) -> Self {
        Self {
            mode,
            root: root.map(|path| path_string(&canonical_path(path))),
            schema_identity: format!(
                "{STORE_PACKAGE}@{BIFROST_VERSION};schema={}",
                cache_db_schema_version()
            ),
        }
    }
}

#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq, Eq)]
pub struct QueryBudget {
    pub limits: BTreeMap<String, u64>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(tag = "status", content = "reason", rename_all = "snake_case")]
pub enum QueryTermination {
    Complete,
    Partial(String),
    BudgetExhausted(String),
    Cancelled,
    Failed(String),
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct ProviderRun {
    pub bifrost_version: String,
    pub bifrost_commit: String,
    pub language_manifest: Vec<String>,
    pub cargo_lock_sha256: String,
    pub analyzer_config_sha256: String,
    /// 实际激活模型及已校验运行时 publication 的身份，不冒充运行时制品摘要。
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub semantic_model_sha256: Option<String>,
    pub runtime_digest: Option<String>,
    pub grammar_digest: Option<String>,
    pub store: StoreIdentity,
    pub analysis_generation: u64,
    pub query_scope: String,
    pub budget: QueryBudget,
    pub termination: QueryTermination,
    pub sha256: String,
}

#[derive(Serialize)]
struct ProviderRunIdentity<'a> {
    bifrost_version: &'a str,
    bifrost_commit: &'a str,
    language_manifest: &'a [String],
    cargo_lock_sha256: &'a str,
    analyzer_config_sha256: &'a str,
    #[serde(skip_serializing_if = "Option::is_none")]
    semantic_model_sha256: &'a Option<String>,
    runtime_digest: &'a Option<String>,
    grammar_digest: &'a Option<String>,
    store: &'a StoreIdentity,
    analysis_generation: u64,
    query_scope: &'a str,
    budget: &'a QueryBudget,
    termination: &'a QueryTermination,
}

impl ProviderRun {
    /// Capture the provider and execution identity used to produce one result.
    /// `runtime_digest` must be the digest of a real runtime artifact; `None`
    /// remains `None` and is never replaced by a synthetic value.
    #[allow(clippy::too_many_arguments)]
    pub fn capture(
        project: &dyn Project,
        config: &AnalyzerConfig,
        store: StoreIdentity,
        query_scope: impl Into<String>,
        budget: QueryBudget,
        termination: QueryTermination,
        runtime_digest: Option<String>,
        grammar_digest: Option<String>,
    ) -> Self {
        let language_manifest = project
            .analyzer_languages()
            .into_iter()
            .map(|language| format!("{:?}", language))
            .collect::<Vec<_>>();
        let cargo_lock_sha256 = sha256_hex(include_bytes!("../Cargo.lock"));
        let analyzer_config_sha256 = sha256_hex(format!("{config:#?}").as_bytes());
        let query_scope = query_scope.into();
        let analysis_generation = project.analysis_generation();
        let mut run = Self {
            bifrost_version: BIFROST_VERSION.to_owned(),
            bifrost_commit: BIFROST_COMMIT.to_owned(),
            language_manifest,
            cargo_lock_sha256,
            analyzer_config_sha256,
            semantic_model_sha256: None,
            runtime_digest,
            grammar_digest,
            store,
            analysis_generation,
            query_scope,
            budget,
            termination,
            sha256: String::new(),
        };
        run.refresh_identity();
        run
    }

    /// 绑定查询实际使用的模型集合，并重新计算整个 ProviderRun 身份。
    ///
    /// 使用 Bifrost 的真实 active-set 和稳定 publication evidence digest；
    /// 不使用变化的 acquisition ID，不将合成模型身份写入 runtime_digest。
    pub fn with_semantic_models(mut self, workspace: &brokk_bifrost_analysis::analyzer::WorkspaceAnalyzer) -> Self {
        self.semantic_model_sha256 = workspace.analyzer().active_semantic_model_snapshot().map(|snapshot| {
            let encoded = serde_json::to_vec(&(
                "rqg-native-model-context-v1",
                snapshot.active_models().active_model_set_hash(),
                snapshot.python_runtime().map(|publication| publication.evidence_digest),
            )).expect("native model identity contains only serializable values");
            sha256_hex(&encoded)
        });
        self.refresh_identity();
        self
    }

    /// 用同一个序列化 owner 生成初始与模型绑定后的摘要。
    fn refresh_identity(&mut self) {
        let identity = ProviderRunIdentity {
            bifrost_version: &self.bifrost_version,
            bifrost_commit: &self.bifrost_commit,
            language_manifest: &self.language_manifest,
            cargo_lock_sha256: &self.cargo_lock_sha256,
            analyzer_config_sha256: &self.analyzer_config_sha256,
            semantic_model_sha256: &self.semantic_model_sha256,
            runtime_digest: &self.runtime_digest,
            grammar_digest: &self.grammar_digest,
            store: &self.store,
            analysis_generation: self.analysis_generation,
            query_scope: &self.query_scope,
            budget: &self.budget,
            termination: &self.termination,
        };
        let encoded = serde_json::to_vec(&identity)
            .expect("ProviderRun identity contains only serializable fields");
        self.sha256 = sha256_hex(&encoded);
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct EvidenceEnvelope<T> {
    pub source_snapshot: SourceSnapshot,
    pub provider_run: ProviderRun,
    pub result: T,
    pub diagnostics: Vec<String>,
}

impl<T> EvidenceEnvelope<T> {
    pub fn new(
        source_snapshot: SourceSnapshot,
        provider_run: ProviderRun,
        result: T,
        diagnostics: Vec<String>,
    ) -> Self {
        Self {
            source_snapshot,
            provider_run,
            result,
            diagnostics,
        }
    }

    pub fn ensure_join_compatible<U>(
        &self,
        other: &EvidenceEnvelope<U>,
    ) -> Result<(), JoinCompatibilityError> {
        ensure_join_compatible(
            &self.source_snapshot,
            &self.provider_run,
            &other.source_snapshot,
            &other.provider_run,
        )
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum JoinCompatibilityError {
    SourceSnapshotMismatch,
    ProviderRunMismatch,
}

impl std::fmt::Display for JoinCompatibilityError {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::SourceSnapshotMismatch => {
                formatter.write_str("evidence belongs to different source snapshots")
            }
            Self::ProviderRunMismatch => {
                formatter.write_str("evidence belongs to different provider runs")
            }
        }
    }
}

impl std::error::Error for JoinCompatibilityError {}

pub fn ensure_join_compatible(
    left_snapshot: &SourceSnapshot,
    left_run: &ProviderRun,
    right_snapshot: &SourceSnapshot,
    right_run: &ProviderRun,
) -> Result<(), JoinCompatibilityError> {
    if left_snapshot.sha256 != right_snapshot.sha256 {
        return Err(JoinCompatibilityError::SourceSnapshotMismatch);
    }
    if left_run.sha256 != right_run.sha256 {
        return Err(JoinCompatibilityError::ProviderRunMismatch);
    }
    Ok(())
}

fn canonical_path(path: &Path) -> PathBuf {
    path.canonicalize().unwrap_or_else(|_| path.to_path_buf())
}

fn path_string(path: &Path) -> String {
    path.to_string_lossy().replace('\\', "/")
}

fn sha256_hex(bytes: &[u8]) -> String {
    let digest = Sha256::digest(bytes);
    let mut output = String::with_capacity(64);
    for byte in digest {
        use std::fmt::Write as _;
        write!(&mut output, "{byte:02x}").expect("writing to String cannot fail");
    }
    output
}

#[cfg(test)]
mod tests {
    use super::*;
    use brokk_bifrost_core::analyzer::project::FilesystemProject;
    use std::fs;
    use std::process::Command;
    use std::sync::atomic::{AtomicU64, Ordering};

    static NEXT_TEMP: AtomicU64 = AtomicU64::new(1);

    fn temp_root(label: &str) -> PathBuf {
        let path = std::env::temp_dir().join(format!(
            "rqg-provenance-{label}-{}-{}",
            std::process::id(),
            NEXT_TEMP.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir_all(&path).unwrap();
        path
    }

    fn capture_run(project: &dyn Project, query_scope: &str) -> ProviderRun {
        ProviderRun::capture(
            project,
            &AnalyzerConfig::default(),
            StoreIdentity::ephemeral(project.root()),
            query_scope,
            QueryBudget::default(),
            QueryTermination::Complete,
            None,
            None,
        )
    }

    #[test]
    fn non_git_file_change_changes_snapshot_identity() {
        let root = temp_root("non-git");
        fs::create_dir_all(root.join("src")).unwrap();
        fs::write(root.join("src/lib.rs"), b"pub fn before() {}\n").unwrap();
        let project = FilesystemProject::new(&root).unwrap();

        let before = SourceSnapshot::capture(&project).unwrap();
        fs::write(root.join("src/lib.rs"), b"pub fn after() {}\n").unwrap();
        let after = SourceSnapshot::capture(&project).unwrap();

        assert_ne!(before.sha256, after.sha256);
        assert_eq!(before.root_kind, RootKind::Directory);
        assert_eq!(before.git_head, None);
        assert_eq!(before.git_tree, None);
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn git_head_and_tree_are_captured_and_dirty_content_changes_snapshot() {
        let root = temp_root("git");
        fs::write(root.join("lib.rs"), b"pub fn before() {}\n").unwrap();
        for args in [
            vec!["init"],
            vec!["config", "user.email", "rqg@example.invalid"],
            vec!["config", "user.name", "RQG provenance test"],
            vec!["add", "lib.rs"],
            vec!["commit", "-m", "initial"],
        ] {
            let output = Command::new("git")
                .arg("-C")
                .arg(&root)
                .args(args)
                .output()
                .unwrap();
            assert!(
                output.status.success(),
                "{}",
                String::from_utf8_lossy(&output.stderr)
            );
        }
        let project = FilesystemProject::new(&root).unwrap();
        let before = SourceSnapshot::capture(&project).unwrap();
        fs::write(root.join("lib.rs"), b"pub fn dirty() {}\n").unwrap();
        let after = SourceSnapshot::capture(&project).unwrap();

        assert_eq!(before.root_kind, RootKind::Git);
        assert!(before.git_head.is_some());
        assert!(before.git_tree.is_some());
        assert_eq!(before.git_head, after.git_head);
        assert_eq!(before.git_tree, after.git_tree);
        assert_ne!(before.sha256, after.sha256);
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn joins_require_same_snapshot_and_provider_run() {
        let root = temp_root("join");
        fs::write(root.join("lib.rs"), b"pub fn same() {}\n").unwrap();
        let project = FilesystemProject::new(&root).unwrap();
        let snapshot = SourceSnapshot::capture(&project).unwrap();
        let run = capture_run(&project, "workspace");
        let left = EvidenceEnvelope::new(snapshot.clone(), run.clone(), (), Vec::new());
        let same = EvidenceEnvelope::new(snapshot.clone(), run.clone(), (), Vec::new());
        assert_eq!(left.ensure_join_compatible(&same), Ok(()));

        fs::write(root.join("lib.rs"), b"pub fn changed() {}\n").unwrap();
        let changed_snapshot = SourceSnapshot::capture(&project).unwrap();
        let changed_source = EvidenceEnvelope::new(changed_snapshot, run.clone(), (), Vec::new());
        assert_eq!(
            left.ensure_join_compatible(&changed_source),
            Err(JoinCompatibilityError::SourceSnapshotMismatch)
        );

        let changed_run = EvidenceEnvelope::new(
            snapshot,
            capture_run(&project, "subset:src"),
            (),
            Vec::new(),
        );
        assert_eq!(
            left.ensure_join_compatible(&changed_run),
            Err(JoinCompatibilityError::ProviderRunMismatch)
        );
        fs::remove_dir_all(root).unwrap();
    }
}
