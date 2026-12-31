#[cfg(feature = "flow")]
mod async_usage_cli;
mod calls_cli;
#[cfg(feature = "flow")]
mod contract_evidence_calls;
mod contract_evidence_cli;
#[cfg(feature = "flow")]
mod contract_evidence_closure;
#[cfg(feature = "flow")]
mod contract_evidence_flow;
#[cfg(feature = "flow")]
mod contract_evidence_guards;
#[cfg(feature = "flow")]
mod contract_evidence_observations;
mod declaration_projection;
mod interactive_reads;
#[cfg(feature = "flow")]
mod dependency_frontier;
mod catalog_syntax;
mod entry_coverage;
mod exports_cli;
#[cfg(feature = "flow")]
mod flow_state_cli;
mod imports_cli;
mod inheritance_cli;
#[cfg(feature = "flow")]
mod native_semantics_cli;
mod references_cli;
mod session_image;

use session_image::SessionImage;
use brokk_bifrost_analysis::analyzer::workspace::WorkspaceProjectionLease;

use std::cell::{Cell, RefCell};
use std::collections::BTreeMap;
use std::env;
use std::error::Error;
use std::ffi::OsString;
use std::io::{self, BufRead, Write};
use std::path::PathBuf;
use std::sync::{Arc, Mutex, OnceLock};

use brokk_bifrost_analysis::analyzer::usages::{DEFAULT_MAX_FILES, DEFAULT_MAX_USAGES};
use brokk_bifrost_analysis::analyzer::packs_document::{WorkspacePacksConfig, load_workspace_packs_config_at};
use brokk_bifrost_core::analyzer::code_unit_index::CodeUnitIndex;
use brokk_bifrost_core::analyzer::model::{CodeUnit, Range};
use brokk_bifrost_core::analyzer::project::Project;
use brokk_bifrost_core::gitblob::has_object_database;
use brokk_bifrost_core::retention_budget::RetentionBudget;
use rqg_graph::provenance::{
    BIFROST_COMMIT, BIFROST_VERSION, ProviderRun, QueryBudget, QueryTermination, SourceSnapshot,
    SessionSourceSnapshot, StoreIdentity,
};
use rqg_graph::{AnalyzerConfig, FactsAdapter, FilesystemProject, WorkspaceAnalyzer};
use serde_json::{Value, json};

const DECLARATIONS_SCHEMA: &str = "rqg.graph.declarations.v1";

thread_local! {
    static SESSION_IMAGE: RefCell<Option<SessionImage>> = const { RefCell::new(None) };
    static SESSION_ACTIVE: Cell<bool> = const { Cell::new(false) };
    static SESSION_WORKSPACE: RefCell<Option<(PathBuf, bool, AnalyzerConfig, Option<WorkspacePacksConfig>, Arc<WorkspaceAnalyzer>, Option<WorkspaceProjectionLease>)>> = const { RefCell::new(None) };
    static SESSION_VERIFIED_SNAPSHOT: RefCell<Option<Arc<SourceSnapshot>>> = const { RefCell::new(None) };
    static SESSION_MODEL_CONTEXT: RefCell<Option<Option<String>>> = const { RefCell::new(None) };
}

static PROVIDER_PANICS: OnceLock<Mutex<Vec<String>>> = OnceLock::new();

fn install_provider_panic_observer() {
    let previous_hook = std::panic::take_hook();
    let print_backtrace = env::var_os("RQG_GRAPH_BACKTRACE").is_some();
    std::panic::set_hook(Box::new(move |info| {
        let diagnostic = info.to_string();
        PROVIDER_PANICS
            .get_or_init(|| Mutex::new(Vec::new()))
            .lock()
            .expect("provider panic diagnostics mutex")
            .push(diagnostic.clone());
        eprintln!(
            "[Bifrost panic] {}",
            diagnostic.lines().next().unwrap_or("provider panic")
        );
        if print_backtrace {
            previous_hook(info);
        }
    }));
}

pub(crate) fn provider_panic_diagnostics() -> Vec<String> {
    PROVIDER_PANICS
        .get_or_init(|| Mutex::new(Vec::new()))
        .lock()
        .expect("provider panic diagnostics mutex")
        .clone()
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Command {
    ModelInputs,
    Declarations,
    References,
    Imports,
    Exports,
    Calls,
    Inheritance,
    FlowState,
    AsyncUsage,
    ContractEvidence,
}

struct Arguments {
    command: Command,
    repository: PathBuf,
    pretty: bool,
    target_fqn: Option<String>,
    target_id: Option<String>,
    file: Option<PathBuf>,
    max_files: usize,
    max_usages: usize,
    direction: Option<String>,
    max_sites: usize,
    contracts_json: Option<PathBuf>,
    local_origins: bool,
    parameter_ports: bool,
    parameter_read_at: Option<(usize, usize)>,
    python_only: bool,
}

fn usage() -> &'static str {
    "Usage:\n  rqg-graph session --repo PATH (JSONL argv: calls-batch incoming|outgoing JSON-array-of-{target_id,file} or snapshot-key)\n  rqg-graph declarations --repo PATH [--file REL_PATH] [--language python] [--format json] [--pretty]\n  rqg-graph references --repo PATH (--target-id ID --file REL_PATH | --target-fqn FQ_NAME [--file REL_PATH]) [--max-files N] [--max-usages N] [--language python] [--format json] [--pretty]\n  rqg-graph imports --repo PATH [--file REL_PATH] [--language python] [--format json] [--pretty]\n  rqg-graph exports --repo PATH [--file REL_PATH] [--format json] [--pretty]\n  rqg-graph calls --repo PATH --direction incoming|outgoing (--target-id ID --file REL_PATH | --target-fqn FQ_NAME [--file REL_PATH]) [--max-files N] [--max-sites N] [--format json] [--pretty]\n  rqg-graph inheritance --repo PATH --direction ancestors|descendants|member-family (--target-id ID --file REL_PATH | --target-fqn FQ_NAME [--file REL_PATH]) [--format json] [--pretty]\n  rqg-graph flow-state --repo PATH --file REL_PATH [--language python [--local-origins] | [--target-id ID] [--parameter-ports]] [--format json] [--pretty]\n  rqg-graph async-usage --repo PATH --file REL_PATH [--language python] [--format json] [--pretty]\n  rqg-graph contract-evidence --repo PATH --target-id ID --file REL_PATH --contracts-json PATH [--format json] [--pretty]\n  rqg-graph --help\n\nExport native Bifrost facts with semantic evidence for the selected operation and source scope."
}

fn next_value(
    arguments: &mut impl Iterator<Item = OsString>,
    option: &str,
) -> Result<OsString, String> {
    arguments
        .next()
        .ok_or_else(|| format!("{option} requires a value"))
}

fn parse_positive_usize(value: OsString, option: &str) -> Result<usize, String> {
    let text = value
        .into_string()
        .map_err(|_| format!("{option} value must be UTF-8"))?;
    let parsed = text
        .parse::<usize>()
        .map_err(|_| format!("{option} must be a positive integer"))?;
    if parsed == 0 {
        return Err(format!("{option} must be greater than zero"));
    }
    Ok(parsed)
}

fn parse_arguments() -> Result<Option<Arguments>, String> {
    parse_arguments_from(env::args_os().skip(1))
}

