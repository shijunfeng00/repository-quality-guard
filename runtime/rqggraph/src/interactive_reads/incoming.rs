//! Reuse only the recursive projection, never the inventory of possible callers.
//! All sites of a declaration share a native definition batch and one read set.
use super::{Context, Value, capture_query_reads, json};
use brokk_bifrost_analysis::analyzer::i_analyzer::read_attribution_records_reads;
use crate::entry_coverage::{EntryReferences, project_entry_references};
use brokk_bifrost_analysis::analyzer::CodeUnit;
use brokk_bifrost_analysis::analyzer::usages::call_relations::{CallRelationWork, IncomingEvidence};
use brokk_bifrost_analysis::analyzer::usages::{
    CallRelationDiagnostic, CallRelationDiagnosticCode, CallRelationResult, QueryResult, UsageQueryCompletion,
};

type Projection = (Option<Option<EntryReferences>>, Option<Value>);

pub(crate) struct Incoming<'a> {
    session: Option<(&'a Context<'a>, &'a str)>,
    targets: &'a [CodeUnit],
    prior: &'a [Option<super::Pending>],
    max_files: usize,
    max_sites: usize,
    results: Vec<Projection>,
}

impl<'a> Incoming<'a> {
    pub(crate) fn new(
        session: Option<(&'a Context<'a>, &'a str)>, targets: &'a [CodeUnit],
        prior: &'a [Option<super::Pending>], max_files: usize, max_sites: usize,
    ) -> Self {
        Self { session, targets, prior, max_files, max_sites,
            results: (0..targets.len()).map(|_| (None, None)).collect() }
    }

    pub(crate) fn clear(&mut self) {
        self.results.iter_mut().for_each(|row| *row = (None, None));
    }

    pub(crate) fn take(&mut self, position: usize) -> Projection {
        std::mem::take(&mut self.results[position])
    }
}

fn reusable(diagnostics: &[CallRelationDiagnostic]) -> bool {
    diagnostics.iter().all(|d| matches!(d.code,
        CallRelationDiagnosticCode::CandidatesOmitted | CallRelationDiagnosticCode::TargetsAmbiguous))
}

impl IncomingEvidence for Incoming<'_> {
    fn references(&mut self, index: usize, query: &QueryResult) {
        if query.completion == UsageQueryCompletion::Complete && query.graph_failure.is_none()
            && !query.candidate_files_truncated && !query.source_bytes_truncated
        {
            self.results[index].0 = Some(project_entry_references(query, self.max_files, self.max_sites));
        }
    }

    fn recursive(&mut self, index: usize, points: &[(usize, usize)],
        solve: Box<dyn FnOnce() -> CallRelationResult + '_>) -> CallRelationResult {
        let Some((context, scope)) = self.session else { return solve() };
        let analyzer = context.workspace.analyzer();
        // A parent ledger would need all outgoing edges, including non-self ones.
        if read_attribution_records_reads(|| analyzer.read_ledger_attached()) { return solve() }
        let target = &self.targets[index];
        let path = target.source().rel_path().to_string_lossy().into_owned();
        let Some(hash) = context.hashes.get(path.as_str()) else { return solve() };
        let selector = json!(["incoming-recursive-v1", path, hash, target.declaration_id().to_string(), points]);
        let profile = std::env::var_os("RQG_GRAPH_PROFILE").is_some();
        if let Some(pending) = &self.prior[index]
            && let Some(saved) = context.finish(&selector, pending)
            && let Ok((bytes, diagnostics)) = serde_json::from_value::<(usize, Vec<CallRelationDiagnostic>)>(saved.document.clone())
            && reusable(&diagnostics)
        {
            if profile { eprintln!("[RQG-PROFILE] recursive replay sites={}", points.len()); }
            return CallRelationResult {
                diagnostics,
                work: CallRelationWork { scanned_files: 1, scanned_source_bytes: bytes, examined_candidates: points.len() },
                ..CallRelationResult::default()
            };
        }
        if context.committed_tree.is_none() { return solve() }
        let (result, ledger) = capture_query_reads(analyzer, || {
            brokk_bifrost_js_ts_analysis::analyzer::usages::get_definition::js_ts::with_recursive_projection(true, solve)
        });
        // Only the empty self-edge projection is stored. Omission diagnostics
        // remain visible; this never converts an open inventory into a closed one.
        if !result.cancelled && !result.truncated && ledger.budget_dependences() == 0
            && result.work.scanned_files == 1 && result.work.examined_candidates == points.len()
            && reusable(&result.diagnostics) && !result.sites.iter().any(|site| site.callee == *target)
            && let Some(keys) = ledger.publishable_keys()
        {
            let document = json!([result.work.scanned_source_bytes, result.diagnostics]);
            self.results[index].1 = context.receipt(selector, scope, keys, document);
        }
        if profile {
            eprintln!("[RQG-PROFILE] recursive capture sites={} publish={} keys={} refusal={:?} budget={} truncated={}",
                points.len(), self.results[index].1.is_some(), ledger.len(), ledger.first_refusal(), ledger.budget_dependences(), result.truncated);
        }
        result
    }
}
