use std::collections::{BTreeMap, BTreeSet};
use std::error::Error;
use std::fs;
use std::path::{Component, Path, PathBuf};
use std::sync::Arc;

use brokk_bifrost_analysis::analyzer::semantic::{
    ContentIdentity, ProcedureHandle, SemanticArtifact, SemanticBudget, SemanticOutcome,
    SemanticRequest, SemanticValueKind, StableDigest, ValueHandle,
};
use brokk_bifrost_analysis::analyzer::{CodeUnit, IAnalyzer, ProjectFile};
use brokk_bifrost_core::analyzer::project::Project;
use brokk_bifrost_core::cancellation::CancellationToken;
use rqg_graph::provenance::{ProviderRun, QueryBudget, QueryTermination};
use rqg_graph::{AnalyzerConfig, FactsAdapter, FilesystemProject, WorkspaceAnalyzer};
use serde::Deserialize;
use serde_json::{Value, json};

use crate::{open_workspace_with_progress, provider_panic_diagnostics, source_snapshot_for_query};

const REQUEST_SCHEMA: &str = "rqg.graph.contract_evidence.request.v1";
const CALLABLE_KINDS: &[&str] = &["function", "method"];

#[derive(Debug, Deserialize)]
struct ContractRequest {
    schema: String,
    source_snapshot_sha256: String,
    schema_fields: Vec<SchemaField>,
    producers: Vec<Producer>,
    consumer_bindings: Vec<ConsumerBinding>,
    consumers: Vec<Consumer>,
    domain_coverage: DomainCoverage,
}

#[derive(Debug, Deserialize)]
struct SchemaField {
    schema_symbol_id: String,
    path: String,
    source_sha256: String,
    line: usize,
    field: String,
    required: bool,
    type_binding: String,
}

#[derive(Debug, Deserialize)]
struct Producer {
    schema_symbol_id: String,
    producer_symbol_id: String,
    path: String,
    source_sha256: String,
    line: usize,
    declaration_kind: String,
}

#[derive(Debug, Deserialize)]
pub(crate) struct ConsumerBinding {
    pub(crate) schema_symbol_id: String,
    consumer_symbol_id: String,
    path: String,
    source_sha256: String,
    line: usize,
    column: usize,
    receiver: String,
    declared_type: String,
}

#[derive(Debug, Deserialize)]
struct Consumer {
    schema_symbol_id: String,
    consumer_symbol_id: String,
    path: String,
    source_sha256: String,
    line: usize,
    column: usize,
    receiver: String,
    field: String,
    observation: String,
}

#[derive(Debug, Deserialize)]
struct DomainCoverage {
    python_file_count: usize,
    python_parsed_file_count: usize,
    complete: bool,
    parse_failures: Vec<String>,
}

pub(crate) struct Arguments {
    pub repository: PathBuf,
    pub target_id: String,
    pub file: PathBuf,
    pub contracts_json: PathBuf,
}

fn validate_relative_path(path: &Path) -> Result<(), Box<dyn Error>> {
    if path.as_os_str().is_empty()
        || path.is_absolute()
        || path.components().any(|component| {
            matches!(
                component,
                Component::ParentDir | Component::RootDir | Component::Prefix(_)
            )
        })
    {
        return Err(format!(
            "contract path must be workspace-relative: {}",
            path.display()
        )
        .into());
    }
    Ok(())
}

fn source_line(source: &str, line: usize) -> Result<&str, Box<dyn Error>> {
    if line == 0 {
        return Err("contract source anchors are one-based".into());
    }
    source
        .lines()
        .nth(line - 1)
        .ok_or_else(|| format!("contract source line is outside the file: {line}").into())
}

fn validate_source_anchor<'a>(
    files: &'a BTreeMap<String, (String, String)>,
    path: &str,
    source_sha256: &str,
    line: usize,
) -> Result<&'a str, Box<dyn Error>> {
    let (actual_sha, source) = files
        .get(path)
        .ok_or_else(|| format!("contract path is absent from Bifrost source snapshot: {path}"))?;
    if actual_sha != source_sha256 {
        return Err(format!("source SHA256 mismatch for contract path: {path}").into());
    }
    let text = source_line(source, line)?;
    if text.trim().is_empty() {
        return Err(format!("contract source anchor points to a blank line: {path}:{line}").into());
    }
    Ok(text)
}

fn source_at_column(line: &str, column: usize) -> Result<&str, Box<dyn Error>> {
    // Python AST and Bifrost both locate source in UTF-8 bytes. The DTO uses
    // one-based lines and AST's zero-based byte columns.
    line.get(column..)
        .filter(|text| text.starts_with(|token: char| !token.is_whitespace()))
        .ok_or_else(|| "contract column is not the start of a source token".into())
}

fn validate_declaration<'a>(
    declarations: &'a BTreeMap<String, CodeUnit>,
    id: &str,
    expected: &[&str],
) -> Result<&'a CodeUnit, Box<dyn Error>> {
    let unit = declarations
        .get(id)
        .ok_or_else(|| format!("contract references unknown Bifrost declaration: {id}"))?;
    let kind = unit.kind().identity_label();
    if !expected.contains(&kind) {
        return Err(
            format!("contract declaration {id} has kind {kind}, expected {expected:?}").into(),
        );
    }
    Ok(unit)
}

fn validate_declaration_anchor(
    analyzer: &dyn IAnalyzer,
    unit: &CodeUnit,
    path: &str,
    line: usize,
) -> Result<(), Box<dyn Error>> {
    if unit.source().rel_path() != Path::new(path)
        || !analyzer
            .ranges(unit)
            .iter()
            .any(|range| (range.start_line..=range.end_line).contains(&line))
    {
        return Err(format!(
            "contract anchor {path}:{line} is outside its Bifrost declaration: {}",
            unit.declaration_id(),
        )
        .into());
    }
    Ok(())
}

pub(crate) fn find_native_parameter(
    procedure: &ProcedureHandle,
    binding: &ConsumerBinding,
) -> Option<ValueHandle> {
    let semantics = procedure.semantics();
    let mut matches = semantics.values().iter().filter(|value| {
        let SemanticValueKind::Parameter {
            name: Some(name), ..
        } = &value.kind
        else {
            return false;
        };
        name.as_ref() == binding.receiver
            && semantics
                .source_mapping(value.source)
                .is_some_and(|mapping| {
                    let start = mapping.locator.anchor().span().start();
                    start.line() as usize + 1 == binding.line
                        && start.byte_column() as usize == binding.column
                })
    });
    let (Some(value), None) = (matches.next(), matches.next()) else {
        return None;
    };
    procedure.value_handle(value.id)
}

fn materialize_target(
    workspace: &WorkspaceAnalyzer,
    file: &ProjectFile,
    source: &str,
    target: &CodeUnit,
) -> Result<
    (
        Option<ProcedureHandle>,
        SemanticOutcome<Arc<SemanticArtifact>>,
    ),
    Box<dyn Error>,
> {
    let cancellation = CancellationToken::default();
    let mut budget = SemanticBudget::default();
    let outcome = workspace.materialize_program_semantics(
        file,
        &mut SemanticRequest::new(&mut budget, &cancellation),
    )?;
    let Some(artifact) = outcome.available_value() else {
        return Ok((None, outcome));
    };
    let expected_content = ContentIdentity::from_digest(StableDigest::sha256(source));
    if artifact.key().revision().content() != expected_content {
        return Err("consumer parameter semantics came from a different source snapshot".into());
    }

    let procedure = procedure_for_declaration(workspace.analyzer(), artifact, target);
    Ok((procedure, outcome))
}

pub(crate) fn procedure_for_declaration(
    analyzer: &dyn IAnalyzer,
    artifact: &Arc<SemanticArtifact>,
    target: &CodeUnit,
) -> Option<ProcedureHandle> {
    if artifact.key().path().as_path() != target.source().rel_path() {
        return None;
    }
    let ranges = analyzer.ranges(target);
    let mut procedures = artifact.procedures().iter().filter(|procedure| {
        let span = procedure.locator().anchor().span();
        ranges.iter().any(|range| {
            let start = span.start_byte() as usize;
            let exported = matches!(target.source().declaration_language().config_label(), "typescript" | "javascript")
                && range.start_byte < start
                && procedure.locator().declaration().segments().iter()
                    .filter_map(|part| part.name()).next_back() == Some(target.terminal_name());
            (range.start_byte == start || exported) && range.end_byte == span.end_byte() as usize
        })
    });
    let (Some(procedure), None) = (procedures.next(), procedures.next()) else {
        return None;
    };

    artifact.procedure_handle(procedure.id())
}