fn parse_arguments_from(
    arguments: impl Iterator<Item = OsString>,
) -> Result<Option<Arguments>, String> {
    let mut arguments = arguments;
    let Some(command) = arguments.next() else {
        return Err(usage().to_owned());
    };
    if command == OsString::from("--help") || command == OsString::from("-h") {
        println!("{}", usage());
        return Ok(None);
    }
    let command = match command.to_str() {
        Some("model-inputs") => Command::ModelInputs,
        Some("declarations") => Command::Declarations,
        Some("references") => Command::References,
        Some("imports") => Command::Imports,
        Some("exports") => Command::Exports,
        Some("calls") => Command::Calls,
        Some("inheritance") => Command::Inheritance,
        Some("flow-state") => Command::FlowState,
        Some("async-usage") => Command::AsyncUsage,
        Some("contract-evidence") => Command::ContractEvidence,
        Some(other) => return Err(format!("unknown command: {other}\n{}", usage())),
        None => return Err("command name is not valid UTF-8".to_owned()),
    };

    let mut repository = None;
    let mut pretty = false;
    let mut target_fqn = None;
    let mut target_id = None;
    let mut file = None;
    let mut max_files = DEFAULT_MAX_FILES;
    let mut max_usages = DEFAULT_MAX_USAGES;
    let mut max_sites = DEFAULT_MAX_USAGES;
    let mut direction = None;
    let mut max_files_seen = false;
    let mut max_usages_seen = false;
    let mut max_sites_seen = false;
    let mut direction_seen = false;
    let mut contracts_json = None;
    let mut local_origins = false;
    let mut parameter_ports = false;
    let mut parameter_read_at = None;
    let mut python_only = false;
    let mut query_options_seen = false;

    while let Some(argument) = arguments.next() {
        match argument.to_str() {
            Some("--repo") => {
                if repository.is_some() {
                    return Err("--repo may be supplied only once".to_owned());
                }
                repository = Some(PathBuf::from(next_value(&mut arguments, "--repo")?));
            }
            Some("--format") => {
                let value = next_value(&mut arguments, "--format")?;
                if value != OsString::from("json") {
                    return Err(format!(
                        "unsupported format: {} (expected json)",
                        value.to_string_lossy()
                    ));
                }
            }
            Some("--parameter-ports") if !parameter_ports => parameter_ports = true,
            Some("--parameter-read-at") if parameter_read_at.is_none() => {
                let value = next_value(&mut arguments, "--parameter-read-at")?;
                let (start, end) = value.to_str().and_then(|s| s.split_once(':'))
                    .ok_or("--parameter-read-at requires START:END bytes")?;
                let start = start.parse::<usize>().map_err(|_| "invalid start byte")?;
                let end = end.parse::<usize>().map_err(|_| "invalid end byte")?;
                if start >= end {
                    return Err("invalid parameter read span".into());
                }
                parameter_read_at = Some((start, end));
            }
            Some("--local-origins") if !local_origins => local_origins = true,
            Some("--pretty") => pretty = true,
            Some("--language") => {
                if python_only {
                    return Err("--language may be supplied only once".to_owned());
                }
                if next_value(&mut arguments, "--language")? != OsString::from("python") {
                    return Err("--language supports only python".to_owned());
                }
                python_only = true;
            }
            Some("--target-fqn") => {
                query_options_seen = true;
                if target_fqn.is_some() {
                    return Err("--target-fqn may be supplied only once".to_owned());
                }
                target_fqn = Some(
                    next_value(&mut arguments, "--target-fqn")?
                        .into_string()
                        .map_err(|_| "--target-fqn must be UTF-8".to_owned())?,
                );
            }
            Some("--target-id") => {
                query_options_seen = true;
                if target_id.is_some() {
                    return Err("--target-id may be supplied only once".to_owned());
                }
                target_id = Some(
                    next_value(&mut arguments, "--target-id")?
                        .into_string()
                        .map_err(|_| "--target-id must be UTF-8".to_owned())?,
                );
            }
            Some("--file") => {
                query_options_seen = true;
                if file.is_some() {
                    return Err("--file may be supplied only once".to_owned());
                }
                file = Some(PathBuf::from(next_value(&mut arguments, "--file")?));
            }
            Some("--max-files") => {
                query_options_seen = true;
                if max_files_seen {
                    return Err("--max-files may be supplied only once".to_owned());
                }
                max_files_seen = true;
                max_files = parse_positive_usize(
                    next_value(&mut arguments, "--max-files")?,
                    "--max-files",
                )?;
            }
            Some("--max-usages") => {
                query_options_seen = true;
                if max_usages_seen {
                    return Err("--max-usages may be supplied only once".to_owned());
                }
                max_usages_seen = true;
                max_usages = parse_positive_usize(
                    next_value(&mut arguments, "--max-usages")?,
                    "--max-usages",
                )?;
            }
            Some("--contracts-json") => {
                if contracts_json.is_some() {
                    return Err("--contracts-json may be supplied only once".to_owned());
                }
                contracts_json = Some(PathBuf::from(next_value(
                    &mut arguments,
                    "--contracts-json",
                )?));
            }
            Some("--direction") => {
                query_options_seen = true;
                if direction_seen {
                    return Err("--direction may be supplied only once".to_owned());
                }
                direction_seen = true;
                direction = Some(
                    next_value(&mut arguments, "--direction")?
                        .into_string()
                        .map_err(|_| "--direction must be UTF-8".to_owned())?,
                );
            }
            Some("--max-sites") => {
                query_options_seen = true;
                if max_sites_seen {
                    return Err("--max-sites may be supplied only once".to_owned());
                }
                max_sites_seen = true;
                max_sites = parse_positive_usize(
                    next_value(&mut arguments, "--max-sites")?,
                    "--max-sites",
                )?;
            }
            Some("--help") | Some("-h") => {
                println!("{}", usage());
                return Ok(None);
            }
            Some(option) => return Err(format!("unknown option: {option}\n{}", usage())),
            None => return Err("command-line option is not valid UTF-8".to_owned()),
        }
    }

    let repository = repository.ok_or_else(|| format!("--repo is required\n{}", usage()))?;
    if command != Command::ContractEvidence && contracts_json.is_some() {
        return Err("--contracts-json is valid only for contract-evidence".to_owned());
    }
    if parameter_ports && (command != Command::FlowState || python_only || local_origins) {
        return Err("--parameter-ports requires flow-state without a language filter".into());
    }
    if parameter_read_at.is_some() && (!parameter_ports || target_id.is_none()) {
        return Err("--parameter-read-at requires --parameter-ports and --target-id".into());
    }
    if local_origins && (command != Command::FlowState || !python_only) {
        return Err("--local-origins requires flow-state --language python".into());
    }
    if python_only && !matches!(
        command,
        Command::Declarations | Command::References | Command::Imports | Command::FlowState | Command::AsyncUsage
    ) {
        return Err("--language is valid only for declarations, references, imports, flow-state or async-usage".to_owned());
    }
    match command {
        Command::ModelInputs => {
            if query_options_seen || file.is_some() {
                return Err("model-inputs accepts only --repo and JSON formatting options".to_owned());
            }
        }
        Command::References => {
            if target_fqn.is_some() == target_id.is_some() {
                return Err(
                    "references requires exactly one of --target-id or --target-fqn".to_owned(),
                );
            }
            if target_id.is_some() && file.is_none() {
                return Err(
                    "--target-id requires --file with the declaration's relative source path"
                        .to_owned(),
                );
            }
            if file.is_some() && target_fqn.is_none() && target_id.is_none() {
                return Err("--file requires --target-id or --target-fqn".to_owned());
            }
            if direction_seen || max_sites_seen {
                return Err("--direction and --max-sites are valid only for calls".to_owned());
            }
        }
        Command::Calls => {
            match direction.as_deref() {
                Some("incoming" | "outgoing") => {}
                Some(value) => {
                    return Err(format!(
                        "unsupported calls direction: {value} (expected incoming or outgoing)"
                    ));
                }
                None => return Err("calls requires --direction incoming|outgoing".to_owned()),
            }
            if target_fqn.is_some() == target_id.is_some() {
                return Err("calls requires exactly one of --target-id or --target-fqn".to_owned());
            }
            if target_id.is_some() && file.is_none() {
                return Err(
                    "--target-id requires --file with the declaration's relative source path"
                        .to_owned(),
                );
            }
            if file.is_some() && target_fqn.is_none() && target_id.is_none() {
                return Err("--file requires --target-id or --target-fqn".to_owned());
            }
            if max_usages_seen {
                return Err("--max-usages is valid only for references".to_owned());
            }
            if direction.as_deref() == Some("outgoing") && max_files_seen {
                return Err("--max-files is valid only for incoming calls".to_owned());
            }
        }
        Command::Inheritance => {
            match direction.as_deref() {
                Some("ancestors" | "descendants" | "member-family") => {}
                Some(value) => {
                    return Err(format!(
                        "unsupported inheritance direction: {value} (expected ancestors, descendants or member-family)"
                    ));
                }
                None => {
                    return Err(
                        "inheritance requires --direction ancestors|descendants|member-family"
                            .to_owned(),
                    );
                }
            }
            if target_fqn.is_some() == target_id.is_some() {
                return Err(
                    "inheritance requires exactly one of --target-id or --target-fqn".to_owned(),
                );
            }
            if target_id.is_some() && file.is_none() {
                return Err(
                    "--target-id requires --file with the declaration's relative source path"
                        .to_owned(),
                );
            }
            if max_files_seen || max_usages_seen || max_sites_seen {
                return Err("query budgets are not configurable for inheritance".to_owned());
            }
        }
        Command::Imports | Command::Exports => {
            if target_fqn.is_some() || target_id.is_some() || max_files_seen || max_usages_seen {
                return Err(
                    "references selectors and budgets are valid only for the references command"
                        .to_owned(),
                );
            }
            if direction_seen || max_sites_seen {
                return Err("--direction and --max-sites are valid only for calls".to_owned());
            }
        }
        Command::ContractEvidence => {
            if target_id.is_none()
                || target_fqn.is_some()
                || file.is_none()
                || contracts_json.is_none()
            {
                return Err(
                    "contract-evidence requires --target-id, --file and --contracts-json"
                        .to_owned(),
                );
            }
            if direction_seen || max_files_seen || max_usages_seen || max_sites_seen {
                return Err(
                    "contract-evidence does not accept graph traversal budgets or direction"
                        .to_owned(),
                );
            }
        }
        Command::FlowState | Command::AsyncUsage => {
            let operation = if command == Command::FlowState { "flow-state" } else { "async-usage" };
            if file.is_none() {
                return Err(format!("{operation} requires --file REL_PATH"));
            }
            let scoped = command == Command::FlowState && !python_only;
            if target_fqn.is_some() || (!scoped && target_id.is_some()) || max_files_seen || max_usages_seen {
                return Err(format!("{operation} accepts only a file-scoped query"));
            }
            if direction_seen || max_sites_seen {
                return Err("--direction and --max-sites are valid only for calls".to_owned());
            }
        }
        Command::Declarations
            if query_options_seen
                && (target_fqn.is_some()
                    || target_id.is_some()
                    || direction_seen
                    || max_files_seen
                    || max_sites_seen
                    || max_usages_seen) =>
        {
            return Err(
                "query selectors and budgets are valid only for references, calls or inheritance"
                    .to_owned(),
            );
        }
        Command::Declarations => {}
    }

    Ok(Some(Arguments {
        command,
        repository,
        pretty,
        target_fqn,
        target_id,
        file,
        max_files,
        max_usages,
        direction,
        max_sites,
        contracts_json,
        local_origins,
        parameter_ports,
        parameter_read_at,
        python_only,
    }))
}

