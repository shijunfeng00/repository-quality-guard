//! Raw source identity of a Bifrost artifact, separate from parse identity.

use std::cell::RefCell;
use std::collections::BTreeMap;
use std::path::Path;

use brokk_bifrost_analysis::analyzer::semantic::{
    SemanticArtifact, SemanticArtifactKey, SemanticWork, StableDigest,
};
use brokk_bifrost_core::analyzer::model::Language;
use brokk_bifrost_core::cancellation::CancellationToken;

use crate::WorkspaceAnalyzer;

/// Request-local source validation shared by semantic and call projections.
pub struct SemanticSourceEvidence<'a> {
    workspace: &'a WorkspaceAnalyzer,
    cancellation: &'a CancellationToken,
    validated_csharp: RefCell<BTreeMap<SemanticArtifactKey, Option<String>>>,
}

impl<'a> SemanticSourceEvidence<'a> {
    pub fn new(workspace: &'a WorkspaceAnalyzer, cancellation: &'a CancellationToken) -> Self {
        Self {
            workspace,
            cancellation,
            validated_csharp: RefCell::default(),
        }
    }

    /// Return the raw source SHA-256, suitable for joining a SourceSnapshot.
    pub fn sha256(&self, artifact: &SemanticArtifact) -> Option<String> {
        if self.cancellation.is_cancelled() {
            return None;
        }
        let key = artifact.key();
        if key.language().language() != Language::CSharp {
            return Some(key.revision().content().to_string());
        }
        if let Some(cached) = self.validated_csharp.borrow().get(key) {
            return cached.clone();
        }
        let raw = self.csharp_source_sha256(key);
        self.validated_csharp
            .borrow_mut()
            .insert(key.clone(), raw.clone());
        raw
    }

    fn csharp_source_sha256(&self, key: &SemanticArtifactKey) -> Option<String> {
        let analyzer = self.workspace.analyzer();
        let file = analyzer
            .project()
            .file_by_rel_path(Path::new(key.path().as_str()))?;
        // Bifrost derives the complete artifact key, including the selected
        // parse variant, from one atomic read of the exact source bytes.
        let current = self
            .workspace
            .current_program_semantics_artifact_source(
                &file,
                SemanticWork::default_limits().source_bytes,
            )
            .ok()??;
        (current.key() == key && analyzer.indexed_source_matches(&file, current.source()))
            .then(|| StableDigest::sha256(current.source()).to_string())
    }
}