fn parse_request(path: &Path) -> Result<ContractRequest, Box<dyn Error>> {
    let bytes = fs::read(path)?;
    let request: ContractRequest = serde_json::from_slice(&bytes)?;
    if request.schema != REQUEST_SCHEMA {
        return Err(format!("unsupported contract request schema: {}", request.schema).into());
    }
    if request.source_snapshot_sha256.len() != 64
        || !request
            .source_snapshot_sha256
            .bytes()
            .all(|byte| byte.is_ascii_hexdigit())
    {
        return Err("source_snapshot_sha256 must be a 64-character hexadecimal digest".into());
    }
    Ok(request)
}

#[cfg(feature = "flow")]
fn native_evidence(
    workspace: &WorkspaceAnalyzer,
    snapshot: &rqg_graph::SourceSnapshot,
    target: &CodeUnit,
    procedure: Option<&ProcedureHandle>,
    outcome: SemanticOutcome<Arc<SemanticArtifact>>,
    request: &ContractRequest,
    declarations: &BTreeMap<String, CodeUnit>,
) -> Result<Value, Box<dyn Error>> {
    use crate::contract_evidence_calls::collect_call_evidence;
    use crate::contract_evidence_flow::{ReturnProducer, semantic_query_termination, trace_producers};
    use brokk_bifrost_flow::dataflow::SemanticInputStatus;

    let mut returns = BTreeMap::<(&str, &str), (BTreeSet<usize>, bool)>::new();
    for row in &request.producers {
        match row.declaration_kind.as_str() {
            "DECLARED_RETURN" => {
                returns
                    .entry((&row.producer_symbol_id, &row.schema_symbol_id))
                    .or_default()
                    .1 = true;
            }
            "OBSERVED_RETURN_LITERAL" => {
                returns
                    .entry((&row.producer_symbol_id, &row.schema_symbol_id))
                    .or_default()
                    .0
                    .insert(row.line);
            }
            _ => {}
        }
    }
    let producers = returns
        .into_iter()
        .map(|((producer_id, schema_id), (literal_return_lines, declared_return))| {
            Ok(ReturnProducer {
                declaration: validate_declaration(declarations, producer_id, CALLABLE_KINDS)?,
                schema_id,
                literal_return_lines,
                declared_return,
            })
        })
        .collect::<Result<Vec<_>, Box<dyn Error>>>()?;
    let (mut violations, literal_contract_closed, module_literals) =
        check_module_literals(workspace, snapshot, request, declarations);
    let mut native = trace_producers(
        workspace,
        snapshot,
        target,
        &request.consumer_bindings,
        &producers,
        &module_literals,
    )?;
    if let Some(termination) = semantic_query_termination(SemanticInputStatus::from_outcome(&outcome)) {
        native.stop(termination);
    }
    let value_flow = native
        .paths
        .iter()
        .map(|path| {
            let binding = &request.consumer_bindings[path.binding];
            json!({
                "producer": path.producer,
                "consumer": target.fq_name_str(),
                "receiver": binding.receiver,
                "proof": "SOURCE_BOUND_MAY",
                "source": path.source,
                "steps": path.steps,
                "native_path_proven": path.native_path_proven,
            })
        })
        .collect::<Vec<_>>();
    // 调用前的原生值流与 exact actual/formal 绑定独立证明交付；
    // 被调函数内重绑定只影响后续字段身份，不抹掉已经发生的调用边界。
    let mut usage_witnesses = native
        .call_arguments
        .iter()
        .map(|usage| {
            let path = &usage.path;
            let binding = &request.consumer_bindings[path.binding];
            // A source-bound positive path proves MAY. The retained, deduplicated
            // path list is not a closure certificate for MUST/UNUSED.
            let proof = "SOURCE_BOUND_MAY";
            json!({
                "producer": path.producer,
                "consumer": target.fq_name_str(),
                "proof": proof,
                "boundary": {
                    "kind": "CALL_ARGUMENT_BINDING",
                    "parameter": {
                        "path": binding.path,
                        "source_sha256": binding.source_sha256,
                        "line": binding.line,
                        "column": binding.column,
                        "name": binding.receiver,
                    },
                    "call_sites": [usage.call_site],
                },
                "value_flow": {
                    "source": path.source,
                    "steps": path.steps,
                    "native_path_proven": path.native_path_proven,
                    "identity_path_closed": path.identity_path_closed,
                    "unique_native_return_path": path.unique_native_return_path,
                },
            })
        })
        .collect::<Vec<_>>();
    let mut diagnostics = native
        .open_reasons
        .iter()
        .map(|message| json!({"code": "VALUE_FLOW_COVERAGE_OPEN", "message": message}))
        .collect::<Vec<_>>();
    let mut composition = WitnessComposition::default();
    if native.query_termination.is_none() && let Some(procedure) = procedure {
        let cancellation = CancellationToken::default();
        let mut semantic_budget = SemanticBudget::default();
        let source_hashes = snapshot
            .files
            .iter()
            .map(|file| (file.path.as_str(), file.sha256.as_str()))
            .collect::<BTreeMap<_, _>>();
        let rows = collect_call_evidence(
            workspace,
            procedure,
            &mut semantic_budget,
            &cancellation,
            &source_hashes,
        );
        for row in rows {
            if let Some(termination) = row.query_termination.clone() { native.stop(termination); }
            diagnostics.extend(row.candidates.iter().map(|(candidate, proof)| {
                json!({
                    "code": "CALL_TARGET_CANDIDATE",
                    "message": "Bifrost identified a possible call dependency.",
                    "context": candidate,
                    "reason_kind": proof,
                    "source_range": {"start_byte": row.start_byte, "end_byte": row.end_byte},
                })
            }));
            if row.dispatch_open {
                diagnostics.push(json!({
                    "code": "CALL_TARGET_COVERAGE_OPEN",
                    "message": "Bifrost did not close the call target set.",
                    "source_range": {"start_byte": row.start_byte, "end_byte": row.end_byte},
                }));
            }
            if let Some(reason) = row.reason {
                diagnostics.push(json!({
                    "code": "CALL_DISPATCH_OPEN",
                    "source_range": {"start_byte": row.start_byte, "end_byte": row.end_byte},
                    "reason": reason,
                }));
            }
        }
        composition = compose_native_witnesses(
            workspace,
            target,
            procedure,
            outcome,
            request,
            declarations,
            &native.paths,
            &source_hashes,
        );
        if let Some(termination) = composition.query_termination.clone() { native.stop(termination); }
    }
    // 必须晚于调用诊断和 Guard/Flow 派生；后续失败不能留下较早的闭合范围。
    let selected_scopes = summarize_selected_return_scopes(&native.consumer_scopes, request.consumer_bindings.len());
    let written_scopes = summarize_written_return_scopes(
        &native, &target.declaration_id().to_string(), &request.consumer_bindings,
    );
    let written_invocations_complete = written_scopes["written_invocation_inventory_complete"] == true;
    for observation in &native.observations {
        let boundary = &observation["boundary"];
        // 一个 actual 既是递归调用的入参终点又是本 body 的观察时，公开 witness 只保留一次。
        // 原始 sink 台账与每个 formal 的证明仍各自保留，不能按源码行粗略合并。
        if boundary["kind"] == "CALL_ARGUMENT_OBSERVATION" && native.call_arguments.iter().any(|usage| {
            let identity = &boundary["observation"];
            observation["producer"].as_str() == Some(usage.path.producer.as_str())
                && usage.path.source == observation["value_flow"]["source"]
                && usage.call_site["caller_procedure_id"] == identity["caller_procedure_id"]
                && usage.call_site["call_site_id"] == identity["call_site_id"]
                && usage.call_site["actual_value_id"] == identity["actual_value_id"]
                && usage.call_site["call_site"]["source_sha256"] == identity["source_sha256"]
        }) { continue; }
        let contracted = composition.usage_witnesses.iter_mut().find(|witness| {
            boundary["kind"] == "FIELD_READ"
                && observation["producer"] == witness["producer"]
                && observation["consumer"] == witness["consumer"]
                && observation["value_flow"]["source"] == witness["value_flow"]["source"]
                && ["kind", "path", "source_sha256", "line", "column"]
                    .iter()
                    .all(|key| boundary[*key] == witness["boundary"][*key])
        });
        if let Some(witness) = contracted {
            // A schema projection enriches the same observation.
            witness["boundary"]["observation"] = boundary["observation"].clone();
        } else {
            usage_witnesses.push(observation.clone());
        }
    }
    usage_witnesses.extend(composition.usage_witnesses.iter().cloned());
    if !composition.reasons.is_empty()
        || (composition.witnesses.is_empty() && usage_witnesses.is_empty())
    {
        diagnostics.push(json!({"code": "CONTRACT_WITNESS_COVERAGE_OPEN", "message": "A producer-to-consumer flow alone does not certify a field usage boundary or a required dominating guard.", "reasons": composition.reasons}));
    }
    // Effect/lifecycle semantics are deliberately not inferred here. This
    // query reports source-bound usage and optional guard facts only.
    let effects: Vec<Value> = Vec::new();
    if native.query_termination.is_some() {
        usage_witnesses.clear();
        composition.witnesses.clear();
        composition.usage_witnesses.clear();
        composition.violations.clear();
        composition.cfg_closed = false;
    }
    let mut coverage = json!({
        "producer_value_flow": if selected_scopes["status"] == "CLOSED" {
            "complete_for_selected_consumer_invocations"
        } else { "partial" },
        "producer_value_flow_scope": "SELECTED_NATIVE_PLAN_RETURN_SOURCES",
        "written_producer_value_flow": if written_scopes["status"] == "CLOSED" {
            "complete_for_written_consumer_invocations"
        } else { "partial" },
        "guard_proof": "UNKNOWN",
        "usage_observation": if usage_witnesses.is_empty() {
            "UNKNOWN"
        } else {
            "SOURCE_BOUND_MAY"
        },
        // These are native, plan-scoped outcomes. Neither caller discovery
        // nor the selected formal/call sinks enumerate every possible usage.
        "usage_closure": {
            "scope": "EXPLICIT_VALUE_FLOW_ENDPOINTS",
            "source_snapshot_sha256": request.source_snapshot_sha256,
            "target_declaration_id": target.declaration_id().to_string(),
            "consumer_bindings": request.consumer_bindings.iter().enumerate().map(|(index, binding)| {
                json!({
                    "binding_index": index,
                    "schema_symbol_id": binding.schema_symbol_id,
                    "consumer_symbol_id": binding.consumer_symbol_id,
                    "path": binding.path,
                    "source_sha256": binding.source_sha256,
                    "line": binding.line,
                    "column": binding.column,
                    "receiver": binding.receiver,
                })
            }).collect::<Vec<_>>(),
            "caller_inventory": if native.caller_inventory_open { "OPEN" } else { "CLOSED" },
            "candidate_roots": native.candidate_roots,
            "entry_coverage": native.entry_coverage,
            "native_queries": native.native_queries,
            "observation_inventories": native.observation_inventories,
            "consumer_scopes": native.consumer_scopes,
            "producer_return_inventories": native.producer_return_inventories,
            "selected_consumer_invocations": selected_scopes,
            "written_consumer_invocations": written_scopes,
            "written_invocation_inventory": {
                "scope": "SELECTED_NATIVE_BINDING_REFERENCES",
                "status": if written_invocations_complete { "CLOSED" } else { "OPEN" },
                "invocation_count": native.entry_coverage.iter()
                    .filter(|entry| entry.target_declaration_id() == target.declaration_id().to_string())
                    .map(|entry| entry.written_invocation_count()).sum::<usize>(),
                "external_runtime_entries": "OPEN",
            },
            "observation_inventory": if selected_scopes["status"] == "CLOSED"
                && !native.observation_inventories.is_empty()
                && native.observation_inventories.iter().all(|inventory| inventory["complete"] == true) {
                "CLOSED_FOR_SELECTED_CONSUMER_INVOCATIONS"
            } else { "OPEN" },
            "all_path_must": "NOT_PROVEN",
            "whole_program_unused": "NOT_PROVEN",
            "open_reasons": native.open_reasons,
        },
        "sink_effects": "NOT_EVALUATED",
        "producer_literal": if literal_contract_closed { "CLOSED_FOR_FIXTURE" } else { "OPEN" },
        "schema_fields": if literal_contract_closed { "CLOSED_FOR_FIXTURE" } else { "OPEN" },
    });
    if composition.cfg_closed {
        coverage["cfg"] = json!("CLOSED_FOR_FIXTURE");
    }
    violations.extend(composition.violations);
    if native.caller_inventory_open {
        coverage["caller_inventory"] = json!("OPEN");
    }
    let open_binding = request
        .consumer_bindings
        .iter()
        .enumerate()
        .any(|(index, _)| {
            let mut paths = native
                .paths
                .iter()
                .filter(|path| path.binding == index)
                .peekable();
            paths.peek().is_none() || paths.any(|path| !path.identity_path_closed)
        });
    if request.consumer_bindings.is_empty() || open_binding || native.caller_inventory_open {
        coverage["container_semantics"] = json!("UNSUPPORTED_OR_OPEN");
    }
    if !request.consumer_bindings.is_empty() && (open_binding || native.caller_inventory_open) {
        coverage["identity_continuity"] = json!("BROKEN_OR_OPEN");
    }
    Ok(json!({
        "value_flow": if native.query_termination.is_none() { value_flow } else { Vec::new() },
        "usage_witnesses": usage_witnesses,
        "effects": effects,
        "violations": violations,
        "witnesses": composition.witnesses,
        "coverage": coverage,
        "diagnostics": diagnostics,
        "query_stopped": native.query_termination.is_some(),
        "query_termination": native.query_termination,
    }))
}