pub(crate) fn source_range(range: &Range) -> Value {
    json!({
        "start_byte": range.start_byte,
        "end_byte": range.end_byte,
        "start_line": range.start_line,
        "end_line": range.end_line,
    })
}

pub(crate) fn source_span_record(
    span: brokk_bifrost_analysis::analyzer::semantic::SourceSpan,
) -> Value {
    json!({
        "start_byte": span.start_byte(),
        "end_byte": span.end_byte(),
        "start_line": span.start().line() + 1,
        "end_line": span.end().line() + 1,
    })
}

pub(crate) fn declaration_record(unit: &CodeUnit, workspace: &dyn CodeUnitIndex) -> Value {
    let mut ranges = workspace.ranges_of(unit);
    ranges.sort();
    ranges.dedup();
    declaration_with_ranges(unit, &ranges)
}

fn declaration_with_ranges(unit: &CodeUnit, ranges: &[Range]) -> Value {
    let primary_range = ranges.first().map(source_range);
    json!({
        "declaration_id": unit.declaration_id().to_string(),
        "kind": unit.kind().identity_label(),
        "name": unit.terminal_name(),
        "qualified_name": unit.fq_name_str(),
        "qualified_name_segments": unit.fq_segment_texts(),
        "signature": unit.signature(),
        "language": unit.source().declaration_language().config_label(),
        "source_path": unit.source().rel_path().to_string_lossy(),
        "source_range": primary_range,
        "source_ranges": ranges.iter().map(source_range).collect::<Vec<_>>(),
        "synthetic": unit.is_synthetic(),
    })
}

/// 复用本次 Session 请求已校验的完整源码快照，避免重复遍历源码。
/// 独立 CLI 每次重新取快照，Session 每次请求仍执行完整校验。
pub(crate) fn source_snapshot_for_query(project: &dyn Project) -> io::Result<Arc<SourceSnapshot>> {
    if SESSION_ACTIVE.with(Cell::get) {
        if let Some(snapshot) = SESSION_VERIFIED_SNAPSHOT.with(|slot| slot.borrow().clone()) {
            return Ok(snapshot);
        }
    }
    SourceSnapshot::capture(project).map(Arc::new)
}

fn activate_query_models(
    workspace: &WorkspaceAnalyzer,
    config: &AnalyzerConfig,
    root: &std::path::Path,
) -> Result<(), Box<dyn Error>> {
    SESSION_IMAGE.with(|slot| {
        let image = slot.borrow();
        let origin = image.as_ref().map_or(root, |image| image.origin.as_path());
        // 冻结视图决定选择文档，原仓持有 catalog；不以实时配置替换历史配置。
        rqg_graph::workspace::activate_installed_python_models_from(workspace, config, root, origin)
    })
}

fn query_store(root: &std::path::Path) -> StoreIdentity {
    SESSION_IMAGE.with(|slot| {
        if let Some(image) = slot.borrow().as_ref().filter(|image| image.persistent) {
            StoreIdentity::persistent(&image.origin)
        } else if has_object_database(root) {
            StoreIdentity::persistent(root)
        } else {
            StoreIdentity::ephemeral(root)
        }
    })
}

pub(crate) fn open_workspace_with_progress(
    project: Arc<dyn Project>,
    config: AnalyzerConfig,
) -> Result<Arc<WorkspaceAnalyzer>, Box<dyn Error>> {
    open_workspace_with_language_scope(project, config, false)
}

