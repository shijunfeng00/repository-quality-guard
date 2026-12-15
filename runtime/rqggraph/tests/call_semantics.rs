use std::fs;
use std::path::PathBuf;
use std::sync::Arc;
use std::time::{SystemTime, UNIX_EPOCH};

use brokk_bifrost_core::analyzer::config::AnalyzerConfig;
use brokk_bifrost_core::analyzer::project::{FilesystemProject, Project};
use rqg_graph::{
    QueryBudget, QueryTermination, SourceSnapshot, StoreIdentity, incoming_call_witnesses,
    open_workspace, outgoing_call_witnesses,
};

struct TemporaryWorkspace(PathBuf);

impl TemporaryWorkspace {
    fn rust(source: &str) -> Self {
        let nonce = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .expect("system clock is after Unix epoch")
            .as_nanos();
        let root =
            std::env::temp_dir().join(format!("rqg-call-semantics-{}-{nonce}", std::process::id()));
        fs::create_dir_all(root.join("src")).expect("create fixture source directory");
        fs::write(root.join("src/lib.rs"), source).expect("write Rust fixture");
        Self(root)
    }

    fn python(source: &str) -> Self {
        let nonce = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .expect("system clock is after Unix epoch")
            .as_nanos();
        let root = std::env::temp_dir().join(format!(
            "rqg-python-call-semantics-{}-{nonce}",
            std::process::id()
        ));
        fs::create_dir_all(&root).expect("create Python fixture directory");
        fs::write(root.join("caller.py"), source).expect("write Python fixture");
        Self(root)
    }
}

