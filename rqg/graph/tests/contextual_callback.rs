//! Real Go provider proof for a bounded callback context.
#![cfg(feature = "flow")]

use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::{SystemTime, UNIX_EPOCH};

use brokk_bifrost_analysis::analyzer::semantic::{
    CandidateCoverage, DispatchOracle, EvidenceCompleteness, OracleLimits, ProcedureHandle, ProofStatus,
    SemanticArtifact, SemanticBudget, SemanticRequest,
};
use brokk_bifrost_core::analyzer::config::AnalyzerConfig;
use brokk_bifrost_core::analyzer::project::{FilesystemProject, Project};
use brokk_bifrost_core::cancellation::CancellationToken;
use brokk_bifrost_flow::dataflow::SemanticInputStatus;
use brokk_bifrost_flow::value_flow::{
    ContextualClosureLimits, ContextualDiscoveredClosure, ValueFlowCache,
    WorkspaceValueFlowProvider, discover_contextual_closure,
};
use rqg_graph::open_workspace;

struct WorkspaceDir(PathBuf);
impl Drop for WorkspaceDir {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn procedure(artifact: &Arc<SemanticArtifact>, path: &[&str]) -> ProcedureHandle {
    let candidates = artifact.procedures().iter().filter(|procedure| {
        let segments = procedure.locator().declaration().segments();
        let names = segments.iter().filter_map(|segment| segment.name()).collect::<Vec<_>>();
        names.ends_with(path)
    }).collect::<Vec<_>>();
    assert_eq!(candidates.len(), 1, "unique procedure {path:?}");
    artifact.procedure_handle(candidates[0].id()).expect("procedure handle")
}

fn query(
    provider: &WorkspaceValueFlowProvider<'_>,
    root: &ProcedureHandle,
    max_contexts: usize,
) -> ContextualDiscoveredClosure {
    let mut budget = SemanticBudget::default();
    let cancellation = CancellationToken::default();
    discover_contextual_closure(
        provider,
        root,
        ContextualClosureLimits {
            max_procedures: 32,
            max_contexts,
            oracle: OracleLimits::default(),
        },
        &mut budget,
        &cancellation,
    ).expect("native bounded contextual acquisition")
}

#[test]
fn go_contextual_callback_requires_exact_entering_call_and_remains_bounded() {
    let nonce = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos();
    let root = WorkspaceDir(std::env::temp_dir().join(format!(
        "rqg-contextual-callback-{}-{nonce}", std::process::id()
    )));
    fs::create_dir_all(&root.0).expect("fixture directory");
    fs::write(root.0.join("go.mod"), "module example.com/probe\n\ngo 1.22\n").unwrap();
    fs::write(root.0.join("main.go"), r#"package main
var saved func() int
func invoke(work func() int) int { return work() }
func ignore(work func() int) int { return 0 }
func store(work func() int) { saved = work }
func positive() int { local := func() int { return 23 }; return invoke(local) }
func noInvoke() int { local := func() int { return 23 }; return ignore(local) }
func escaped() { local := func() int { return 23 }; store(local) }
func main() { println(positive(), noInvoke()); escaped(); println(saved()) }
"#).unwrap();

    let project: Arc<dyn Project> = Arc::new(FilesystemProject::new(&root.0).unwrap());
    let workspace = open_workspace(project, AnalyzerConfig::default()).unwrap();
    let files = workspace.analyzer().project().all_files().unwrap();
    let file = files.iter().find(|file| file.rel_path() == Path::new("main.go")).unwrap();
    let cancellation = CancellationToken::default();
    let mut budget = SemanticBudget::default();
    let materialization = workspace.materialize_program_semantics(
        file, &mut SemanticRequest::new(&mut budget, &cancellation),
    ).expect("materialize real Go semantics");
    let artifact = materialization.available_value().expect("available semantic artifact");
    let positive = procedure(artifact, &["positive"]);
    let invoke = procedure(artifact, &["invoke"]);
    let expected_closure = procedure(artifact, &["positive", "local"]);
    let no_invoke = procedure(artifact, &["noInvoke"]);
    let escaped = procedure(artifact, &["escaped"]);
    let provider = WorkspaceValueFlowProvider::new(&workspace, ValueFlowCache::default());

    let [callback_call] = invoke.semantics().call_sites() else {
        panic!("invoke has one indirect call");
    };
    let callback_handle = invoke.call_site_handle(callback_call.id).unwrap();
    let contextless = workspace.semantic_oracle_provider().resolve_call(
        &callback_handle, &mut SemanticRequest::new(&mut budget, &cancellation),
    ).expect("contextless native dispatch");
    assert!(!contextless.is_complete(), "unknown input must not close callback");
    assert!(contextless.available_value().is_none_or(|answer| answer.argument_callable().is_none()));

    let found = query(&provider, &positive, 64);
    assert!(!found.truncated, "fixture context should fit within bounds");
    let matches = found.dispatch.iter().filter_map(|row| {
        let dispatch = row.answer.available_value()?;
        let proof = dispatch.argument_callable()?;
        Some((row, dispatch, proof))
    }).collect::<Vec<_>>();
    assert_eq!(matches.len(), 1, "one actual callback call context");
    let (row, dispatch, proof) = matches[0];
    assert!(row.answer.is_complete(), "contextual dispatch must be complete");
    assert_eq!(row.call.procedure().durable_key(), invoke.durable_key());
    assert!(!row.context.was_truncated());
    assert_eq!(row.context.calls().len(), 1);
    assert_eq!(row.context.calls()[0], *proof.entering_call());
    assert_eq!(proof.entering_call().procedure().durable_key(), positive.durable_key());
    assert_eq!(proof.callee().durable_key(), invoke.durable_key());
    assert_eq!(proof.formal_ordinal(), 0);
    assert_eq!(proof.closure().durable_key(), expected_closure.durable_key());
    assert_eq!(proof.actual().procedure().durable_key(), positive.durable_key());
    assert_eq!(proof.creation().procedure().durable_key(), positive.durable_key());
    assert!(!proof.binding().is_empty());
    assert_eq!(dispatch.coverage(), CandidateCoverage::Exhaustive);
    assert!(dispatch.boundaries().is_empty());
    assert_eq!(dispatch.candidates().len(), 1);
    assert_eq!(dispatch.candidates()[0].target().durable_key(), expected_closure.durable_key());
    assert_eq!(dispatch.candidates()[0].proof(), &ProofStatus::Proven);
    assert_eq!(dispatch.candidates()[0].completeness(), &EvidenceCompleteness::Complete);

    for root in [&no_invoke, &escaped] {
        let answer = query(&provider, root, 64);
        assert!(!answer.dispatch.iter().any(|row|
            row.answer.available_value().is_some_and(|result| result.argument_callable().is_some())
        ), "passing or storing a closure is not a callback invocation");
    }

    let capped = query(&provider, &positive, 0);
    assert!(capped.truncated);
    assert_eq!(capped.status, SemanticInputStatus::Unknown);
    assert!(capped.dispatch.is_empty(), "a zero context budget proves no callback");
    // No claim about external, reflective or all-program entry follows from
    // this one context or from the absence of a row in a capped acquisition.
}