pub(crate) fn open_workspace_with_language_scope(
    project: Arc<dyn Project>,
    config: AnalyzerConfig,
    python_only: bool,
) -> Result<Arc<WorkspaceAnalyzer>, Box<dyn Error>> {
    let packs_config = match load_workspace_packs_config_at(project.root()) {
        Ok(config) => config,
        Err(error) => {
            SESSION_WORKSPACE.with(|slot| { slot.borrow_mut().take(); });
            return Err(error.into());
        }
    };
    if let Some(cached) = SESSION_ACTIVE
        .with(Cell::get)
        .then(|| {
            SESSION_WORKSPACE.with(|slot| {
                slot.borrow()
                    .as_ref()
                    .filter(|(root, scope, selected, packs, _, _)| root == project.root() && *scope == python_only && selected == &config && packs == &packs_config)
                    .map(|(_, _, _, _, workspace, _)| Arc::clone(workspace))
            })
        })
        .flatten()
    {
        if let Err(error) = activate_query_models(&cached, &config, project.root()) {
            SESSION_WORKSPACE.with(|slot| { slot.borrow_mut().take(); });
            return Err(error);
        }
        return Ok(cached);
    }
    // A different scope must be rebuilt; release the prior workspace before
    // constructing it so mixed-language sessions do not retain both at once.
    if SESSION_ACTIVE.with(Cell::get) {
        SESSION_WORKSPACE.with(|slot| {
            slot.borrow_mut().take();
        });
    }
    let budget = RetentionBudget::new(config.retention_budget_bytes());
    let revision = SESSION_IMAGE.with(|slot| {
        let image = slot.borrow();
        let image = image.as_ref().filter(|image| image.persistent)?;
        Some(SESSION_VERIFIED_SNAPSHOT.with(|source| {
            let source = source.borrow();
            image.workspace(Arc::clone(&project), config.clone(), python_only,
                source.as_deref().ok_or("unverified revision image")?, &budget)
        }))
    }).transpose()?;
    let mut projection = None;
    let workspace = if let Some((workspace, lease)) = revision {
        projection = Some(lease);
        workspace
    } else if python_only {
        use brokk_bifrost_core::analyzer::Language;
        let languages = std::collections::BTreeSet::from([Language::Python]);
        if has_object_database(project.root()) {
            WorkspaceAnalyzer::build_persisted_for_languages_with_budget(
                Arc::clone(&project),
                config.clone(),
                &languages,
                &budget,
            )?
        } else {
            WorkspaceAnalyzer::build_ephemeral_for_languages_footgun_with_budget(
                Arc::clone(&project),
                config.clone(),
                &languages,
                &budget,
            )?
        }
    } else if has_object_database(project.root()) {
        let current_progress = Arc::new(Mutex::new(None));
        let progress_state = Arc::clone(&current_progress);
        let workspace = WorkspaceAnalyzer::build_persisted_with_budget_and_progress(
            Arc::clone(&project),
            config.clone(),
            &budget,
            move |event| {
                let mut current = progress_state.lock().expect("Bifrost progress mutex");
                let phase = (event.phase, event.language);
                if *current != Some(phase) {
                    if current.is_some() {
                        eprintln!();
                    }
                    *current = Some(phase);
                }
                let total = event.total.max(1);
                let completed = event.completed.min(total);
                let width = 20usize;
                let filled = completed.saturating_mul(width) / total;
                let bar = format!("{}{}", "#".repeat(filled), "-".repeat(width - filled));
                let percent = completed.saturating_mul(100) / total;
                eprint!(
                    "\r[Bifrost] {:?} {} [{bar}] {percent:>3}% {}/{}",
                    event.phase,
                    event.language.config_label(),
                    event.completed,
                    event.total,
                );
                if let Some(file) = event.file.as_ref() {
                    eprint!(" {}", file.rel_path().display());
                }
                let _ = io::stderr().flush();
            },
        )?;
        eprintln!();
        workspace
    } else {
        WorkspaceAnalyzer::build_ephemeral_footgun_with_budget(
            Arc::clone(&project),
            config.clone(),
            &budget,
        )?
    };
    activate_query_models(&workspace, &config, project.root())?;
    let workspace = Arc::new(workspace);
    if SESSION_ACTIVE.with(Cell::get) {
        SESSION_WORKSPACE.with(|slot| {
            *slot.borrow_mut() = Some((
                project.root().to_path_buf(),
                python_only,
                config,
                packs_config,
                Arc::clone(&workspace),
                projection,
            ));
        });
    }
    Ok(workspace)
}