impl Drop for TemporaryWorkspace {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

#[test]
fn native_rust_call_witnesses_preserve_callsite_and_actual_formal_binding() {
    let fixture = TemporaryWorkspace::rust(
        r#"
            pub fn target(value: i32) -> i32 { value + 1 }

            pub struct Worker;

            impl Worker {
                pub fn method_target(&self, value: i32) -> i32 { value + 1 }
            }

            pub fn caller() -> i32 {
                let first = target(10);
                let second = target(first);
                let worker = Worker;
                worker.method_target(second)
            }
        "#,
    );
    let project = Arc::new(FilesystemProject::new(&fixture.0).expect("open Rust fixture"));
    let project_view: Arc<dyn Project> = project;
    let config = AnalyzerConfig::default();
    let workspace =
        open_workspace(Arc::clone(&project_view), config.clone()).expect("build Bifrost workspace");
    let analyzer = workspace.analyzer();
    let analyzed_project = analyzer.project();
    let files = analyzed_project.all_files().expect("list analyzed files");
    let rust_file = files
        .iter()
        .find(|file| file.rel_path().ends_with("src/lib.rs"))
        .expect("find Rust fixture file");
    let declarations = analyzer.declarations(rust_file);
    let caller = declarations
        .iter()
        .find(|unit| unit.is_function() && unit.identifier() == "caller")
        .expect("find caller declaration");
    let target = declarations
        .iter()
        .find(|unit| unit.identifier() == "target")
        .expect("find target declaration");
    let method_target = declarations
        .iter()
        .find(|unit| unit.identifier() == "method_target")
        .expect("find method target declaration");

    let source_snapshot =
        SourceSnapshot::capture(analyzed_project).expect("capture analyzed source snapshot");
    let provider_run = rqg_graph::ProviderRun::capture(
        analyzed_project,
        &config,
        StoreIdentity::ephemeral(analyzed_project.root()),
        "rust:src/lib.rs:caller->target",
        QueryBudget::default(),
        QueryTermination::Complete,
        None,
        None,
    );

    let outgoing = outgoing_call_witnesses(
        analyzer,
        caller,
        100,
        source_snapshot.clone(),
        provider_run.clone(),
    );
    assert_eq!(outgoing.result.witnesses.len(), 3);
    let method_witness = outgoing
        .result
        .witnesses
        .iter()
        .find(|witness| witness.callee_id == method_target.declaration_id().to_string())
        .expect("find method call witness");
    assert!(
        method_witness
            .receiver
            .is_some_and(|receiver| { receiver.start_byte < receiver.end_byte })
    );
    let free_function_witnesses = outgoing
        .result
        .witnesses
        .iter()
        .filter(|witness| witness.callee_id == target.declaration_id().to_string())
        .collect::<Vec<_>>();
    assert_eq!(free_function_witnesses.len(), 2);
    assert!(free_function_witnesses.iter().all(|witness| {
        witness.target_certainty == rqg_graph::CallTargetCertainty::Must
            && witness.proof == rqg_graph::CallUsageProof::Proven
            && witness.argument_binding == rqg_graph::ArgumentBindingStatus::Complete
            && witness.arguments.len() == 1
            && witness.arguments[0].formal_index == Some(0)
            && witness.arguments[0].formal_name.as_deref() == Some("value")
    }));
    assert_ne!(
        free_function_witnesses[0].call_site_id,
        free_function_witnesses[1].call_site_id
    );

    let incoming = incoming_call_witnesses(
        analyzer,
        target,
        100,
        100,
        source_snapshot.clone(),
        provider_run.clone(),
    );
    assert_eq!(incoming.result.witnesses.len(), 2);
    assert_eq!(
        incoming.result.caller_inventory,
        rqg_graph::CallCallerInventoryCoverage::Complete
    );

    let incoming_method = incoming_call_witnesses(
        analyzer,
        method_target,
        100,
        100,
        source_snapshot,
        provider_run,
    );
    assert_eq!(incoming_method.result.witnesses.len(), 1);
    assert!(incoming_method.result.witnesses[0].receiver.is_some());
}

#[test]
fn python_call_semantics_bind_positional_keyword_variadic_and_receiver_arguments() {
    let fixture = TemporaryWorkspace::python(
        r#"def target(a, b=2, *items, **options):
    return a

def required(value):
    return value

def spread_target(first, *items):
    return first

class Bare:
    pass

class Worker:
    def __init__(self):
        pass

    def method(self, value, extra=0):
        return value

def caller():
    first = target(1)
    second = target(1, 3, 4, 5)
    third = target(a=1, b=3, extra=4)
    worker = Worker()
    fourth = worker.method(9)
    missing = required()
    values = [2, 3]
    spread = spread_target(1, *values)
    bare = Bare()
    return first, second, third, fourth, missing, spread, bare
"#,
    );
    let project = Arc::new(FilesystemProject::new(&fixture.0).expect("open Python fixture"));
    let project_view: Arc<dyn Project> = project;
    let config = AnalyzerConfig::default();
    let workspace =
        open_workspace(Arc::clone(&project_view), config.clone()).expect("build Bifrost workspace");
    let analyzer = workspace.analyzer();
    let analyzed_project = analyzer.project();
    let files = analyzed_project.all_files().expect("list analyzed files");
    let python_file = files
        .iter()
        .find(|file| file.rel_path().ends_with("caller.py"))
        .expect("find Python fixture file");
    let declarations = analyzer.declarations(python_file);
    let caller = declarations
        .iter()
        .find(|unit| unit.is_function() && unit.identifier() == "caller")
        .expect("find caller declaration");
    let target = declarations
        .iter()
        .find(|unit| unit.is_function() && unit.identifier() == "target")
        .expect("find target declaration");
    let method = declarations
        .iter()
        .find(|unit| unit.is_function() && unit.identifier() == "method")
        .expect("find method declaration");
    let worker_class = declarations
        .iter()
        .find(|unit| unit.is_class() && unit.identifier() == "Worker")
        .expect("find Worker class declaration");
    let required = declarations
        .iter()
        .find(|unit| unit.is_function() && unit.identifier() == "required")
        .expect("find required declaration");
    let spread_target = declarations
        .iter()
        .find(|unit| unit.is_function() && unit.identifier() == "spread_target")
        .expect("find spread_target declaration");

    let source_snapshot =
        SourceSnapshot::capture(analyzed_project).expect("capture analyzed source snapshot");
    let provider_run = rqg_graph::ProviderRun::capture(
        analyzed_project,
        &config,
        StoreIdentity::ephemeral(analyzed_project.root()),
        "python:caller.py:caller->target",
        QueryBudget::default(),
        QueryTermination::Complete,
        None,
        None,
    );
    let outgoing = outgoing_call_witnesses(analyzer, caller, 100, source_snapshot, provider_run);
    let target_witnesses = outgoing
        .result
        .witnesses
        .iter()
        .filter(|witness| witness.callee_id == target.declaration_id().to_string())
        .collect::<Vec<_>>();
    assert_eq!(target_witnesses.len(), 3);
    let mut target_witnesses = target_witnesses;
    target_witnesses.sort_by_key(|witness| witness.range.start_line);

    assert_eq!(target_witnesses[0].arguments.len(), 1);
    assert_eq!(target_witnesses[0].arguments[0].formal_index, Some(0));
    assert_eq!(
        target_witnesses[0].arguments[0].formal_name.as_deref(),
        Some("a")
    );

    assert_eq!(
        target_witnesses[1]
            .arguments
            .iter()
            .map(|argument| (
                argument.formal_index,
                argument.formal_name.as_deref(),
                argument.variadic
            ))
            .collect::<Vec<_>>(),
        vec![
            (Some(0), Some("a"), false),
            (Some(1), Some("b"), false),
            (Some(2), Some("items"), true),
            (Some(2), Some("items"), true),
        ]
    );
    assert_eq!(
        target_witnesses[2]
            .arguments
            .iter()
            .map(|argument| (
                argument.formal_index,
                argument.formal_name.as_deref(),
                argument.variadic
            ))
            .collect::<Vec<_>>(),
        vec![
            (Some(0), Some("a"), false),
            (Some(1), Some("b"), false),
            (Some(3), Some("options"), true),
        ]
    );

    let constructor_witness = outgoing
        .result
        .witnesses
        .iter()
        .find(|witness| witness.callee_id == worker_class.declaration_id().to_string())
        .expect("find constructor call witness");
    assert_eq!(
        constructor_witness.argument_binding,
        rqg_graph::ArgumentBindingStatus::Complete
    );
    assert!(constructor_witness.arguments.is_empty());
    let constructor_receiver = constructor_witness
        .binding_evidence
        .receiver
        .as_ref()
        .expect("implicit constructor receiver evidence");
    assert_eq!(constructor_receiver.kind, "implicit");
    assert_eq!(constructor_receiver.formal_name.as_deref(), Some("self"));

    let method_witness = outgoing
        .result
        .witnesses
        .iter()
        .find(|witness| witness.callee_id == method.declaration_id().to_string())
        .expect("find receiver call witness");
    assert!(method_witness.receiver.is_some());
    let method_receiver = method_witness
        .binding_evidence
        .receiver
        .as_ref()
        .expect("method receiver binding evidence");
    assert_eq!(method_receiver.kind, "receiver");
    assert_eq!(method_receiver.formal_name.as_deref(), Some("self"));
    assert_eq!(
        method_witness
            .binding_evidence
            .defaulted_formals
            .iter()
            .map(|formal| (formal.formal_index, formal.formal_name.as_deref()))
            .collect::<Vec<_>>(),
        vec![(1, Some("extra"))]
    );
    assert_eq!(method_witness.arguments.len(), 1);
    // `formal_index` is the zero-based ordinal among ordinary formals;
    // the receiver is represented separately and does not occupy this index.
    assert_eq!(method_witness.arguments[0].formal_index, Some(0));
    assert_eq!(
        method_witness.arguments[0].formal_name.as_deref(),
        Some("value")
    );
    assert_eq!(
        target_witnesses[0]
            .binding_evidence
            .defaulted_formals
            .iter()
            .map(|formal| (
                formal.file.as_str(),
                formal.formal_index,
                formal.formal_name.as_deref()
            ))
            .collect::<Vec<_>>(),
        vec![("caller.py", 1, Some("b"))]
    );
    let defaulted_diagnostics = rqg_graph::call_binding_diagnostics(
        &target_witnesses[0].file,
        &target_witnesses[0].callee_symbol,
        target_witnesses[0].range,
        &target_witnesses[0].binding_evidence,
    );
    assert_eq!(defaulted_diagnostics.len(), 1);
    assert_eq!(defaulted_diagnostics[0].code, "defaulted_formal_witness");
    assert!(
        defaulted_diagnostics[0]
            .context
            .contains("default at caller.py:1-1")
    );

    let required_witness = outgoing
        .result
        .witnesses
        .iter()
        .find(|witness| witness.callee_id == required.declaration_id().to_string())
        .expect("find missing-required call witness");
    assert_eq!(
        required_witness
            .binding_evidence
            .missing_required_formals
            .iter()
            .map(|formal| (formal.formal_index, formal.formal_name.as_deref()))
            .collect::<Vec<_>>(),
        vec![(0, Some("value"))]
    );
    let required_diagnostics = rqg_graph::call_binding_diagnostics(
        &required_witness.file,
        &required_witness.callee_symbol,
        required_witness.range,
        &required_witness.binding_evidence,
    );
    assert_eq!(required_diagnostics.len(), 1);
    assert_eq!(required_diagnostics[0].code, "missing_required_argument");
    assert_eq!(
        required_diagnostics[0].reason_kind.as_deref(),
        Some("missing_required_formal")
    );

    let spread_witness = outgoing
        .result
        .witnesses
        .iter()
        .find(|witness| witness.callee_id == spread_target.declaration_id().to_string())
        .expect("find spread call witness");
    assert_eq!(spread_witness.binding_evidence.coverage, "partial");
    assert!(
        spread_witness
            .binding_evidence
            .issues
            .iter()
            .any(|issue| { issue.reason.as_deref() == Some("spread_not_expanded") })
    );
}

#[test]
fn legacy_omitted_python_call_candidates_are_retained_as_frontiers() {
    let fixture = TemporaryWorkspace::python("def caller():\n    missing_external()\n");
    let project = Arc::new(FilesystemProject::new(&fixture.0).expect("open Python fixture"));
    let project_view: Arc<dyn Project> = project;
    let config = AnalyzerConfig::default();
    let workspace =
        open_workspace(Arc::clone(&project_view), config.clone()).expect("build Bifrost workspace");
    let analyzer = workspace.analyzer();
    let analyzed_project = analyzer.project();
    let files = analyzed_project.all_files().expect("list analyzed files");
    let python_file = files
        .iter()
        .find(|file| file.rel_path().ends_with("caller.py"))
        .expect("find Python fixture file");
    let declarations = analyzer.declarations(python_file);
    let caller = declarations
        .iter()
        .find(|unit| unit.is_function() && unit.identifier() == "caller")
        .expect("find caller function declaration");

    let source_snapshot =
        SourceSnapshot::capture(analyzed_project).expect("capture analyzed source snapshot");
    let provider_run = rqg_graph::ProviderRun::capture(
        analyzed_project,
        &config,
        StoreIdentity::ephemeral(analyzed_project.root()),
        "python:caller.py:caller->missing_external",
        QueryBudget::default(),
        QueryTermination::Complete,
        None,
        None,
    );
    let outgoing = outgoing_call_witnesses(analyzer, caller, 100, source_snapshot, provider_run);

    assert_eq!(
        outgoing.result.proof_authority,
        rqg_graph::CallProofAuthority::Legacy
    );
    assert!(outgoing.result.witnesses.is_empty());
    assert_eq!(outgoing.result.frontiers.len(), 1);
    assert!(outgoing.result.frontier_diagnostics.is_empty());
    assert!(outgoing.result.callsite_inventory_complete);
    let frontier = &outgoing.result.frontiers[0];
    assert_eq!(frontier.callee, "missing_external");
    assert_eq!(frontier.candidate_count, 0);
    assert_eq!(frontier.kind, "unresolved");
    assert_eq!(frontier.reason, "call_relation_incomplete");
    assert_eq!(frontier.caller_id, caller.declaration_id().to_string());
    assert!(frontier.range.end_byte > frontier.range.start_byte);
    assert!(frontier.callee_range.end_byte > frontier.callee_range.start_byte);
    assert!(
        outgoing
            .result
            .diagnostics
            .iter()
            .any(|diagnostic| diagnostic.code == "candidates_omitted")
    );
}

#[test]
fn python_call_bindings_include_proven_normal_return_relation() {
    use brokk_bifrost_analysis::analyzer::semantic::oracle::call::CallBinding;
    use brokk_bifrost_analysis::analyzer::semantic::oracle::model::{
        OracleCallContext, ProcedurePortKind,
    };
    use brokk_bifrost_analysis::analyzer::semantic::oracle::{DispatchOracle, ValueFlowOracle};
    use brokk_bifrost_analysis::analyzer::semantic::{SemanticBudget, SemanticRequest};

    let fixture = TemporaryWorkspace::python(
        "def target(value):\n    return value\n\ndef caller():\n    result = target(7)\n    return result\n",
    );
    let project = Arc::new(FilesystemProject::new(&fixture.0).expect("open Python fixture"));
    let project_view: Arc<dyn Project> = project;
    let config = AnalyzerConfig::default();
    let workspace =
        open_workspace(Arc::clone(&project_view), config).expect("build Bifrost workspace");
    let analyzer = workspace.analyzer();
    let files = analyzer.project().all_files().expect("list files");
    let python_file = files
        .iter()
        .find(|file| file.rel_path().ends_with("caller.py"))
        .expect("find Python fixture file");
    let mut declarations = analyzer.all_declarations();
    let caller = declarations
        .find(|unit| unit.is_function() && unit.identifier() == "caller")
        .expect("find caller declaration");
    let calls = rqg_graph::FactsAdapter::new(analyzer).outgoing_calls(&caller, 10);
    assert_eq!(calls.sites.len(), 1);
    let site = &calls.sites[0];

    let cancellation = brokk_bifrost_analysis::CancellationToken::default();
    let mut budget = SemanticBudget::default();
    let mut request = SemanticRequest::new(&mut budget, &cancellation);
    let artifact_outcome = workspace
        .materialize_program_semantics(python_file, &mut request)
        .expect("materialize caller semantic artifact");
    let artifact = artifact_outcome
        .available_value()
        .expect("caller semantic artifact is available");
    let mut call_handle = None;
    for procedure in artifact.procedures() {
        let procedure_handle = artifact
            .procedure_handle(procedure.id())
            .expect("materialized procedure handle");
        for semantic_call in procedure.call_sites() {
            let mapping = procedure
                .source_mapping(semantic_call.source)
                .expect("call source mapping");
            let span = mapping.locator.anchor().span();
            if span.start_byte() as usize == site.range.start_byte
                && span.end_byte() as usize == site.range.end_byte
            {
                call_handle = procedure_handle.call_site_handle(semantic_call.id);
            }
        }
    }
    let call_handle = call_handle.expect("find exact semantic call-site handle");
    let oracle = workspace.semantic_oracle_provider();
    let dispatch_outcome = DispatchOracle::resolve_call(
        &oracle,
        &call_handle,
        &mut SemanticRequest::new(&mut budget, &cancellation),
    )
    .expect("resolve call target");
    let dispatch = dispatch_outcome
        .available_value()
        .expect("dispatch answer is available");
    assert!(dispatch.coverage().is_exhaustive());
    assert!(dispatch.boundaries().is_empty());
    assert_eq!(dispatch.candidates().len(), 1);
    let candidate = &dispatch.candidates()[0];
    let bindings_outcome = ValueFlowOracle::call_bindings(
        &oracle,
        &call_handle,
        candidate,
        &OracleCallContext::default(),
        &mut SemanticRequest::new(&mut budget, &cancellation),
    )
    .expect("materialize call bindings");
    let bindings = bindings_outcome
        .available_value()
        .expect("call bindings are available");
    assert!(bindings.coverage().is_exhaustive());
    let normal_returns = bindings
        .bindings()
        .iter()
        .filter_map(|binding| match binding {
            CallBinding::NormalReturn {
                relation,
                formal,
                result,
            } if formal.kind() == ProcedurePortKind::NormalReturn
                && relation.record().is_proven_complete() =>
            {
                Some(result)
            }
            _ => None,
        })
        .collect::<Vec<_>>();
    assert_eq!(normal_returns.len(), 1);
    assert!(
        normal_returns[0]
            .procedure()
            .semantics()
            .value(normal_returns[0].id())
            .is_some()
    );
    let return_diagnostics = rqg_graph::call_return_diagnostics(&workspace, &calls.sites);
    assert_eq!(return_diagnostics.len(), 1);
    assert_eq!(return_diagnostics[0].code, "return_source_witness");
    assert!(
        return_diagnostics[0]
            .context
            .contains("caller.py:5-5 -> caller.target; port=normal_return")
    );
    assert!(
        return_diagnostics[0]
            .context
            .contains("return_site=caller.py:2-2; source=caller.py:2-2")
    );
}