#[cfg(feature = "flow")]
fn summarize_selected_return_scopes(scopes: &[Value], binding_count: usize) -> Value {
    let all_bindings_present = binding_count > 0 && (0..binding_count).all(|index| {
        scopes.iter().any(|scope| scope["binding_index"].as_u64() == Some(index as u64))
    });
    let closed = all_bindings_present && !scopes.is_empty()
        && scopes.iter().all(|scope| scope["producer_return_coverage"]["status"] == "CLOSED");
    let every = |field: &str| closed && scopes.iter().all(|scope| {
        scope["producer_return_coverage"][field] == "PROVEN"
    });
    json!({
        "scope": "ALL_REPORTED_SELECTED_CONSUMER_INVOCATIONS_AFTER_NATIVE_DELIVERY",
        "status": if closed { "CLOSED" } else { "OPEN" },
        "invocation_scope_count": scopes.len(), "requested_binding_count": binding_count,
        "all_requested_bindings_represented": all_bindings_present,
        "normal_return_must": if every("normal_return_must") { "PROVEN" } else { "NOT_PROVEN" },
        "all_local_paths_must": if every("all_local_paths_must") { "PROVEN" } else { "OPEN" },
        "unused_in_selected_consumer_invocations": if every("unused_in_selected_consumer_invocations") {
            "PROVEN"
        } else { "NOT_PROVEN" },
        "whole_program_unused": "NOT_PROVEN", "unconditional_all_path_must": "NOT_PROVEN",
    })
}