fn declarations_document(
    repository: PathBuf,
    selected_file: Option<PathBuf>,
    python_only: bool,
    trace_root: Option<&std::path::Path>,
) -> Result<Value, Box<dyn Error>> {
    let profile = env::var_os("RQG_GRAPH_PROFILE").is_some();
    let mut stage_start = std::time::Instant::now();
    let mut phase = |label: &str| {
        if profile {
            eprintln!(
                "[RQG-PROFILE] {label}: {:.3}s",
                stage_start.elapsed().as_secs_f64()
            );
        }
        stage_start = std::time::Instant::now();
    };
    // Only the immutable trace workspace shares a native listing. Admission
    // and the final source check always use fresh FilesystemProject instances.
    let project = if trace_root.is_some() {
        use brokk_bifrost_core::analyzer::project::WorkspaceFileListingCache;
        let root = repository.canonicalize()?;
        let listing = Arc::new(WorkspaceFileListingCache::new(root.clone()));
        FilesystemProject::with_cached_listing(root, listing)?
    } else {
        FilesystemProject::new(repository)?
    };
    let source_snapshot = source_snapshot_for_query(&project)?;
    phase("source_snapshot");
    let store = crate::query_store(project.root());
    let (files, omissions) = project.all_files_with_omissions()?;
    // 文件选择只收窄声明与语义投影；跨文件身份及 Session 仍使用完整快照。
    // 无文件选择时维持工作区声明索引，不额外派生各文件的 FlowState。
    let workspace_files = &files;
    // StaticDomain needs every Python function to check negative as well
    // as positive dependencies. Preserve its original full declaration set.
    let trace_root = trace_root.filter(|_| files.iter().any(|file|
        file.language() != brokk_bifrost_core::analyzer::Language::Python
    ));
    let files = files.iter().filter(|file| {
        selected_file.as_ref().is_none_or(|path| file.rel_path() == path.as_path())
    }).collect::<Vec<_>>();
    phase("file_listing");
    let project: Arc<dyn Project> = Arc::new(project);
    let cache = selected_file.is_none().then(|| {
        declaration_projection::Cache::open(project.root(), &source_snapshot, python_only)
    }).flatten();
    let partition = if env::var("RQG_CATALOG_SYNTAX").as_deref() == Ok("1")
        && selected_file.is_none()
        && trace_root.is_none()
        && !python_only
        && source_snapshot.coverage.listing_complete
        && plain_source_session(project.root())?
        && load_workspace_packs_config_at(project.root())?.is_none()
    {
        catalog_syntax::partition(&project, &files, &source_snapshot, cache.as_ref())?
    } else {
        None
    };
    let (mut local, workspace) = match partition {
        Some(partition) => partition,
        None => (BTreeMap::new(), open_workspace_with_language_scope(
            Arc::clone(&project), AnalyzerConfig::default(), python_only,
        )?),
    };
    phase("workspace_build_or_open");
    let analyzer = workspace.analyzer();
    let adapter = FactsAdapter::new(analyzer);
    // An interactive location only needs the declaration rows of its file.
    // Still compute workspace admission and parse status for *every* file,
    // sharing exactly the same native coverage with subsequent call batches.
    let inventory = if trace_root.is_some() {
        Some(interactive_reads::session_workspace_coverage(
            &workspace, &adapter, &source_snapshot, workspace_files, !omissions.is_empty(),
        )?)
    } else {
        None
    };
    let mut file_declaration_counts = BTreeMap::<String, usize>::new();
    let local_files = local.keys().cloned().collect::<std::collections::BTreeSet<_>>();
    let mut declaration_rows = Vec::new();
    let mut reused = 0;
    let mut computed = 0;
    let mut analyzed = files.iter().copied()
        .filter(|file| trace_root.is_none_or(|path| file.rel_path() == path))
        .filter(|file| local_files.contains(file.rel_path()) || analyzer.is_analyzed(file)).collect::<Vec<_>>();
    analyzed.sort_by(|left, right| left.rel_path().cmp(right.rel_path()));
    phase("declaration_collect");
    #[cfg(feature = "flow")]
    let parallel_rows = if dependency_frontier::variable_enabled()
        && std::env::var_os("RQG_EXPERIMENT_PARALLEL_DECLARATIONS").as_deref() != Some(std::ffi::OsStr::new("0"))
        && local.is_empty() && cache.is_some() && analyzed.len() >= 64
        && !analyzer.read_ledger_attached() && analyzer.active_query_cancellation().is_none()
        && SESSION_VERIFIED_SNAPSHOT.with(|slot| slot.borrow().is_some())
        && plain_source_session(project.root())?
    {
        let count = dependency_frontier::worker_count(analyzed.len().div_ceil(32));
        if count > 1 {
            let started = std::time::Instant::now();
            let cache = cache.as_ref();
            let rows = std::thread::scope(|scope| {
                let pending = analyzed.chunks(analyzed.len().div_ceil(count))
                    .map(|chunk| scope.spawn(move || {
                        chunk.iter().map(|file| declaration_projection::rows(analyzer, file, cache)).collect::<Vec<_>>()
                    }))
                    .collect::<Vec<_>>();
                let results = pending.into_iter().map(|worker| worker.join()).collect::<Vec<_>>();
                results.into_iter().collect::<Result<Vec<_>, _>>().ok()
                    .map(|chunks| chunks.into_iter().flatten().collect::<Vec<_>>())
            });
            if profile {
                eprintln!("[RQG-PROFILE] parallel declaration projections workers={count} elapsed_ms={} complete={}",
                    started.elapsed().as_millis(), rows.is_some());
            }
            rows
        } else {
            None
        }
    } else {
        None
    };
    #[cfg(not(feature = "flow"))]
    let parallel_rows: Option<Vec<(Vec<Value>, bool)>> = None;
    let mut parallel_rows = parallel_rows.map(Vec::into_iter);
    for file in analyzed {
        let (rows, hit) = parallel_rows.as_mut().and_then(Iterator::next).unwrap_or_else(|| {
            local.remove(file.rel_path()).unwrap_or_else(|| declaration_projection::rows(analyzer, file, cache.as_ref()))
        });
        if hit {
            reused += 1;
        } else {
            computed += 1;
        }
        file_declaration_counts.insert(file.rel_path().to_string_lossy().into_owned(), rows.len());
        declaration_rows.extend(rows);
    }
    if profile {
        eprintln!("[RQG-PROFILE] declaration_projection computed_files={computed} reused_files={reused}");
    }
    phase("declaration_rows");

    let mut partial_files = 0usize;
    let mut unsupported_files = 0usize;
    let mut analyzed_files = 0usize;
    let file_rows = files
        .iter()
        .enumerate()
        .map(|(index, file)| {
            let path = file.rel_path().to_string_lossy().into_owned();
            let language = file.language().config_label();
            let status = if let Some(inventory) = &inventory {
                let status = inventory.rows[index].1;
                unsupported_files += usize::from(status == "unsupported");
                analyzed_files += usize::from(status != "unsupported");
                partial_files += usize::from(status == "partial");
                status
            } else if local_files.contains(file.rel_path()) {
                analyzed_files += 1;
                "complete"
            } else if !analyzer.is_analyzed(file) {
                unsupported_files += 1;
                "unsupported"
            } else {
                analyzed_files += 1;
                if adapter.parse_completeness(file).label() == "partial" {
                    partial_files += 1;
                    "partial"
                } else {
                    "complete"
                }
            };
            json!({
                "path": path,
                "language": language,
                "status": status,
                "declarations": trace_root.is_none_or(|root| file.rel_path() == root)
                    .then(|| file_declaration_counts.get(&path).copied().unwrap_or(0)),
            })
        })
        .collect::<Vec<_>>();

    phase("file_rows");
    let omission_rows = omissions
        .iter()
        .map(|omission| {
            json!({
                "path": omission.path.to_string_lossy(),
                "reason": format!("{:?}", omission.reason),
            })
        })
        .collect::<Vec<_>>();

    // 文件语义查询也属于同一次 provider；先执行再采集 panic ledger，
    // 避免其内部捕获的 panic 被较早生成的 complete 状态掩盖。
    let native_semantics: Option<Value> = if let Some(path) = selected_file.as_ref() {
        #[cfg(feature = "flow")]
        {
            let file = files.iter().find(|file| file.rel_path() == path.as_path())
                .ok_or_else(|| format!("source file not found in workspace: {}", path.display()))?;
            if python_only && file.language() != brokk_bifrost_core::analyzer::Language::Python {
                return Err("Python analysis scope requires a Python source file".into());
            }
            Some(crate::native_semantics_cli::declarations_projection(
                &workspace, file, &source_snapshot,
            ))
        }
        #[cfg(not(feature = "flow"))]
        {
            let _ = path;
            return Err("file-scoped declarations requires the Graph 'flow' feature".into());
        }
    } else {
        None
    };
    #[cfg(feature = "flow")]
    let native_failure = native_semantics.as_ref().and_then(crate::native_semantics_cli::query_failure);
    #[cfg(not(feature = "flow"))]
    let native_failure: Option<QueryTermination> = None;
    let provider_panics = provider_panic_diagnostics();
    let termination = if !provider_panics.is_empty() {
        QueryTermination::Failed("native declarations provider panicked".to_owned())
    } else if let Some(failure) = native_failure {
        failure
    } else if partial_files > 0
        || unsupported_files > 0
        || !omission_rows.is_empty()
    {
        QueryTermination::Partial("workspace_coverage_incomplete".to_owned())
    } else {
        QueryTermination::Complete
    };
    let status = match &termination {
        QueryTermination::Complete => "complete",
        QueryTermination::Failed(_) => "failed",
        QueryTermination::Cancelled => "cancelled",
        QueryTermination::BudgetExhausted(_) => "budget_exhausted",
        QueryTermination::Partial(_) => "partial",
    };

    let query_scope = selected_file.as_ref().map_or_else(
        || "declarations:workspace".to_owned(),
        |path| format!("declarations:file:{}", path.display()),
    );
    let query_scope = if python_only {
        format!("{query_scope}:language:python")
    } else {
        query_scope
    };
    let provider_run = ProviderRun::capture(
        project.as_ref(),
        &AnalyzerConfig::default(),
        store,
        query_scope,
        QueryBudget::default(),
        termination,
        None,
        None,
    ).with_semantic_models(&workspace);
    phase("provider_run");
    let source_snapshot_record = json!({
        "sha256": source_snapshot.sha256,
        "root_kind": source_snapshot.root_kind,
        "git_head": source_snapshot.git_head,
        "git_tree": source_snapshot.git_tree,
        "analysis_generation": source_snapshot.analysis_generation,
        "files": source_snapshot.files.len(),
        "coverage": source_snapshot.coverage,
    });

    let mut document = json!({
        "schema": DECLARATIONS_SCHEMA,
        "provider": "bifrost-native",
        "provider_version": BIFROST_VERSION,
        "provider_commit": BIFROST_COMMIT,
        "status": status,
        "workspace": {
            "session_snapshot_check": true,
            "parameter_ports": true,
            "variable_procedure_flow": cfg!(feature = "flow"),
            "parameter_read_at": cfg!(feature = "flow"),
            "files_total": files.len(),
            "files_analyzed": analyzed_files,
            "files_partial": partial_files,
            "files_unsupported": unsupported_files,
            "files_omitted": omission_rows.len(),
            "declarations": declaration_rows.len(),
        },
        "files": file_rows,
        "declarations": declaration_rows,
        "omissions": omission_rows,
        "provider_panics": provider_panics,
        "source_snapshot": source_snapshot_record,
        "provider_run": provider_run,
    });
    if let Some(path) = trace_root {
        // The provider evaluates the full workspace. Only its serialized
        // declaration rows are a projection, not a global declaration count.
        document["workspace"]["declaration_filter"] = json!(path);
        document["workspace"]["projected_declarations"] = document["workspace"]["declarations"].take();
    }
    if let Some(native_semantics) = native_semantics {
        document["workspace"]["coverage_scope"] = json!("selected_file");
        document["native_semantics"] = native_semantics;
    }
    Ok(document)
}

