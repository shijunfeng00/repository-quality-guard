use std::error::Error;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::path::{Component, Path, PathBuf};
use std::sync::Arc;

use brokk_bifrost_analysis::analyzer::usages::MemberFamilyAnswer;
use brokk_bifrost_core::analyzer::capabilities::HierarchyAnswer;
use brokk_bifrost_core::analyzer::project::Project;
use brokk_bifrost_core::cancellation::CancellationToken;
use rqg_graph::provenance::{ProviderRun, QueryBudget, QueryTermination};
use rqg_graph::{AnalyzerConfig, FactsAdapter, FilesystemProject};
use serde_json::{Value, json};

use crate::open_workspace_with_progress;

#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) enum Direction {
    Ancestors,
    Descendants,
    MemberFamily,
}

impl Direction {
    pub(crate) fn parse(value: &str) -> Result<Self, String> {
        match value {
            "ancestors" => Ok(Self::Ancestors),
            "descendants" => Ok(Self::Descendants),
            "member-family" => Ok(Self::MemberFamily),
            other => Err(format!(
                "unsupported inheritance direction: {other} (expected ancestors, descendants or member-family)"
            )),
        }
    }

    fn label(self) -> &'static str {
        match self {
            Self::Ancestors => "ancestors",
            Self::Descendants => "descendants",
            Self::MemberFamily => "member_family",
        }
    }
}

pub(crate) struct Arguments {
    pub repository: PathBuf,
    pub direction: Direction,
    pub target_fqn: Option<String>,
    pub target_id: Option<String>,
    pub file: Option<PathBuf>,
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
            "--file must be a non-empty workspace-relative path: {}",
            path.display()
        )
        .into());
    }
    Ok(())
}

fn resolve_targets(
    adapter: &FactsAdapter<'_>,
    analyzer: &dyn brokk_bifrost_analysis::analyzer::IAnalyzer,
    files: &std::collections::BTreeSet<brokk_bifrost_core::analyzer::ProjectFile>,
    arguments: &Arguments,
) -> Result<Vec<brokk_bifrost_core::analyzer::CodeUnit>, Box<dyn Error>> {
    if let Some(target_id) = arguments.target_id.as_deref() {
        let file_path = arguments
            .file
            .as_deref()
            .ok_or("--target-id requires --file with the declaration's relative source path")?;
        validate_relative_path(file_path)?;
        let file = files
            .iter()
            .find(|file| file.rel_path() == file_path)
            .ok_or_else(|| {
                format!(
                    "source file not found in workspace: {}",
                    file_path.display()
                )
            })?;
        let targets = adapter
            .declarations(file)
            .into_iter()
            .filter(|unit| unit.declaration_id().to_string() == target_id)
            .collect::<Vec<_>>();
        if targets.len() != 1 {
            return Err(format!(
                "declaration ID must resolve to exactly one declaration in {} (found {})",
                file_path.display(),
                targets.len()
            )
            .into());
        }
        return Ok(targets);
    }

    let target_fqn = arguments
        .target_fqn
        .as_deref()
        .ok_or("inheritance requires --target-id or --target-fqn")?;
    if target_fqn.trim().is_empty() {
        return Err("--target-fqn must not be empty".into());
    }
    if let Some(file_path) = arguments.file.as_deref() {
        validate_relative_path(file_path)?;
    }

    let mut targets = analyzer.get_definitions(target_fqn);
    if let Some(file_path) = arguments.file.as_deref() {
        targets.retain(|unit| unit.source().rel_path() == file_path);
    }
    targets.sort_by(|left, right| {
        left.source()
            .rel_path()
            .cmp(right.source().rel_path())
            .then_with(|| left.declaration_id().cmp(&right.declaration_id()))
    });
    targets.dedup_by(|left, right| left.declaration_id() == right.declaration_id());
    if targets.is_empty() {
        return Err(
            format!("no exact Bifrost declaration found for qualified name: {target_fqn}").into(),
        );
    }
    Ok(targets)
}

fn hierarchy_answer_record(
    answer: HierarchyAnswer,
    analyzer: &dyn brokk_bifrost_analysis::analyzer::IAnalyzer,
) -> Value {
    let mut edges = answer.edges;
    edges.sort_by_key(|unit| unit.declaration_id());
    edges.dedup_by(|left, right| left.declaration_id() == right.declaration_id());

    let mut ambiguous = answer.ambiguous;
    for group in &mut ambiguous {
        group.sort_by_key(|unit| unit.declaration_id());
        group.dedup_by(|left, right| left.declaration_id() == right.declaration_id());
    }
    ambiguous.sort_by(|left, right| {
        left.first()
            .map(|unit| unit.declaration_id())
            .cmp(&right.first().map(|unit| unit.declaration_id()))
    });

    let open = answer
        .open
        .iter()
        .map(|reason| {
            json!({
                "reason": reason.as_str(),
                "description": reason.description(),
            })
        })
        .collect::<Vec<_>>();
    let status = if ambiguous.is_empty() && open.is_empty() {
        "complete"
    } else {
        "partial"
    };
    json!({
        "status": status,
        "complete": status == "complete",
        "edges": edges.iter().map(|unit| crate::declaration_record(unit, analyzer)).collect::<Vec<_>>(),
        "ambiguous": ambiguous.iter().map(|group| {
            group.iter().map(|unit| crate::declaration_record(unit, analyzer)).collect::<Vec<_>>()
        }).collect::<Vec<_>>(),
        "open": open,
    })
}

