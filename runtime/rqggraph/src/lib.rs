//! RQG's embedded multi-language Graph engine.
//!
//! Bifrost's selected Rust source closure is maintained in this workspace.
//! Registry dependencies remain external Cargo dependencies pinned by Cargo.lock.

use brokk_bifrost_analysis::analyzer::Language;
use brokk_bifrost_analysis::analyzer::languages::LanguageSupport;

pub use brokk_bifrost_analysis::analyzer::WorkspaceAnalyzer;
pub use brokk_bifrost_core::analyzer::config::AnalyzerConfig;
pub use brokk_bifrost_core::analyzer::project::{FilesystemProject, Project};
pub use brokk_bifrost_core::retention_budget::RetentionBudget;
pub use brokk_bifrost_tools::searchtools::{
    GetDeclarationResult, GetDefinitionParams, GetDefinitionResult, GetTypeParams, GetTypeResult,
    SearchSymbolHit, SearchSymbolRange, SearchSymbolsFile, SearchSymbolsParams,
    SearchSymbolsResult, UsageGraphCallSite, UsageGraphEdge, UsageGraphFileNote,
    UsageGraphIncompleteReason, UsageGraphNode, UsageGraphParams, UsageGraphResult,
    UsageGraphScopeObligation, UsageGraphTruncatedSymbol, UsageGraphWithheldCallee,
    UsageGraphWithheldReference, get_declarations_by_location, get_definitions_by_location,
    get_type_by_location, search_symbols, usage_graph,
};

unsafe extern "Rust" {
    /// @brief 读取必选 Tools 装配层唯一持有的 Store 语言能力表。
    fn __brokk_bifrost_store_language_supports_v1()
    -> &'static brokk_bifrost_analysis::analyzer::store::StoreLanguageTable;
}

pub fn language_support(language: Language) -> Option<&'static dyn LanguageSupport> {
    brokk_bifrost_analysis::analyzer::languages::language_support(language)
}

pub fn store_language_supports()
-> &'static brokk_bifrost_analysis::analyzer::store::StoreLanguageTable {
    // SAFETY: 必选 bifrost-tools 唯一定义该 Rust ABI 符号；它无参数，并返回
    // OnceLock 持有的静态语言表，不要求调用方建立额外前置条件。
    unsafe { __brokk_bifrost_store_language_supports_v1() }
}

pub mod workspace;
pub use workspace::open_workspace;

pub mod facts;
pub use facts::FactsAdapter;

pub mod catalog;
pub use catalog::{ApiCatalogResult, build_api_catalog, render_api_catalog};

pub mod provenance;
pub use provenance::{
    CoverageScope, EvidenceCoverage, EvidenceEnvelope, FileOmission, JoinCompatibilityError,
    ProviderRun, QueryBudget, QueryTermination, RootKind, SourceFileIdentity, SourceSnapshot,
    StoreIdentity, StoreMode, ensure_join_compatible,
};

pub mod semantic_source;
pub mod call_semantics;
pub use call_semantics::{
    ArgumentBindingStatus, ArgumentBindingWitness, CallAnalysisWork, CallBindingEvidence,
    CallBindingIssueWitness, CallCallerInventoryCoverage, CallDiagnostic, CallDirection,
    CallProofAuthority, CallSemanticsEvidence, CallSourceAnchor, CallSourceRange,
    CallTargetCertainty, CallUsageProof, CallWitness, FormalBindingWitness, ReceiverBindingWitness,
    bind_call_sites, bind_call_sites_with_evidence, call_binding_diagnostics,
    call_return_diagnostics, incoming_call_witnesses, outgoing_call_witnesses,
};