fn frontier_enabled() -> bool {
    #[cfg(feature = "flow")]
    return dependency_frontier_enabled();
    #[cfg(not(feature = "flow"))]
    false
}

fn dependency_frontier_enabled() -> bool {
    std::env::var_os("RQG_EXPERIMENT_DEPENDENCY_FRONTIER").as_deref()
        != Some(std::ffi::OsStr::new("0"))
}

fn clear_provider_panic_diagnostics() {
    if let Some(diagnostics) = PROVIDER_PANICS.get() {
        diagnostics
            .lock()
            .expect("provider panic diagnostics mutex")
            .clear();
    }
}

fn document_for(arguments: Arguments) -> Result<Value, Box<dyn Error>> {
    clear_provider_panic_diagnostics();
    let document = match arguments.command {
        Command::ModelInputs => {
            let repository = arguments.repository.canonicalize()?;
            let (_, catalog_root) = SESSION_IMAGE.with(|slot| {
                let image = slot.borrow();
                let owner = image
                    .as_ref()
                    .map_or(repository.as_path(), |image| image.origin.as_path());
                rqg_graph::workspace::installed_python_model_inputs_from(&repository, owner)
            })?;
            // 仅确认输入是否存在；存在时由原激活路径验证并计算模型身份。
            let catalog_present = catalog_root.try_exists()?;
            json!({
                "schema": "rqg.graph.model-inputs.v1",
                "repository": repository,
                "catalog_root": catalog_root,
                "catalog_present": catalog_present,
            })
        }
        Command::Declarations => declarations_document(
            arguments.repository,
            arguments.file,
            arguments.python_only,
            None,
        )?,
        Command::References => references_cli::document(references_cli::Arguments {
            repository: arguments.repository,
            target_fqn: arguments.target_fqn,
            target_id: arguments.target_id,
            file: arguments.file,
            max_files: arguments.max_files,
            max_usages: arguments.max_usages,
            python_only: arguments.python_only,
        })?,
        Command::Imports => imports_cli::document(imports_cli::Arguments {
            python_only: arguments.python_only,
            repository: arguments.repository,
            file: arguments.file,
        })?,
        Command::Exports => exports_cli::document(exports_cli::Arguments {
            repository: arguments.repository,
            file: arguments.file,
        })?,
        Command::Calls => calls_cli::document(calls_cli::Arguments {
            repository: arguments.repository,
            direction: calls_cli::Direction::parse(
                arguments
                    .direction
                    .as_deref()
                    .expect("calls direction validated"),
            )?,
            target_fqn: arguments.target_fqn,
            target_id: arguments.target_id,
            file: arguments.file,
            max_files: arguments.max_files,
            max_sites: arguments.max_sites,
        })?,
        Command::Inheritance => inheritance_cli::document(inheritance_cli::Arguments {
            repository: arguments.repository,
            direction: inheritance_cli::Direction::parse(
                arguments
                    .direction
                    .as_deref()
                    .expect("inheritance direction validated"),
            )?,
            target_fqn: arguments.target_fqn,
            target_id: arguments.target_id,
            file: arguments.file,
        })?,
        Command::ContractEvidence => {
            contract_evidence_cli::document(contract_evidence_cli::Arguments {
                repository: arguments.repository,
                target_id: arguments
                    .target_id
                    .expect("contract-evidence target validated"),
                file: arguments.file.expect("contract-evidence file validated"),
                contracts_json: arguments
                    .contracts_json
                    .expect("contract-evidence request validated"),
            })?
        }
        #[cfg(feature = "flow")]
        Command::FlowState => flow_state_cli::document(flow_state_cli::Arguments {
            repository: arguments.repository,
            file: arguments.file.expect("flow-state file validated"),
            python_only: arguments.python_only,
        }, arguments.local_origins, arguments.parameter_ports, arguments.target_id.as_deref(), arguments.parameter_read_at)?,
        #[cfg(not(feature = "flow"))]
        Command::FlowState => return Err("flow-state requires the Graph 'flow' feature".into()),
        #[cfg(feature = "flow")]
        Command::AsyncUsage => async_usage_cli::document(flow_state_cli::Arguments {
            repository: arguments.repository,
            file: arguments.file.expect("async-usage file validated"),
            python_only: arguments.python_only,
        })?,
        #[cfg(not(feature = "flow"))]
        Command::AsyncUsage => return Err("async-usage requires the Graph 'flow' feature".into()),
    };
    Ok(document)
}

/// External packs require the workspace owner's full activation and validation.
fn plain_source_session(root: &std::path::Path) -> Result<bool, Box<dyn Error>> {
    if SESSION_IMAGE.with(|slot| slot.borrow().is_some()) {
        return Ok(false);
    }
    let (config, catalog) = rqg_graph::workspace::installed_python_model_inputs(root)?;
    Ok(config.is_none() && !catalog.try_exists()?)
}