#[cfg(feature = "flow")]
fn summarize_written_return_scopes(
    native: &crate::contract_evidence_flow::FlowEvidence,
    target_id: &str,
    bindings: &[ConsumerBinding],
) -> Value {
    let entries = native.entry_coverage.iter().filter(|entry| entry.target_declaration_id() == target_id)
        .collect::<Vec<_>>();
    let inventory_closed = entries.len() == 1 && entries[0].written_invocations_complete();
    let mut rows = Vec::new();
    for site in entries.iter().flat_map(|entry| entry.written_invocation_sites()) {
        for (binding_index, binding) in bindings.iter().enumerate() {
            let mut matching_scopes = Vec::new();
            let mut plans = BTreeSet::new();
            for query in &native.native_queries {
                let scope = native.consumer_scopes.iter().find(|scope| {
                    scope["plan_fingerprint"] == query["plan_fingerprint"]
                        && scope["consumer"] == site.target_procedure_id
                        && scope["binding_index"].as_u64() == Some(binding_index as u64)
                        && scope["producer_return_coverage"]["status"] == "CLOSED"
                });
                let Some(scope) = scope else { continue };
                let source_ids = query["sources"].as_array().into_iter().flatten()
                    .filter(|source| source["schema_symbol_id"] == binding.schema_symbol_id
                        && source["origin_kind"] == "NATIVE_RETURN_LITERAL")
                    .filter_map(|source| source["source_id"].as_u64()).collect::<BTreeSet<_>>();
                let accounted = query["sinks"].as_array().into_iter().flatten().any(|sink| {
                    let call = &sink["call_site"];
                    sink["binding_index"].as_u64() == Some(binding_index as u64)
                        && sink["kind"] == "CALL_ARGUMENT_BINDING"
                        && call["caller_procedure_id"] == site.caller_procedure_id
                        && call["target_procedure_id"] == site.target_procedure_id
                        && call["call_site_id"].as_u64() == Some(u64::from(site.call_site_id))
                        && call["call_site"]["path"] == site.source_path
                        && call["call_site"]["source_sha256"] == site.source_sha256
                        && call["call_site"]["range"]["start_byte"].as_u64() == Some(site.call_range.start_byte as u64)
                        && call["call_site"]["range"]["end_byte"].as_u64() == Some(site.call_range.end_byte as u64)
                        && call["native_argument_evaluation_complete"] == true
                        && sink["meetings"].as_array().into_iter().flatten().any(|meeting| {
                            meeting["proven_complete_path"] == true
                                && meeting["source_id"].as_u64().is_some_and(|id| source_ids.contains(&id))
                        })
                });
                if accounted {
                    matching_scopes.push(scope);
                    if let Some(fingerprint) = query["plan_fingerprint"].as_str() {
                        plans.insert(fingerprint.to_owned());
                    }
                }
            }
            let every = |field: &str| !matching_scopes.is_empty() && matching_scopes.iter()
                .all(|scope| scope["producer_return_coverage"][field] == "PROVEN");
            rows.push(json!({
                "binding_index": binding_index, "source_path": site.source_path,
                "source_sha256": site.source_sha256, "call_site_id": site.call_site_id,
                "caller_declaration_id": site.caller_declaration_id,
                "target_declaration_id": site.target_declaration_id,
                "caller_procedure_id": site.caller_procedure_id,
                "target_procedure_id": site.target_procedure_id,
                "source_range": {"start_byte": site.call_range.start_byte, "end_byte": site.call_range.end_byte},
                "status": if !matching_scopes.is_empty() { "COVERED" } else { "OPEN" },
                "native_plan_fingerprints": plans,
                "normal_return_must": if every("normal_return_must") { "PROVEN" } else { "NOT_PROVEN" },
                "all_local_paths_must": if every("all_local_paths_must") { "PROVEN" } else { "OPEN" },
                "unused_in_selected_consumer_invocations": if every("unused_in_selected_consumer_invocations") {
                    "PROVEN"
                } else { "NOT_PROVEN" },
            }));
        }
    }
    let closed = inventory_closed && !rows.is_empty() && rows.iter().all(|row| row["status"] == "COVERED");
    let every = |field: &str| closed && rows.iter().all(|row| row[field] == "PROVEN");
    json!({
        "scope": "SELECTED_NATIVE_BINDING_REFERENCES_AFTER_PROVEN_PRODUCER_DELIVERY",
        "status": if closed { "CLOSED" } else { "OPEN" },
        "written_invocation_inventory_complete": inventory_closed,
        "closed_empty_inventory": inventory_closed && entries[0].written_invocation_count() == 0,
        "normal_return_must": if every("normal_return_must") { "PROVEN" } else { "NOT_PROVEN" },
        "all_local_paths_must": if every("all_local_paths_must") { "PROVEN" } else { "OPEN" },
        "unused_in_selected_consumer_invocations": if every("unused_in_selected_consumer_invocations") {
            "PROVEN"
        } else { "NOT_PROVEN" },
        "invocations": rows, "external_runtime_entries": "OPEN",
        "whole_program_unused": "NOT_PROVEN", "unconditional_all_path_must": "NOT_PROVEN",
    })
}

#[cfg(feature = "flow")]
#[derive(Default)]
struct WitnessComposition {
    witnesses: Vec<Value>,
    usage_witnesses: Vec<Value>,
    violations: Vec<Value>,
    reasons: BTreeSet<&'static str>,
    cfg_closed: bool,
    query_termination: Option<QueryTermination>,
}