fn member_family_outcome(answer: &MemberFamilyAnswer) -> &'static str {
    answer.outcome.label()
}

fn member_family_record(
    answer: MemberFamilyAnswer,
    analyzer: &dyn brokk_bifrost_analysis::analyzer::IAnalyzer,
) -> Value {
    let edges = answer
        .edges
        .iter()
        .map(|edge| {
            json!({
                "target": crate::declaration_record(&edge.target, analyzer),
                "owner": crate::declaration_record(&edge.owner, analyzer),
                "relation": edge.relation.label(),
                "depth": edge.depth,
                "structurally_unique": edge.structurally_unique,
            })
        })
        .collect::<Vec<_>>();
    let roots = answer
        .roots
        .iter()
        .map(|unit| crate::declaration_record(unit, analyzer))
        .collect::<Vec<_>>();
    let status = match answer.outcome {
        brokk_bifrost_core::analyzer::structural::resolution::MemberFamilyOutcome::Proven
        | brokk_bifrost_core::analyzer::structural::resolution::MemberFamilyOutcome::NoFamily => {
            "complete"
        }
        brokk_bifrost_core::analyzer::structural::resolution::MemberFamilyOutcome::Incomplete => {
            "partial"
        }
        brokk_bifrost_core::analyzer::structural::resolution::MemberFamilyOutcome::Unsupported => {
            "unsupported"
        }
    };
    json!({
        "status": status,
        "capability": answer.capability.label(),
        "outcome": member_family_outcome(&answer),
        "reason": answer.reason.map(|reason| reason.label()),
        "ancestors": {
            "outcome": answer.ancestors.outcome.label(),
            "reason": answer.ancestors.reason.map(|reason| reason.label()),
        },
        "descendants": {
            "outcome": answer.descendants.outcome.label(),
            "reason": answer.descendants.reason.map(|reason| reason.label()),
        },
        "unread_ancestors": answer.unread_ancestors,
        "edges": edges,
        "roots": roots,
    })
}

enum QueryAnswer {
    Hierarchy(Option<HierarchyAnswer>),
    MemberFamily(Option<MemberFamilyAnswer>),
    ProviderPanic,
}