/// Keep a single Bifrost workspace alive for the complete stdin JSONL session.
/// Existing six one-shot commands and their JSON schemas remain unchanged.
fn run_session() -> Result<(), Box<dyn Error>> {
    let mut options = env::args_os().skip(2);
    if options.next().as_deref() != Some(std::ffi::OsStr::new("--repo")) {
        return Err("session requires --repo PATH".into());
    }
    let repository = PathBuf::from(options.next().ok_or("session requires a repository path")?);
    if options.next().is_some() {
        return Err("session accepts only --repo PATH".into());
    }
    let repository = repository.canonicalize()?;
    let image = SessionImage::open(&repository)?;
    let mut baseline = {
        let _profile = brokk_bifrost_core::profiling::scope("rqg.session.capture_source");
        SessionSourceSnapshot::capture(&FilesystemProject::new(repository.clone())?)?
    };
    if let Some(view) = &image {
        view.verify()?;
        baseline.bind_image(&view.origin, &view.scope)?;
    }
    #[cfg(all(target_os = "linux", target_env = "gnu"))]
    let mut trim_after_build = image.is_some();
    SESSION_IMAGE.with(|slot| *slot.borrow_mut() = image);
    SESSION_ACTIVE.with(|flag| flag.set(true));
    let frozen_calls = (env::var_os("RQG_EXPERIMENT_FROZEN_CALLS").as_deref() != Some(std::ffi::OsStr::new("0"))
        && plain_source_session(&repository)?)
        .then(brokk_bifrost_python_analysis::analyzer::python::native_request::FrozenCallTargets::default);
    #[cfg(feature = "flow")]
    let frontier_cache = (frozen_calls.is_some() && dependency_frontier::enabled())
        .then(dependency_frontier::new_cache);
    let profile_frozen_calls = env::var_os("RQG_GRAPH_PROFILE").is_some();
    let stdin = io::stdin();
    let stdout = io::stdout();
    let mut writer = stdout.lock();
    let mut respond = |parsed: serde_json::Result<Value>| -> Result<bool, Box<dyn Error>> {
        let request_id = parsed
            .as_ref()
            .ok()
            .and_then(|x| x.get("id"))
            .cloned()
            .unwrap_or(Value::Null);
        let request_span = brokk_bifrost_core::profiling::scope_with(|| {
            let operation = parsed.as_ref().ok().and_then(|row| row["argv"][0].as_str()).unwrap_or("invalid");
            format!("rqg.session.request.{operation}")
        });
        let result = (|| -> Result<Value, Box<dyn Error>> {
            let mut request = parsed?;
            let partition_reads = request.get_mut("rqg_partition_reads").map(Value::take);
            let args = request
                .get("argv")
                .and_then(Value::as_array)
                .ok_or("session request requires argv string array")?;
            let mut argv = Vec::<OsString>::with_capacity(args.len() + 2);
            for arg in args {
                argv.push(OsString::from(
                    arg.as_str().ok_or("argv elements must be strings")?,
                ));
            }
            if argv
                .iter()
                .any(|argument| argument == "--help" || argument == "-h")
            {
                return Err("help output is unavailable in JSONL session requests".into());
            }
            // Session-only confirmation runs the same source and model checks
            // without projecting every declaration a second time.
            let confirm = argv.len() == 1 && argv[0] == "verify-snapshot";
            let snapshot_key = argv.len() == 1 && argv[0] == "snapshot-key";
            let trace_root = (argv.len() == 2 && argv[0] == "trace-roots")
                .then(|| PathBuf::from(&argv[1]));
            let batch = if argv.first().is_some_and(|arg| arg == "calls-batch") {
                if argv.len() != 3 {
                    return Err("calls-batch requires direction and JSON selectors".into());
                }
                let direction = argv[1].to_str().ok_or("invalid direction")?;
                let items = argv[2].to_str().ok_or("invalid targets")?;
                if direction == "planned" {
                    let schedule: Vec<(String, calls_cli::Selector)> = serde_json::from_str(items)?;
                    if schedule.is_empty() || schedule.len() > 128 {
                        return Err("invalid Graph schedule size".into());
                    }
                    let (directions, selectors): (Vec<_>, Vec<_>) = schedule.into_iter()
                        .map(|(name, item)| calls_cli::Direction::parse(&name).map(|dir| (dir, item)))
                        .collect::<Result<Vec<_>, _>>()?.into_iter().unzip();
                    Some((directions[0], selectors, Some(directions)))
                } else {
                    Some((calls_cli::Direction::parse(direction)?, serde_json::from_str(items)?, None))
                }
            } else {
                None
            };
            let local_batch = argv.first().is_some_and(|arg| arg == "flow-local-batch");
            let flow_batch = if local_batch || argv.first().is_some_and(|arg| arg == "flow-state-batch") {
                if argv.len() != 2 { return Err("flow-state-batch requires JSON paths".into()); }
                Some(serde_json::from_str::<Vec<PathBuf>>(argv[1].to_str().ok_or("invalid paths")?)?)
            } else { None };
            if confirm || snapshot_key || trace_root.is_some() || batch.is_some() || flow_batch.is_some() {
                argv.truncate(1);
                argv[0] = OsString::from("declarations");
            }
            argv.push(OsString::from("--repo"));
            argv.push(repository.as_os_str().to_os_string());
            let arguments = parse_arguments_from(argv.into_iter())
                .map_err(io::Error::other)?
                .ok_or("session requests must execute a Graph command")?;
            let verified = {
                let _profile = brokk_bifrost_core::profiling::scope("rqg.session.verify_source");
                SESSION_IMAGE.with(|slot| -> Result<_, Box<dyn Error>> {
                    #[cfg(unix)]
                    if let Some(image) = slot.borrow().as_ref() {
                        image.verify()?;
                        return Ok(Some(baseline.captured()));
                    }
                    Ok(baseline.verify(&FilesystemProject::new(repository.clone())?)?)
                })?
            };
            let Some(current) = verified else {
                if let Err(error) = load_workspace_packs_config_at(&repository) {
                    SESSION_WORKSPACE.with(|slot| { slot.borrow_mut().take(); });
                    return Err(error.into());
                }
                return Err("source snapshot changed: restart the Graph session".into());
            };
            if snapshot_key {
                return Ok(json!({
                    "schema":"rqg.graph.snapshot_key.v1",
                    "sha256":current.sha256,
                    "configuration": format!("{:#?}", AnalyzerConfig::default()),
                    "reusable":plain_source_session(&repository)?,
                    "interactive_reads":true,
                    "trace_roots":true,
                    "trace_plan":frontier_enabled(),
                    "partition_reads":frontier_enabled(),
                }));
            }
            SESSION_VERIFIED_SNAPSHOT.with(|slot| *slot.borrow_mut() = Some(current));
            let metadata_only = arguments.command == Command::ModelInputs;
            let partitions = (frontier_enabled()
                && batch.is_some())
                .then_some(partition_reads)
                .flatten();
            let partitioned = partitions.is_some();
            let run = || -> Result<Value, Box<dyn Error>> {
              let doc = if let Some(path) = trace_root {
                clear_provider_panic_diagnostics();
                declarations_document(repository.clone(), None, false, Some(&path))?
            } else if let Some((direction, items, directions)) = batch {
                clear_provider_panic_diagnostics();
                calls_cli::batch(repository.clone(), direction, items, partitions, directions)?
            } else if let Some(paths) = flow_batch {
                clear_provider_panic_diagnostics();
                #[cfg(feature = "flow")]
                { flow_state_cli::batch(repository.clone(), paths, local_batch)? }
                #[cfg(not(feature = "flow"))]
                { let _ = paths; return Err("flow-state requires flow feature".into()); }
            } else if confirm {
                let project = Arc::new(FilesystemProject::new(repository.clone())?);
                let snapshot = source_snapshot_for_query(project.as_ref())?;
                let config = AnalyzerConfig::default();
                let run = ProviderRun::capture(
                    project.as_ref(), &config, query_store(&repository),
                    "verify-snapshot", QueryBudget::default(), QueryTermination::Complete,
                    None, None,
                );
                // A cache-only trace has no active workspace. The native source
                // verification above still covers membership and current bytes.
                let run = if SESSION_WORKSPACE.with(|slot| slot.borrow().is_none())
                    && plain_source_session(&repository)? {
                    run
                } else {
                    let workspace = open_workspace_with_progress(project, config)?;
                    run.with_semantic_models(&workspace)
                };
                json!({"schema":"rqg.graph.snapshot_check.v1",
                       "sha256":snapshot.sha256, "provider_run":run})
            } else {
                document_for(arguments)?
            };
              Ok(doc)
            };
            #[cfg(feature = "flow")]
            let run = || dependency_frontier::with_cache(frontier_cache.as_ref(), run);
            let run = || match &frozen_calls {
                Some(memo) => memo.enter(run),
                None => run(),
            };
            let document = if !partitioned && let Some(scope) = request["rqg_read_scope"].as_str()
                && let Some(snapshot) = SESSION_VERIFIED_SNAPSHOT.with(|slot| slot.borrow().clone())
            {
                interactive_reads::query(
                    &repository, &snapshot, args, scope,
                    request.get("rqg_prior_reads").cloned(), run,
                )?
            } else {
                run()?
            };
            SESSION_IMAGE.with(|slot| slot.borrow().as_ref().map(SessionImage::verify).transpose())?;
            // 只读元数据不发布模型，不改变该会话的已激活身份。
            // A deferred plan has no provider evidence. The ordinary batch
            // establishes its own model context and query scope.
            if metadata_only || document["deferred"] == true {
                return Ok(document);
            }
            let models = document["provider_run"]["semantic_model_sha256"].as_str().map(str::to_owned);
            let changed = SESSION_MODEL_CONTEXT.with(|slot| {
                let mut previous = slot.borrow_mut();
                match previous.as_ref() {
                    Some(previous) => previous != &models,
                    None => { *previous = Some(models); false }
                }
            });
            if changed {
                SESSION_WORKSPACE.with(|slot| { slot.borrow_mut().take(); });
                return Err("semantic model context changed: restart the Graph session".into());
            }
            Ok(document)
        })();
        SESSION_VERIFIED_SNAPSHOT.with(|slot| *slot.borrow_mut() = None);
        let healthy = result.is_ok() && provider_panic_diagnostics().is_empty();
        // A successful JSONL envelope can still contain failed selectors.
        // Preserve their original replies, but never extend a query across them.
        let reusable = healthy && result.as_ref().is_ok_and(|doc| {
            doc["schema"] == "rqg.graph.calls_batch.v1"
                && doc["deferred"] != true
                && doc["items"].as_array().is_some_and(|rows| rows.iter().all(|row| {
                    row.get("error").is_none()
                        && matches!(
                            row["result"]["provider_run"]["termination"]["status"].as_str(),
                            Some("complete" | "partial")
                        )
                }))
        });
        if !healthy {
            interactive_reads::clear_replay();
            if let Some(memo) = &frozen_calls { memo.clear(); }
            #[cfg(feature = "flow")]
            if let Some(cache) = &frontier_cache {
                cache.replace(dependency_frontier::empty_cache());
            }
        }
        if result.is_err() {
            SESSION_WORKSPACE.with(|slot| { slot.borrow_mut().take(); });
        }
        if profile_frozen_calls {
            let (solves, hits, retained, refused, refused_reads, refused_outcome) =
                brokk_bifrost_python_analysis::analyzer::python::native_request::take_frozen_call_metrics();
            if dependency_frontier_enabled() {
                let (lock, flight) = brokk_bifrost_python_analysis::analyzer::python::native_request::FrozenCallTargets::take_wait_ns();
                if solves + hits > 0 {
                    eprintln!("[RQG-PROFILE] dependency_memo lock_ns={lock} flight_ns={flight}");
                }
            }
            if solves + hits != 0 {
                eprintln!("[RQG-PROFILE] frozen_python_calls solves={solves} hits={hits} retained={retained} refused={refused} refused_reads={refused_reads} refused_outcome={refused_outcome}");
            }
        }
        drop(request_span);
        let response = match result {
            Ok(document) => {
                json!({"schema":"rqg.graph.session.v1", "id":request_id, "flow_batch":cfg!(feature = "flow"), "local_batch":cfg!(feature = "flow"), "result":document})
            }
            Err(error) => {
                json!({"schema":"rqg.graph.session.v1", "id":request_id, "error":error.to_string()})
            }
        };
        serde_json::to_writer(&mut writer, &response)?;
        writer.write_all(b"\n")?;
        writer.flush()?;
        // Private audits keep the workspace while Python starts its worker pool.
        // Return unused construction pages once, after the first model response.
        #[cfg(all(target_os = "linux", target_env = "gnu"))]
        if trim_after_build && SESSION_WORKSPACE.with(|slot| slot.borrow().is_some()) {
            trim_after_build = false;
            drop(response);
            unsafe extern "C" {
                fn malloc_trim(pad: usize) -> std::ffi::c_int;
            }
            // SAFETY: glibc's thread-safe trim takes a byte count, no pointers.
            unsafe { malloc_trim(0); }
        }
        Ok(reusable)
    };

    // A query owns request-local state. Keep it only across consecutive
    // replay batches on exactly this workspace. Check completion before
    // reading ahead: an idle JSONL peer must not pin a failed request.
    let mut requests = stdin.lock().lines().filter_map(|line| match line {
        Ok(line) if line.trim().is_empty() => None,
        other => Some(other.map(|line| serde_json::from_str::<Value>(&line))),
    }).peekable();
    let replay = |row: &serde_json::Result<Value>| row.as_ref().is_ok_and(|request| {
        request["argv"][0] == "calls-batch"
            && plain_source_session(&repository).unwrap_or(false)
            && request["rqg_partition_reads"]["items"].as_array()
                .is_some_and(|items| items.iter().any(|item| !item.is_null()))
    });
    while let Some(line) = requests.next() {
        let mut request = line?;
        let workspace = (frozen_calls.is_some() && frontier_enabled() && replay(&request))
            .then(|| SESSION_WORKSPACE.with(|slot| {
                slot.borrow().as_ref().filter(|(_, python, _, packs, _, _)| !python && packs.is_none())
                    .map(|(_, _, _, _, workspace, _)| Arc::clone(workspace))
            })).flatten();
        let Some(workspace) = workspace else {
            respond(request)?;
            continue;
        };
        let query = brokk_bifrost_analysis::analyzer::AnalyzerQueryScope::new(workspace.analyzer());
        while respond(request)?
            && query.read_completion().is_ok()
            && query.store_error().is_none()
            && SESSION_WORKSPACE.with(|slot| slot.borrow().as_ref()
                .is_some_and(|entry| Arc::ptr_eq(&entry.4, &workspace)))
            && requests.peek().is_some_and(|row| row.as_ref().is_ok_and(replay))
        {
            request = requests.next().expect("peeked replay request")?;
        }
    }
    SESSION_WORKSPACE.with(|slot| { slot.borrow_mut().take(); });
    Ok(())
}