#[cfg(feature = "flow")]
fn compose_native_witnesses(
    workspace: &WorkspaceAnalyzer,
    target: &CodeUnit,
    procedure: &ProcedureHandle,
    outcome: SemanticOutcome<Arc<SemanticArtifact>>,
    request: &ContractRequest,
    declarations: &BTreeMap<String, CodeUnit>,
    paths: &[crate::contract_evidence_flow::ProducerPath],
    source_hashes: &BTreeMap<&str, &str>,
) -> WitnessComposition {
    use crate::contract_evidence_flow::{flow_query_termination, point_anchor};
    use crate::contract_evidence_guards::{
        GuardProjection, NativeGuardInput, project_native_guard,
    };
    use brokk_bifrost_analysis::analyzer::semantic::cfg_algorithms::{
        CfgAlgorithmBudget, CfgAlgorithmRequest, reverse_reachability,
    };
    use brokk_bifrost_analysis::analyzer::semantic::{
        EvidenceCompleteness, MemoryLocationKind, ProofStatus, SemanticCapability, SemanticEffect,
        SemanticGapDischarge, SemanticGapImpact, SemanticGapSubject, SourceMappingKind,
    };
    use brokk_bifrost_flow::flow_state::{FlowStateRequest, flow_state_for_materialized_procedure};

    let mut composition = WitnessComposition::default();
    if paths.is_empty() || request.consumers.is_empty() {
        return composition;
    }
    let semantics = procedure.semantics();
    // Do not reject a read because of a write/capture elsewhere in the procedure.
    // The path-sensitive predecessor and semantic-gap checks below decide whether
    // a mutation can affect this exact observation point.
    let cancellation = CancellationToken::default();
    let mut cfg_budget = CfgAlgorithmBudget::default();
    let state = flow_state_for_materialized_procedure(
        workspace,
        target.source(),
        outcome,
        procedure,
        &mut FlowStateRequest::new(&cancellation),
    );
    if let Some(termination) = flow_query_termination(&state, &cancellation) {
        composition.query_termination = Some(termination);
        composition.reasons.insert("native guard FlowState query did not finish");
        return composition;
    }
    let Some(derivation) = state
        .procedures
        .iter()
        .find(|row| row.procedure == procedure.id())
    else {
        composition.reasons.insert("Bifrost flow state unavailable");
        return composition;
    };
    for path in paths.iter().filter(|path| path.identity_path_closed) {
        let binding = &request.consumer_bindings[path.binding];
        let (Some(formal), Some(schema)) = (
            find_native_parameter(procedure, binding),
            declarations.get(&binding.schema_symbol_id),
        ) else {
            continue;
        };
        for consumer in &request.consumers {
            if consumer.receiver != binding.receiver
                || consumer.schema_symbol_id != binding.schema_symbol_id
            {
                continue;
            }
            let mut field_contracts = request.schema_fields.iter().filter(|field| {
                field.schema_symbol_id == consumer.schema_symbol_id && field.field == consumer.field
            });
            let (Some(field_contract), None) = (field_contracts.next(), field_contracts.next())
            else {
                composition
                    .reasons
                    .insert("consumer field has no unique schema contract");
                continue;
            };
            let guard_required = field_contract.required;
            let mut reads = semantics.points().iter().flat_map(|point| {
                point.events.iter().filter_map(move |event| {
                    let SemanticEffect::MemoryLoad {
                        location, result, ..
                    } = event.effect
                    else {
                        return None;
                    };
                    let MemoryLocationKind::Property { base, ref key } =
                        semantics.memory_location(location)?.kind
                    else {
                        return None;
                    };
                    let mapping = semantics.source_mapping(event.source)?;
                    let evidence = semantics.evidence_row(event.evidence)?;
                    let start = mapping.locator.anchor().span().start();
                    (key == &consumer.field
                        && mapping.kind == SourceMappingKind::Exact
                        && evidence.proof == ProofStatus::Proven
                        && evidence.completeness == EvidenceCompleteness::Complete
                        && start.line() as usize + 1 == consumer.line
                        && start.byte_column() as usize == consumer.column)
                        .then_some((base, result, location, point.id))
                })
            });
            let (Some((base, value, location, point)), None) = (reads.next(), reads.next()) else {
                composition
                    .reasons
                    .insert("exact keyed field read unavailable");
                continue;
            };
            let Ok(before_read) = reverse_reachability(
                semantics,
                point,
                &mut CfgAlgorithmRequest::new(&mut cfg_budget, &cancellation),
            ) else {
                composition
                    .reasons
                    .insert("field read predecessor coverage unavailable");
                continue;
            };
            // The field read itself is the usage observation boundary. No
            // downstream queue, container, or external API lifecycle is needed.
            let Some(guard) = project_native_guard(NativeGuardInput {
                workspace,
                file: target.source(),
                cancellation: &cancellation,
                max_source_bytes: 8 * 1024 * 1024,
                procedure,
                derivation,
                formal: formal.id(),
                read_base: base,
                read_point: point,
                sink_point: point,
                field: &consumer.field,
                guard_required,
            }, &mut cfg_budget) else {
                composition
                    .reasons
                    .insert("field operand identity or guard control remains open");
                continue;
            };
            // Bifrost may attach RuntimeReadBehavior to the keyed location
            // and to the exact load result at a separate predecessor point.
            // The producer and guard projections already identify the builtin
            // dictionary operand for this read. Other gaps remain open.
            let capture_before_read = semantics
                .captures()
                .iter()
                .any(|capture| before_read.contains(semantics, capture.point));
            // Heap writes can invalidate an earlier required-key guard.
            // An optional read observes the same object even if its contents
            // may have changed. The native operand/alias proof above still
            // has to identify its incoming value, and captures remain open.
            let heap_open = capture_before_read
                || guard_required
                    && semantics.gaps().iter().any(|gap| {
                        before_read.contains(semantics, gap.point)
                            && (gap.impacts.contains(SemanticGapImpact::HeapWrite)
                                || gap.impacts.contains(SemanticGapImpact::Aliasing))
                            && !(gap.discharge == SemanticGapDischarge::RuntimeReadBehavior
                                && ((gap.point == point
                                    && gap.subject
                                        == SemanticGapSubject::MemoryLocation(location))
                                    || (gap.capability == SemanticCapability::Calls
                                        && gap.subject == SemanticGapSubject::Value(value))))
                            && !(guard.membership_points.contains(&gap.point)
                                && gap.subject == SemanticGapSubject::Point
                                && gap.capability == SemanticCapability::Calls)
                    });
            if heap_open {
                composition
                    .reasons
                    .insert("unresolved mutation on the dictionary path");
                continue;
            }
            let (guard_status, guard_proof) = match guard.projection {
                GuardProjection::NotRequired => ("NOT_REQUIRED", json!({"required": false})),
                GuardProjection::Guarded(arm) => (
                    "GUARDED",
                    json!({"guard_id": arm.guard, "control_edge_id": arm.edge.get()}),
                ),
                GuardProjection::Bypass {
                    prior_guard,
                    has_guard,
                    path,
                } => {
                    let Some(anchors) = path
                        .nodes
                        .iter()
                        .map(|id| point_anchor(&procedure.point_handle(*id)?, source_hashes))
                        .collect::<Option<Vec<_>>>()
                    else {
                        continue;
                    };
                    let proof = json!({
                        "bypass_path": anchors,
                        "control_edge_ids": path.edges.iter().map(|edge| edge.get()).collect::<Vec<_>>(),
                    });
                    let violation_kind = match (prior_guard, has_guard) {
                        (true, _) => "GUARD_BYPASS_PATH",
                        (false, true) => "REQUIRED_FIELD_READ_WITHOUT_DOMINATING_GUARD",
                        (false, false) => "REQUIRED_FIELD_READ_WITHOUT_GUARD",
                    };
                    let mut violation = json!({
                        "kind": violation_kind,
                        "status": "VIOLATED",
                        "field": consumer.field,
                        "source_path": consumer.path,
                        "source_sha256": consumer.source_sha256,
                        "line": consumer.line,
                        "bypass_path": anchors,
                    });
                    if prior_guard {
                        violation["bypass_path_required"] = json!(true);
                    }
                    if !composition.violations.contains(&violation) {
                        composition.violations.push(violation);
                    }
                    composition.cfg_closed = true;
                    (if prior_guard { "PARTIAL" } else { "UNGUARDED" }, proof)
                }
            };
            // A positive field-read path establishes MAY. The current retained
            // path list is deduplicated and is not a global closure certificate;
            // MUST is deferred until C3 supplies an explicit coverage proof.
            let proof = "SOURCE_BOUND_MAY";
            composition.usage_witnesses.push(json!({
                "producer": path.producer,
                "schema": schema.fq_name_str(),
                "consumer": target.fq_name_str(),
                "field": consumer.field,
                "proof": proof,
                "boundary": {
                    "kind": "FIELD_READ",
                    "path": consumer.path,
                    "source_sha256": consumer.source_sha256,
                    "line": consumer.line,
                    "column": consumer.column,
                },
                "guard": guard_status,
                "guard_proof": guard_proof.clone(),
                "value_flow": {
                    "source": path.source.clone(),
                    "steps": path.steps.clone(),
                    "native_path_proven": path.native_path_proven,
                    "identity_path_closed": path.identity_path_closed,
                    "unique_native_return_path": path.unique_native_return_path,
                },
            }));
            composition.witnesses.push(json!({
                "producer": path.producer,
                "schema": schema.fq_name_str(),
                "consumer": target.fq_name_str(),
                "field": consumer.field,
                "guard": guard_status,
                "proof": proof,
                "usage_boundary": {
                    "kind": "FIELD_READ",
                    "source_path": consumer.path,
                    "source_sha256": consumer.source_sha256,
                    "line": consumer.line,
                    "column": consumer.column,
                },
                "value_flow": {"source": path.source, "steps": path.steps},
                "guard_proof": guard_proof,
                "consumer_read": {
                    "path": consumer.path,
                    "source_sha256": consumer.source_sha256,
                    "line": consumer.line,
                    "column": consumer.column,
                },
            }));
        }
    }
    if cancellation.is_cancelled() || cancellation.soft_deadline_passed() || cfg_budget.refusal_count() > 0 {
        composition.query_termination = Some(if cancellation.is_cancelled() { QueryTermination::Cancelled } else {
            QueryTermination::BudgetExhausted("native guard control query stopped".to_owned())
        });
        composition.witnesses.clear();
        composition.usage_witnesses.clear();
        composition.violations.clear();
        composition.cfg_closed = false;
    }
    composition
}

#[cfg(feature = "flow")]
pub(crate) fn prepared_python_source(
    workspace: &WorkspaceAnalyzer,
    file: &ProjectFile,
    source_sha256: &str,
) -> Option<Arc<brokk_bifrost_core::analyzer::prepared_syntax::PreparedSyntaxTree>> {
    use brokk_bifrost_analysis::analyzer::structural::provider::StructuralSyntaxLimitedOutcome;
    let cancellation = CancellationToken::default();
    workspace
        .analyzer()
        .structural_fact_providers()
        .iter()
        .find_map(|provider| {
            match provider.structural_syntax_limited(file, 8 * 1024 * 1024, Some(&cancellation)) {
                StructuralSyntaxLimitedOutcome::Available(tree)
                    if StableDigest::sha256(tree.prepared().source()).to_string()
                        == source_sha256 =>
                {
                    Some(tree.clone_prepared())
                }
                _ => None,
            }
        })
}