pub(crate) fn document(arguments: Arguments) -> Result<Value, Box<dyn Error>> {
    if let Some(file) = arguments.file.as_deref() {
        validate_relative_path(file)?;
    }

    let project = FilesystemProject::new(arguments.repository.clone())?;
    let (files, omissions) = project.all_files_with_omissions()?;
    let store = crate::query_store(project.root());
    let project: Arc<dyn Project> = Arc::new(project);
    let workspace = open_workspace_with_progress(Arc::clone(&project), AnalyzerConfig::default())?;
    let analyzer = workspace.analyzer();
    let adapter = FactsAdapter::new(analyzer);
    let targets = resolve_targets(&adapter, analyzer, &files, &arguments)?;
    let source_snapshot = crate::source_snapshot_for_query(project.as_ref())?;
    let cancellation = CancellationToken::default();

    let mut answers = Vec::with_capacity(targets.len());
    for target in &targets {
        let answer = catch_unwind(AssertUnwindSafe(|| match arguments.direction {
            Direction::Ancestors => QueryAnswer::Hierarchy(adapter.direct_ancestors(target)),
            Direction::Descendants => QueryAnswer::Hierarchy(adapter.direct_descendants(target)),
            Direction::MemberFamily => {
                QueryAnswer::MemberFamily(adapter.member_family(target, Some(&cancellation)))
            }
        }));
        answers.push(match answer {
            Ok(answer) => answer,
            Err(_) => QueryAnswer::ProviderPanic,
        });
    }
    let provider_panics = crate::provider_panic_diagnostics();
    let unsupported_files = files
        .iter()
        .filter(|file| !analyzer.is_analyzed(file))
        .count();
    let workspace_has_gaps = !omissions.is_empty()
        || unsupported_files > 0
        || files.iter().any(|file| {
            analyzer.is_analyzed(file) && adapter.parse_completeness(file).label() == "partial"
        });

    let mut target_rows = Vec::with_capacity(targets.len());
    let mut complete_targets = 0usize;
    let mut partial_targets = 0usize;
    let mut unsupported_targets = 0usize;
    let mut edge_count = 0usize;
    let mut ambiguous_count = 0usize;
    let mut open_count = 0usize;
    let mut panic_count = 0usize;

    for (target, answer) in targets.iter().zip(answers) {
        let target_record = crate::declaration_record(target, analyzer);
        let (status, result) = match answer {
            QueryAnswer::Hierarchy(Some(answer)) => {
                let result = hierarchy_answer_record(answer, analyzer);
                edge_count += result["edges"].as_array().map_or(0, Vec::len);
                ambiguous_count += result["ambiguous"].as_array().map_or(0, Vec::len);
                open_count += result["open"].as_array().map_or(0, Vec::len);
                let status = match result["status"].as_str() {
                    Some("complete") => "complete",
                    Some("unsupported") => "unsupported",
                    _ => "partial",
                };
                (status, result)
            }
            QueryAnswer::Hierarchy(None) => (
                "unsupported",
                json!({
                    "status": "unsupported",
                    "reason": "Bifrost has no type-hierarchy provider for this declaration",
                }),
            ),
            QueryAnswer::MemberFamily(Some(answer)) => {
                let result = member_family_record(answer, analyzer);
                edge_count += result["edges"].as_array().map_or(0, Vec::len);
                open_count += usize::from(result["status"] == "partial");
                let status = match result["status"].as_str() {
                    Some("complete") => "complete",
                    Some("unsupported") => "unsupported",
                    _ => "partial",
                };
                (status, result)
            }
            QueryAnswer::MemberFamily(None) => (
                "unsupported",
                json!({
                    "status": "unsupported",
                    "reason": "Bifrost has no member-family provider for this declaration language",
                }),
            ),
            QueryAnswer::ProviderPanic => {
                panic_count += 1;
                (
                    "partial",
                    json!({
                        "status": "partial",
                        "reason": "Bifrost hierarchy provider panicked; no relation result is claimed",
                    }),
                )
            }
        };
        match status {
            "complete" => complete_targets += 1,
            "unsupported" => unsupported_targets += 1,
            _ => partial_targets += 1,
        }
        target_rows.push(json!({
            "target": target_record,
            "status": status,
            "result": result,
        }));
    }

    let all_unsupported = unsupported_targets == targets.len();
    let has_incomplete = partial_targets > 0 || unsupported_targets > 0 || panic_count > 0;
    let status = if all_unsupported {
        "unsupported"
    } else if has_incomplete || workspace_has_gaps || !provider_panics.is_empty() {
        "partial"
    } else {
        "complete"
    };
    let termination = match status {
        "complete" => QueryTermination::Complete,
        "unsupported" => QueryTermination::Partial("provider_unsupported".to_owned()),
        _ => QueryTermination::Partial("hierarchy_or_workspace_coverage_incomplete".to_owned()),
    };
    let query_scope = format!(
        "inheritance:{}:{}",
        arguments.direction.label(),
        targets
            .iter()
            .map(|target| target.declaration_id().to_string())
            .collect::<Vec<_>>()
            .join(",")
    );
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
    let omission_rows = omissions
        .iter()
        .map(|omission| {
            json!({
                "path": omission.path.to_string_lossy(),
                "reason": format!("{:?}", omission.reason),
            })
        })
        .collect::<Vec<_>>();
    let source_snapshot_record = json!({
        "sha256": source_snapshot.sha256,
        "root_kind": source_snapshot.root_kind,
        "git_head": source_snapshot.git_head,
        "git_tree": source_snapshot.git_tree,
        "analysis_generation": source_snapshot.analysis_generation,
        "files": source_snapshot.files.len(),
        "coverage": source_snapshot.coverage,
    });

    Ok(json!({
        "schema": "rqg.graph.inheritance.v1",
        "provider": "bifrost-native-type-hierarchy-and-member-family",
        "provider_version": rqg_graph::provenance::BIFROST_VERSION,
        "provider_commit": rqg_graph::provenance::BIFROST_COMMIT,
        "status": status,
        "direction": arguments.direction.label(),
        "targets": target_rows,
        "workspace": {
            "files_total": files.len(),
            "files_omitted": omission_rows.len(),
            "files_unsupported": unsupported_files,
            "has_coverage_gaps": workspace_has_gaps,
            "provider_panics": provider_panics.len(),
        },
        "query": {
            "targets_queried": targets.len(),
            "targets_complete": complete_targets,
            "targets_partial": partial_targets,
            "targets_unsupported": unsupported_targets,
            "edges": edge_count,
            "ambiguous_groups": ambiguous_count,
            "open_reasons": open_count,
        },
        "provider_run": provider_run,
        "source_snapshot": source_snapshot_record,
        "provider_panics": provider_panics,
        "omissions": omission_rows,
    }))
}
