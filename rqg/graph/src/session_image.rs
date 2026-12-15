//! Audit-owned images use the original repository's content store. Live sessions
//! keep their ordinary byte-for-byte verification and never enter this path.
use std::error::Error;
use std::path::{Path, PathBuf};
use std::sync::Arc;

use brokk_bifrost_analysis::analyzer::{
    tree_sitter_analyzer::RevisionBlobIdentities,
    workspace::{SharedAnalyzerCache, WorkspaceProjectionLease},
};
use brokk_bifrost_core::analyzer::{Language, project::Project};
use brokk_bifrost_core::cancellation::CancellationToken;
use brokk_bifrost_core::gitblob::has_object_database;
use brokk_bifrost_core::retention_budget::RetentionBudget;
use rqg_graph::provenance::SourceSnapshot;
use rqg_graph::{AnalyzerConfig, WorkspaceAnalyzer};

pub(super) struct SessionImage {
    pub origin: PathBuf,
    pub persistent: bool,
    pub scope: String,
    #[cfg(unix)]
    stamps: Vec<(PathBuf, Stamp)>,
}

#[cfg(unix)]
type Stamp = (u64, u64, i64, i64, u64);

#[cfg(unix)]
fn stamp(path: &Path) -> std::io::Result<Stamp> {
    use std::os::unix::fs::MetadataExt;
    let meta = path.symlink_metadata()?;
    if !(meta.is_file() || meta.is_dir()) || !meta.permissions().readonly() {
        return Err(std::io::Error::other(
            "invalid or writable Graph image entry",
        ));
    }
    Ok((
        meta.dev(),
        meta.ino(),
        meta.ctime(),
        meta.ctime_nsec(),
        meta.len(),
    ))
}

impl SessionImage {
    pub fn open(root: &Path) -> Result<Option<Self>, Box<dyn Error>> {
        let Some(binding) = std::env::var_os("RQG_PRIVATE_AUDIT_IMAGE") else {
            return Ok(None);
        };
        let binding: serde_json::Value = serde_json::from_str(&binding.to_string_lossy())?;
        let origin = PathBuf::from(binding["origin"].as_str().ok_or("missing image origin")?);
        if !origin.is_absolute()
            || !origin.is_dir()
            || origin.canonicalize()? != origin
            || origin == root
            || binding["image"].as_str() != root.to_str()
            || root.join(".git").exists()
        {
            return Err("invalid Graph image or origin".into());
        }
        let scope = binding["scope"]
            .as_str()
            .filter(|s| s.len() == 64 && s.bytes().all(|b| b.is_ascii_hexdigit()))
            .ok_or("invalid image scope")?
            .to_owned();
        let persistent = binding["git"].as_bool().ok_or("missing origin kind")?;
        if persistent && !has_object_database(&origin) {
            return Err("Graph image origin has no git object database".into());
        }
        #[cfg(unix)]
        let stamps = {
            let mut pending = vec![root.to_path_buf()];
            let mut stamps = Vec::new();
            while let Some(path) = pending.pop() {
                let identity = stamp(&path)?;
                if path.is_dir() {
                    for child in path.read_dir()? {
                        pending.push(child?.path());
                    }
                }
                stamps.push((path, identity));
            }
            stamps
        };
        Ok(Some(Self {
            origin,
            scope,
            persistent,
            #[cfg(unix)]
            stamps,
        }))
    }

    /// All files and their parent directories were published read-only. A
    /// replacement, chmod, content change or namespace edit invalidates the view.
    pub fn verify(&self) -> Result<(), Box<dyn Error>> {
        #[cfg(unix)]
        for (path, expected) in &self.stamps {
            if stamp(path)? != *expected {
                return Err("source snapshot changed: discard the Graph image".into());
            }
        }
        Ok(())
    }

    pub fn workspace(
        &self,
        project: Arc<dyn Project>,
        config: AnalyzerConfig,
        python_only: bool,
        snapshot: &SourceSnapshot,
        budget: &RetentionBudget,
    ) -> Result<(WorkspaceAnalyzer, WorkspaceProjectionLease), Box<dyn Error>> {
        let cache = SharedAnalyzerCache::open_with_budget(
            &self.origin,
            &CancellationToken::default(),
            budget,
        )?;
        let lease = cache.claim_revision_workspace(project.root());
        let mut written = Vec::with_capacity(snapshot.files.len());
        for file in &snapshot.files {
            written.push((PathBuf::from(&file.path), file.bifrost_blob_oid.parse()?));
        }
        let blobs = Arc::new(RevisionBlobIdentities::new(written, vec![]));
        let languages = python_only.then(|| std::collections::BTreeSet::from([Language::Python]));
        let workspace = WorkspaceAnalyzer::build_revision_image_with_budget(
            project,
            config,
            languages.as_ref(),
            Some(&cache),
            blobs,
            budget,
        )?;
        Ok((workspace, lease))
    }
}