#[cfg(feature = "flow")]
/// Prove a plain, module-level TypedDict field inventory against the native
/// declaration and its checked syntax. More dynamic schemas remain open.
#[cfg(feature = "flow")]
fn has_closed_required_fields(
    workspace: &WorkspaceAnalyzer,
    snapshot: &rqg_graph::SourceSnapshot,
    schema: &CodeUnit,
    fields: &[&SchemaField],
    scope_step: &mut impl FnMut() -> bool,
) -> Option<()> {
    use brokk_bifrost_core::analyzer::tree_walk::named_children_iter;
    use brokk_bifrost_python::bindings::{
        PythonDirectScopeBindingKind, python_module_or_class_scope_binds_name_bounded,
        python_unambiguous_module_binding_node_bounded,
    };
    use brokk_bifrost_python::diagnostics::is_python_builtin_or_constant;
    use brokk_bifrost_python::imports::{
        PythonImportDetails, python_import_details, python_import_infos_from_node,
    };
    use brokk_bifrost_python::source_facts::PythonModuleMutationFacts;

    let first = fields.first()?;
    let file = schema.source();
    if fields.iter().any(|field| {
        file.rel_path() != Path::new(&field.path) || field.source_sha256 != first.source_sha256
    }) {
        return None;
    }
    // A source module that can shadow the standard-library typing import
    // keeps this proof open, including modules below an interpreter root.
    if snapshot.files.iter().any(|file| {
        Path::new(&file.path).components().any(|component| {
            matches!(
                component.as_os_str().to_str(),
                Some("typing" | "typing.py" | "typing.pyi")
            )
        })
    }) {
        return None;
    }
    let prepared = prepared_python_source(workspace, file, &first.source_sha256)?;
    let source = prepared.source();
    let root = prepared.tree().root_node();
    let mutations = PythonModuleMutationFacts::collect_bounded(root, source, &mut *scope_step)?;
    let name = schema.terminal_name();
    let binding =
        python_unambiguous_module_binding_node_bounded(root, source, name, &mut *scope_step)??;
    let class = binding.declaration.parent()?;
    if binding.kind != PythonDirectScopeBindingKind::ClassDeclaration
        || class.parent() != Some(root)
        || !workspace.analyzer().ranges(schema).iter().any(|range| {
            range.start_byte == class.start_byte() && range.end_byte == class.end_byte()
        })
        || !mutations.export_unmutated_bounded(name, &mut *scope_step)?
    {
        return None;
    }
    let mut bases = named_children_iter(class.child_by_field_name("superclasses")?);
    let base = bases.next()?;
    if base.kind() != "identifier" || bases.next().is_some() {
        return None;
    }
    let base_name = base.utf8_text(source.as_bytes()).ok()?;
    let binding =
        python_unambiguous_module_binding_node_bounded(root, source, base_name, &mut *scope_step)??;
    let mut import = binding.declaration;
    while import.kind() != "import_from_statement" && scope_step() {
        import = import.parent()?;
    }
    if binding.kind != PythonDirectScopeBindingKind::Import
        || import.parent() != Some(root)
        || import.end_byte() > class.start_byte()
        || !mutations.export_unmutated_bounded(base_name, &mut *scope_step)?
        || !python_import_infos_from_node(import, source)
            .iter()
            .any(|info| {
                info.identifier.as_deref() == Some(base_name)
                    && matches!(python_import_details(info), Some(PythonImportDetails::FromImport {
                    module, name, wildcard: false, ..
                }) if module == "typing" && name == "TypedDict")
            })
    {
        return None;
    }
    let mut required = BTreeSet::new();
    for statement in named_children_iter(class.child_by_field_name("body")?) {
        if !scope_step() {
            return None;
        }
        if statement.kind() == "comment" {
            continue;
        }
        let assignment = statement.named_child(0)?;
        let field = assignment.child_by_field_name("left")?;
        let annotation = assignment.child_by_field_name("type")?;
        let annotation = if annotation.kind() == "type" && annotation.named_child_count() == 1 {
            annotation.named_child(0)?
        } else {
            annotation
        };
        let annotation_name = annotation.utf8_text(source.as_bytes()).ok()?;
        if statement.kind() != "expression_statement"
            || statement.named_child_count() != 1
            || assignment.kind() != "assignment"
            || assignment.child_by_field_name("right").is_some()
            || field.kind() != "identifier"
            || annotation.kind() != "identifier"
            || !is_python_builtin_or_constant(annotation_name)
            || python_module_or_class_scope_binds_name_bounded(
                root,
                annotation_name,
                source,
                &mut *scope_step,
            )?
            || python_module_or_class_scope_binds_name_bounded(
                class,
                annotation_name,
                source,
                &mut *scope_step,
            )?
            || !mutations.export_unmutated_bounded(annotation_name, &mut *scope_step)?
            || !required.insert((
                field.utf8_text(source.as_bytes()).ok()?,
                field.start_position().row + 1,
            ))
        {
            return None;
        }
    }
    let supplied: BTreeSet<_> = fields
        .iter()
        .filter(|field| field.required)
        .map(|field| (field.field.as_str(), field.line))
        .collect();
    (fields.len() == supplied.len() && required == supplied).then_some(())
}

#[cfg(feature = "flow")]
fn check_module_literals(
    workspace: &WorkspaceAnalyzer,
    snapshot: &rqg_graph::SourceSnapshot,
    request: &ContractRequest,
    declarations: &BTreeMap<String, CodeUnit>,
) -> (
    Vec<Value>,
    bool,
    Vec<crate::contract_evidence_flow::ModuleProducer>,
) {
    use crate::contract_evidence_flow::ModuleProducer;
    use brokk_bifrost_core::analyzer::tree_walk::node_range;
    use brokk_bifrost_python::bindings::python_unambiguous_module_binding_node_bounded;
    use brokk_bifrost_python::source_facts::python_module_export_unmutated_bounded;
    use brokk_bifrost_python::syntax::python_plain_string_literal;

    if !request.domain_coverage.complete || !snapshot.coverage.listing_complete {
        return (Vec::new(), false, Vec::new());
    }
    let analyzer = workspace.analyzer();
    let cancellation = CancellationToken::default();
    let mut violations = Vec::new();
    let mut closed_producers = 0;
    let mut module_literals = Vec::new();
    for producer in &request.producers {
        if producer.declaration_kind != "ANNOTATED_ASSIGNMENT" {
            continue;
        }
        let prefix = format!("{}:{}:", producer.path, producer.line);
        let Some(name) = producer.producer_symbol_id.strip_prefix(&prefix) else {
            continue;
        };
        let file = ProjectFile::new(
            analyzer.project().root().to_path_buf(),
            Path::new(&producer.path),
        );
        let Some(prepared) = prepared_python_source(workspace, &file, &producer.source_sha256)
        else {
            continue;
        };
        let root = prepared.tree().root_node();
        let mut remaining = 250_000usize;
        let mut scope_step = || {
            let Some(next) = remaining.checked_sub(1) else {
                return false;
            };
            remaining = next;
            !cancellation.is_cancelled()
        };
        let Some(Some(binding)) = python_unambiguous_module_binding_node_bounded(
            root,
            prepared.source(),
            name,
            &mut scope_step,
        ) else {
            continue;
        };
        if python_module_export_unmutated_bounded(root, prepared.source(), name, &mut scope_step)
            != Some(true)
        {
            continue;
        }
        let Some(assignment) = binding.declaration.parent() else {
            continue;
        };
        let declaration_range = node_range(binding.declaration);
        let Some(statement) = assignment.parent() else {
            continue;
        };
        if assignment.kind() != "assignment"
            || statement.kind() != "expression_statement"
            || statement.parent() != Some(root)
            || assignment.child_by_field_name("left") != Some(binding.declaration)
            || assignment.start_position().row + 1 != producer.line
        {
            continue;
        }
        let Some(annotation) = assignment.child_by_field_name("type") else {
            continue;
        };
        let annotation = if annotation.kind() == "type" && annotation.named_child_count() == 1 {
            let Some(name) = annotation.named_child(0) else {
                continue;
            };
            name
        } else {
            annotation
        };
        if annotation.kind() != "identifier" {
            continue;
        }
        let Some(literal) = assignment.child_by_field_name("right") else {
            continue;
        };
        if literal.kind() != "dictionary" || literal.has_error() {
            continue;
        }
        let mut cursor = literal.walk();
        let keys = literal
            .named_children(&mut cursor)
            .map(|pair| {
                if pair.kind() != "pair" {
                    return None;
                }
                python_plain_string_literal(pair.child_by_field_name("key")?, prepared.source())
            })
            .collect::<Option<BTreeSet<_>>>();
        let (Some(keys), Some(schema)) = (keys, declarations.get(&producer.schema_symbol_id))
        else {
            continue;
        };
        let fields: Vec<_> = request
            .schema_fields
            .iter()
            .filter(|field| field.schema_symbol_id == producer.schema_symbol_id)
            .collect();
        use brokk_bifrost_analysis::analyzer::usages::get_definition::{
            DefinitionLookupRequest, DefinitionLookupStatus,
            resolve_definition_batch_with_source_tree,
        };
        let binding = resolve_definition_batch_with_source_tree(
            analyzer,
            vec![DefinitionLookupRequest {
                file: file.clone(),
                line: None,
                column: None,
                start_byte: Some(annotation.start_byte()),
                end_byte: Some(annotation.end_byte()),
            }],
            file.clone(),
            Arc::from(prepared.source()),
            Some(prepared.tree().clone()),
        );
        let schema_closed = matches!(binding.as_slice(), [answer]
            if answer.status == DefinitionLookupStatus::Resolved && answer.definitions.as_slice() == [schema.clone()])
            && has_closed_required_fields(workspace, snapshot, schema, &fields, &mut scope_step)
                .is_some();
        closed_producers += usize::from(schema_closed);
        if schema_closed
            && fields
                .iter()
                .all(|field| keys.contains(field.field.as_str()))
        {
            let module =
                brokk_bifrost_python::declarations::python_module_name(analyzer.project(), &file);
            let qualified_name = format!("{module}.{name}");
            let mut candidates = FactsAdapter::new(analyzer)
                .declarations(&file)
                .into_iter()
                .filter(|unit| {
                    unit.fq_name_str() == qualified_name
                        && analyzer.ranges(unit).iter().any(|range| {
                            range.start_byte <= declaration_range.start_byte
                                && range.end_byte >= declaration_range.end_byte
                        })
                });
            if let (Some(declaration), None) = (candidates.next(), candidates.next()) {
                module_literals.push(ModuleProducer {
                    declaration,
                    schema_id: producer.schema_symbol_id.clone(),
                    source: json!({
                        "path": producer.path,
                        "source_sha256": producer.source_sha256,
                        "range": {"start_byte": literal.start_byte(), "end_byte": literal.end_byte()},
                    }),
                });
            }
        }
        for field in fields
            .into_iter()
            .filter(|field| field.required && !keys.contains(field.field.as_str()))
        {
            violations.push(json!({
                "kind": "REQUIRED_FIELD_MISSING",
                "schema": schema.fq_name_str(), "field": field.field,
                "status": if schema_closed { "VIOLATED" } else { "UNKNOWN" },
                "source_path": producer.path, "source_sha256": producer.source_sha256,
                "source_range": {"start_byte": literal.start_byte(), "end_byte": literal.end_byte()},
                "coverage": {"producer_literal": "closed", "schema_fields": if schema_closed { "closed" } else { "open" }},
            }));
        }
    }
    (
        violations,
        closed_producers > 0 && closed_producers == request.producers.len(),
        module_literals,
    )
}

