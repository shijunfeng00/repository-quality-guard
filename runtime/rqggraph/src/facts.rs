use std::collections::BTreeSet;

use brokk_bifrost_analysis::analyzer::structural::{
    MaterializationFileResult, materialization_for_file,
};
use brokk_bifrost_analysis::analyzer::usages::{
    CallRelationResult, CallRelationService, MemberFamilyAnswer, MemberFamilyProvider, QueryResult,
    ReferenceEngine,
};
use brokk_bifrost_analysis::analyzer::{
    AnalyzerQueryScope, CodeUnit, IAnalyzer, ImportAnalysisProvider, ImportInfo, ParseCompleteness,
    ProjectFile, QueryScope, TypeHierarchyProvider,
};
use brokk_bifrost_core::analyzer::capabilities::HierarchyAnswer;

/// A language-neutral view over Bifrost's native workspace facts.
///
/// Results remain native Bifrost types. Unsupported providers stay `None`;
/// partial coverage, proof tiers, identities, ranges, and diagnostics are not
/// normalized into RQG-specific empty or exact results.
pub struct FactsAdapter<'a> {
    analyzer: &'a dyn IAnalyzer,
}

impl<'a> FactsAdapter<'a> {
    pub fn new(analyzer: &'a dyn IAnalyzer) -> Self {
        Self { analyzer }
    }

    pub fn declarations(&self, file: &ProjectFile) -> BTreeSet<CodeUnit> {
        self.analyzer.declarations(file)
    }

    pub fn parse_completeness(&self, file: &ProjectFile) -> ParseCompleteness {
        self.analyzer.parse_completeness(file)
    }

    pub fn import_provider(&self, file: &ProjectFile) -> Option<&dyn ImportAnalysisProvider> {
        self.analyzer.import_analysis_provider_for_file(file)
    }

    pub fn imports(&self, file: &ProjectFile) -> Option<Vec<ImportInfo>> {
        let provider = self.import_provider(file)?;
        let by_file = provider.import_infos_for_files(std::slice::from_ref(file))?;
        by_file.get(file).cloned()
    }

    pub fn exports(&self, file: &ProjectFile) -> MaterializationFileResult {
        materialization_for_file(self.analyzer, file)
    }

    pub fn references(
        &self,
        overloads: &[CodeUnit],
        max_files: usize,
        max_usages: usize,
    ) -> QueryResult {
        ReferenceEngine::new().query(self.analyzer, overloads, max_files, max_usages)
    }

    pub fn outgoing_calls(&self, caller: &CodeUnit, max_sites: usize) -> CallRelationResult {
        let scope = AnalyzerQueryScope::new(self.analyzer);
        CallRelationService::outgoing(self.analyzer, scope.token(), caller, max_sites)
    }

    /// Preserve the single-target limits while sharing native usage discovery.
    pub fn incoming_batch(
        &self,
        targets: &[CodeUnit],
        max_files: usize,
        max_candidates: usize,
    ) -> Vec<CallRelationResult> {
        self.incoming_with_evidence(targets, max_files, max_candidates, None)
    }

    pub fn incoming_with_evidence(
        &self,
        targets: &[CodeUnit],
        max_files: usize,
        max_candidates: usize,
        evidence: Option<&mut dyn brokk_bifrost_analysis::analyzer::usages::call_relations::IncomingEvidence>,
    ) -> Vec<CallRelationResult> {
        use brokk_bifrost_analysis::analyzer::usages::{CallRelationLimits, FuzzyResult};
        let scope = AnalyzerQueryScope::new(self.analyzer);
        CallRelationService::incoming_batch_with_evidence(
            self.analyzer,
            scope.token(),
            targets,
            CallRelationLimits {
                max_files,
                max_candidates,
                max_source_bytes: usize::MAX,
            },
            FuzzyResult::MAX_UNPROVEN_HITS_PER_SYMBOL,
            None,
            evidence,
        )
    }

    pub fn incoming_calls(
        &self,
        target: &CodeUnit,
        max_files: usize,
        max_sites: usize,
    ) -> CallRelationResult {
        let scope = AnalyzerQueryScope::new(self.analyzer);
        CallRelationService::incoming(self.analyzer, scope.token(), target, max_files, max_sites)
    }

    pub fn type_hierarchy_provider(&self) -> Option<&dyn TypeHierarchyProvider> {
        self.analyzer.type_hierarchy_provider()
    }

    pub fn direct_ancestors(&self, unit: &CodeUnit) -> Option<HierarchyAnswer> {
        self.type_hierarchy_provider()
            .map(|provider| provider.get_direct_ancestors(unit))
    }

    pub fn direct_descendants(&self, unit: &CodeUnit) -> Option<HierarchyAnswer> {
        self.type_hierarchy_provider()
            .map(|provider| provider.get_direct_descendants(unit))
    }

    pub fn member_family(
        &self,
        member: &CodeUnit,
        cancellation: Option<&brokk_bifrost_core::cancellation::CancellationToken>,
    ) -> Option<MemberFamilyAnswer> {
        self.analyzer
            .member_family_provider()
            .map(|provider: &dyn MemberFamilyProvider| provider.member_family(member, cancellation))
    }
}