fn run() -> Result<(), Box<dyn Error>> {
    if env::args_os().nth(1) == Some(OsString::from("session")) {
        return run_session();
    }
    let Some(arguments) = parse_arguments().map_err(io::Error::other)? else {
        return Ok(());
    };
    let pretty = arguments.pretty;
    let document = document_for(arguments)?;
    let stdout = io::stdout();
    let mut output = stdout.lock();
    if pretty {
        serde_json::to_writer_pretty(&mut output, &document)?;
    } else {
        serde_json::to_writer(&mut output, &document)?;
    }
    output.write_all(b"\n")?;
    Ok(())
}

fn main() {
    install_provider_panic_observer();
    if let Err(error) = run() {
        eprintln!("rqg-graph: {error}");
        std::process::exit(1);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn document_for_does_not_reuse_provider_panics_from_a_previous_query() {
        let repository = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("tests")
            .join("fixtures")
            .join("declarations-12lang");
        let previous_query_diagnostics = [
            vec!["previous provider panic".to_owned()],
            vec![
                "first previous provider panic".to_owned(),
                "second previous provider panic".to_owned(),
            ],
        ];

        for stale_diagnostics in previous_query_diagnostics {
            *PROVIDER_PANICS
                .get_or_init(|| Mutex::new(Vec::new()))
                .lock()
                .expect("provider panic diagnostics mutex") = stale_diagnostics;

            let arguments = parse_arguments_from(
                [
                    OsString::from("declarations"),
                    OsString::from("--repo"),
                    repository.clone().into_os_string(),
                ]
                .into_iter(),
            )
            .expect("parse declarations arguments")
            .expect("declarations is a query");
            let document = document_for(arguments).expect("build declarations document");

            assert_eq!(
                document["provider_panics"],
                json!([]),
                "previous request's provider panic diagnostics leaked into this query"
            );
            assert_eq!(document["status"], "complete");
        }

        PROVIDER_PANICS
            .get_or_init(|| Mutex::new(Vec::new()))
            .lock()
            .expect("provider panic diagnostics mutex")
            .clear();
    }
}