/// 最后观察到的 panic 同样撤回已序列化证书；原生消费者不必依赖 Python 拒收。
fn withdraw_contract_proofs(evidence: &mut Value) {
    for field in ["value_flow", "usage_witnesses", "witnesses", "effects", "violations"] {
        evidence[field] = json!([]);
    }
    let coverage = &mut evidence["coverage"];
    for field in ["producer_value_flow", "written_producer_value_flow"] { coverage[field] = json!("partial"); }
    for field in ["guard_proof", "usage_observation"] { coverage[field] = json!("UNKNOWN"); }
    for field in ["cfg", "producer_literal", "schema_fields", "caller_inventory"] { coverage[field] = json!("OPEN"); }
    if let Some(closure) = coverage.get_mut("usage_closure") {
        closure["caller_inventory"] = json!("OPEN");
        closure["observation_inventory"] = json!("OPEN");
        closure["all_path_must"] = json!("NOT_PROVEN");
        closure["whole_program_unused"] = json!("NOT_PROVEN");
        for field in ["consumer_scopes", "producer_return_inventories", "native_queries",
            "observation_inventories", "entry_coverage"]
        { closure[field] = json!([]); }
        for field in ["selected_consumer_invocations", "written_consumer_invocations"] {
            let aggregate = &mut closure[field];
            aggregate["status"] = json!("OPEN");
            aggregate["normal_return_must"] = json!("NOT_PROVEN");
            aggregate["all_local_paths_must"] = json!("OPEN");
            aggregate["unused_in_selected_consumer_invocations"] = json!("NOT_PROVEN");
        }
        closure["selected_consumer_invocations"]["all_requested_bindings_represented"] = json!(false);
        closure["selected_consumer_invocations"]["invocation_scope_count"] = json!(0);
        closure["written_consumer_invocations"]["written_invocation_inventory_complete"] = json!(false);
        closure["written_consumer_invocations"]["closed_empty_inventory"] = json!(false);
        closure["written_consumer_invocations"]["invocations"] = json!([]);
        closure["written_invocation_inventory"]["status"] = json!("OPEN");
        closure["written_invocation_inventory"]["invocation_count"] = json!(0);
        if let Some(reasons) = closure["open_reasons"].as_array_mut() {
            reasons.push(json!("native contract query stopped; serialized certificates withdrawn"));
        }
    }
}

pub(crate) fn document(arguments: Arguments) -> Result<Value, Box<dyn Error>> {
    validate_relative_path(&arguments.file)?;
    let request = parse_request(&arguments.contracts_json)?;
    let project = FilesystemProject::new(arguments.repository.clone())?;
    let source_snapshot = source_snapshot_for_query(&project)?;
    if source_snapshot.sha256 != request.source_snapshot_sha256 {
        return Err("contract request belongs to a different SourceSnapshot".into());
    }

    let source_hashes = source_snapshot
        .files
        .iter()
        .map(|file| (file.path.as_str(), file.sha256.as_str()))
        .collect::<BTreeMap<_, _>>();
    let target_path = arguments.file.to_string_lossy().replace('\\', "/");
    let referenced_paths = request
        .schema_fields
        .iter()
        .map(|row| row.path.as_str())
        .chain(request.producers.iter().map(|row| row.path.as_str()))
        .chain(
            request
                .consumer_bindings
                .iter()
                .map(|row| row.path.as_str()),
        )
        .chain(request.consumers.iter().map(|row| row.path.as_str()))
        .chain(std::iter::once(target_path.as_str()))
        .collect::<BTreeSet<_>>();
    for path in &referenced_paths {
        validate_relative_path(Path::new(path))?;
    }
    let (project_files, _) = project.all_files_with_omissions()?;
    let mut source_text = BTreeMap::<String, (String, String)>::new();
    for file in project_files.iter() {
        let path = file.rel_path().to_string_lossy().replace('\\', "/");
        if !referenced_paths.contains(path.as_str()) || (path != target_path && file.language().config_label() != "python") {
            continue;
        }
        let bytes = project.read_file_snapshot(file)?;
        let digest = StableDigest::sha256(bytes.bytes()).to_string();
        if source_hashes.get(path.as_str()).copied() != Some(digest.as_str()) {
            return Err(format!("source changed since the Bifrost snapshot: {path}").into());
        }
        let text = std::str::from_utf8(bytes.bytes())?.to_owned();
        source_text.insert(path, (digest, text));
    }

    let mut referenced_schemas = BTreeSet::new();
    let mut referenced_callables = BTreeSet::new();
    for field in &request.schema_fields {
        referenced_schemas.insert(field.schema_symbol_id.as_str());
        validate_source_anchor(&source_text, &field.path, &field.source_sha256, field.line)?;
        if field.field.trim().is_empty() || field.type_binding.trim().is_empty() {
            return Err("schema field contract has an empty field or type binding".into());
        }
    }
    for producer in &request.producers {
        referenced_schemas.insert(producer.schema_symbol_id.as_str());
        if producer.declaration_kind != "ANNOTATED_ASSIGNMENT" {
            referenced_callables.insert(producer.producer_symbol_id.as_str());
        }
        validate_source_anchor(
            &source_text,
            &producer.path,
            &producer.source_sha256,
            producer.line,
        )?;
        if producer.producer_symbol_id.trim().is_empty()
            || producer.declaration_kind.trim().is_empty()
        {
            return Err("producer contract has an empty identity or declaration kind".into());
        }
    }
    for binding in &request.consumer_bindings {
        referenced_schemas.insert(binding.schema_symbol_id.as_str());
        referenced_callables.insert(binding.consumer_symbol_id.as_str());
        let line = validate_source_anchor(
            &source_text,
            &binding.path,
            &binding.source_sha256,
            binding.line,
        )?;
        if binding.receiver.trim().is_empty()
            || !source_at_column(line, binding.column)?.starts_with(&binding.receiver)
            || binding.declared_type.trim().is_empty()
        {
            return Err("consumer binding has an invalid receiver anchor or declared type".into());
        }
    }
    for consumer in &request.consumers {
        referenced_schemas.insert(consumer.schema_symbol_id.as_str());
        referenced_callables.insert(consumer.consumer_symbol_id.as_str());
        let line = validate_source_anchor(
            &source_text,
            &consumer.path,
            &consumer.source_sha256,
            consumer.line,
        )?;
        source_at_column(line, consumer.column)?;
        if consumer.receiver.trim().is_empty()
            || consumer.field.trim().is_empty()
            || consumer.observation.trim().is_empty()
        {
            return Err(
                "consumer read contract has an invalid source anchor or field identity".into(),
            );
        }
    }
    if request.domain_coverage.python_parsed_file_count > request.domain_coverage.python_file_count
    {
        return Err("domain coverage parsed file count exceeds total Python files".into());
    }
    if request.domain_coverage.complete != request.domain_coverage.parse_failures.is_empty() {
        return Err("domain coverage completeness disagrees with parse_failures".into());
    }

    let store = crate::query_store(project.root());
    let mut config = AnalyzerConfig::default();
    config.dispatch_hierarchy_expansion.concrete_overrides = true;
    let project_arc: Arc<dyn Project> = Arc::new(project);
    let workspace = open_workspace_with_progress(Arc::clone(&project_arc), config.clone())?;
    let analyzer = workspace.analyzer();
    let adapter = FactsAdapter::new(analyzer);
    let mut declaration_index = BTreeMap::<String, CodeUnit>::new();
    referenced_callables.insert(arguments.target_id.as_str());
    let mut analyzed_python_files = 0usize;
    for file in project_files.iter() {
        let python = file.language().config_label() == "python";
        if (!python && file.rel_path() != arguments.file) || !analyzer.is_analyzed(file) {
            continue;
        }
        analyzed_python_files += usize::from(python);
        for unit in adapter.declarations(file) {
            let id = unit.declaration_id().to_string();
            if referenced_schemas.contains(id.as_str())
                || referenced_callables.contains(id.as_str())
            {
                declaration_index.insert(id, unit);
            }
        }
    }
    let target = validate_declaration(&declaration_index, &arguments.target_id, CALLABLE_KINDS)?;
    if target.source().rel_path() != arguments.file {
        return Err("target declaration source path does not match --file".into());
    }
    for id in referenced_schemas {
        validate_declaration(&declaration_index, id, &["class"])?;
    }
    for field in &request.schema_fields {
        let schema = validate_declaration(&declaration_index, &field.schema_symbol_id, &["class"])?;
        validate_declaration_anchor(analyzer, schema, &field.path, field.line)?;
    }
    for producer in &request.producers {
        if producer.declaration_kind != "ANNOTATED_ASSIGNMENT" {
            let unit = validate_declaration(
                &declaration_index,
                &producer.producer_symbol_id,
                CALLABLE_KINDS,
            )?;
            validate_declaration_anchor(analyzer, unit, &producer.path, producer.line)?;
        }
    }
    for (id, path, line) in request
        .consumer_bindings
        .iter()
        .map(|row| (&row.consumer_symbol_id, &row.path, row.line))
        .chain(
            request
                .consumers
                .iter()
                .map(|row| (&row.consumer_symbol_id, &row.path, row.line)),
        )
    {
        if id != &arguments.target_id {
            return Err("consumer declaration must match the contract query target".into());
        }
        validate_declaration_anchor(analyzer, target, path, line)?;
    }
    let target_file = project_files
        .iter()
        .find(|file| file.rel_path() == arguments.file)
        .ok_or("contract target is absent from the Bifrost source snapshot")?;
    let (_, target_source) = source_text
        .get(&target_path)
        .ok_or("contract target source was not verified")?;
    let (procedure, _outcome) = materialize_target(&workspace, target_file, target_source, target)?;
    let validated_bindings = procedure.as_ref().map_or(0, |procedure| {
        request
            .consumer_bindings
            .iter()
            .filter(|binding| find_native_parameter(procedure, binding).is_some())
            .count()
    });

    #[cfg(feature = "flow")]
    let mut evidence = native_evidence(
        &workspace,
        &source_snapshot,
        target,
        procedure.as_ref(),
        _outcome,
        &request,
        &declaration_index,
    )?;
    #[cfg(feature = "flow")]
    if let Some(snapshot) = analyzer.active_semantic_model_snapshot()
        && snapshot.semantic_model_overlay().is_some()
        && let Some(diagnostics) = evidence["diagnostics"].as_array_mut()
    {
        diagnostics.push(json!({
            "code": "SEMANTIC_MODEL_SET_ACTIVE",
            "message": "Bifrost resolved external declarations against this installed model set.",
            "context": snapshot.active_models().active_model_set_hash,
        }));
    }
    #[cfg(not(feature = "flow"))]
    let mut evidence = json!({
        "value_flow": [], "usage_witnesses": [], "effects": [], "violations": [], "witnesses": [],
        "coverage": {"producer_value_flow": "unsupported", "guard_proof": "unsupported", "sink_effects": "unsupported"},
        "diagnostics": [{"code": "FLOW_FEATURE_DISABLED", "message": "The Graph runtime was built without the flow feature."}],
    });

    // 所有原生派生结束后再取 panic 和终态，不能由固定 partial 掩盖执行失败。
    let provider_panics = provider_panic_diagnostics();
    let termination = if !provider_panics.is_empty() {
        QueryTermination::Failed("native contract provider panicked".to_owned())
    } else if !evidence["query_termination"].is_null() {
        serde_json::from_value::<QueryTermination>(evidence["query_termination"].clone())?
    } else {
        QueryTermination::Partial("contract coverage remains open".to_owned())
    };
    let query_stopped = evidence["query_stopped"] == true || !provider_panics.is_empty();
    if query_stopped { withdraw_contract_proofs(&mut evidence); }
    let status = match &termination {
        QueryTermination::Complete => "complete",
        QueryTermination::Partial(_) => "partial",
        QueryTermination::BudgetExhausted(_) => "budget_exhausted",
        QueryTermination::Cancelled => "cancelled",
        QueryTermination::Failed(_) => "failed",
    };
    let mut diagnostics = evidence["diagnostics"].clone();
    if query_stopped && let Some(rows) = diagnostics.as_array_mut() {
        rows.push(json!({"code":"CONTRACT_QUERY_STOPPED", "termination":termination,
            "provider_panics":provider_panics}));
    }
    let provider_run = ProviderRun::capture(
        project_arc.as_ref(),
        &config,
        store,
        "contract-evidence",
        QueryBudget::default(),
        termination.clone(),
        None,
        None,
    ).with_semantic_models(&workspace);
    let validated_fields = request.schema_fields.len();
    let validated_producers = request.producers.len();
    let validated_consumers = request.consumers.len();
    let mut coverage = evidence["coverage"].clone();
    coverage["source_contracts"] = json!("partial");
    #[cfg(feature = "flow")]
    if target_file.language().config_label() != "python" && !query_stopped {
        let parameters = procedure.as_ref().map(|proc| {
            proc.semantics().values().iter().filter_map(|value| match &value.kind {
                SemanticValueKind::Parameter { name: Some(name), .. } => Some(name.to_string()),
                _ => None,
            }).collect::<Vec<_>>()
        });
        coverage["native_parameters"] = json!(parameters);
        coverage["domain_contracts"] = json!("unsupported");
        diagnostics.as_array_mut().unwrap().push(json!({
            "code": "PYTHON_DOMAIN_CONTRACTS_NOT_APPLICABLE",
            "language": target_file.language().config_label(),
            "message": "Native target evidence only. Python schema contracts do not cover this language."
        }));
    }
    coverage["python_domain_contracts"] = json!({
        "files": request.domain_coverage.python_file_count,
        "parsed_files": request.domain_coverage.python_parsed_file_count,
        "complete": request.domain_coverage.complete,
        "parse_failures": request.domain_coverage.parse_failures,
    });
    Ok(json!({
        "schema": "rqg.graph.contract_evidence.v1",
        "provider": "bifrost-native",
        "status": status,
        "query_stopped": query_stopped,
        "query_termination": termination,
        "source_snapshot": source_snapshot,
        "provider_run": provider_run,
        "target": {
            "declaration_id": arguments.target_id,
            "source_path": target_path,
            "kind": target.kind().identity_label(),
        },
        "validated_contracts": {
            "schema_fields": validated_fields,
            "producers": validated_producers,
            "consumer_bindings": validated_bindings,
            "consumers": validated_consumers,
            "python_files_analyzed": analyzed_python_files,
        },
        "witnesses": evidence["witnesses"],
        "value_flow": evidence["value_flow"],
        "usage_witnesses": evidence["usage_witnesses"],
        "effects": evidence["effects"],
        "violations": evidence["violations"],
        "coverage": coverage,
        "diagnostics": diagnostics,
        "provider_panics": provider_panics,
    }))
}
