//! 一次文件查询交付完整协程构造、使用和 Task 证据，保留原生开放域。

use std::cell::RefCell;
use std::error::Error;
use std::sync::{Arc, Weak};

use brokk_bifrost_core::analyzer::project::Project;
use rqg_graph::provenance::{ProviderRun, QueryBudget, QueryTermination};
use rqg_graph::{AnalyzerConfig, FilesystemProject, WorkspaceAnalyzer};
use serde_json::{Value, json};

use crate::flow_state_cli::{Arguments, validate_relative_path};
use crate::native_semantics_cli::{AsyncUsageSessionMemo, async_usage_projection};
use crate::{open_workspace_with_language_scope, provider_panic_diagnostics, source_snapshot_for_query};

thread_local! {
    static AUDIT_MEMO: RefCell<Option<(Weak<WorkspaceAnalyzer>, AsyncUsageSessionMemo)>> =
        const { RefCell::new(None) };
}

/// 与普通文件查询共用范围参数；所有异步派生在同一次 provider 回执内完成。
pub(crate) fn document(arguments: Arguments) -> Result<Value, Box<dyn Error>> {
    validate_relative_path(&arguments.file)?;
    let project = FilesystemProject::new(arguments.repository)?;
    let snapshot = source_snapshot_for_query(&project)?;
    let (files, omissions) = project.all_files_with_omissions()?;
    let file = files.iter().find(|file| file.rel_path() == arguments.file.as_path())
        .ok_or_else(|| format!("source file not found in workspace: {}", arguments.file.display()))?;
    if arguments.python_only && file.language() != brokk_bifrost_core::analyzer::Language::Python {
        return Err("Python analysis scope requires a Python source file".into());
    }
    let store = crate::query_store(project.root());
    let project: Arc<dyn Project> = Arc::new(project);
    let workspace = {
        let _profile = brokk_bifrost_core::profiling::scope("rqg.async_usage.workspace");
        open_workspace_with_language_scope(
            Arc::clone(&project), AnalyzerConfig::default(), arguments.python_only,
        )?
    };
    let native = {
        let _profile = brokk_bifrost_core::profiling::scope("rqg.async_usage.semantic_projection");
        if crate::SESSION_ACTIVE.with(|active| active.get()) {
            AUDIT_MEMO.with(|slot| {
                let mut slot = slot.borrow_mut();
                let owner = Arc::downgrade(&workspace);
                if slot.as_ref().is_some_and(|(previous, _)| !previous.ptr_eq(&owner)) {
                    *slot = None;
                }
                let (_, memo) = slot.get_or_insert_with(|| (owner, AsyncUsageSessionMemo::default()));
                async_usage_projection(&workspace, file, &snapshot, Some(memo))
            })
        } else {
            async_usage_projection(&workspace, file, &snapshot, None)
        }
    };
    // 回执必须晚于所有子查询，不能让内部捕获的 panic 留下 complete。
    let provider_panics = provider_panic_diagnostics();
    let failure = crate::native_semantics_cli::query_failure(&native);
    let termination = if !provider_panics.is_empty() {
        QueryTermination::Failed("native_async_usage_provider_panicked".to_owned())
    } else if let Some(failure) = failure {
        failure
    } else if !omissions.is_empty() || native["outcome"] != "complete"
        || native["open_calls"].as_array().is_some_and(|rows| !rows.is_empty())
        || native["procedures"].as_array().is_some_and(|procedures| procedures.iter().any(|procedure| {
            procedure["deferred_task_activations"]["open_reasons"].as_array()
                .is_some_and(|reasons| !reasons.is_empty())
        }))
    {
        QueryTermination::Partial("async_usage_evidence_open".to_owned())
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
    let mut diagnostics = provider_panics.clone();
    if let Some(message) = native["diagnostic"].as_str() {
        diagnostics.push(message.to_owned());
    }
    let scope = format!("async-usage:file:{}{}", arguments.file.display(),
        if arguments.python_only { ":language:python" } else { "" });
    let provider_run = ProviderRun::capture(
        project.as_ref(), &AnalyzerConfig::default(), store, scope, QueryBudget::default(),
        termination, None, None,
    ).with_semantic_models(&workspace);
    Ok(json!({
        "schema":"rqg.graph.async-usage.v1", "provider":"bifrost-native-async-usage",
        "provider_version":rqg_graph::provenance::BIFROST_VERSION,
        "provider_commit":rqg_graph::provenance::BIFROST_COMMIT,
        "status":status, "file":arguments.file.to_string_lossy(),
        "workspace":{"files_total":files.len(), "files_queried":1, "coverage_scope":"selected_file"},
        "native_semantics":native, "diagnostics":diagnostics, "provider_panics":provider_panics,
        "omissions":omissions.iter().map(|omission| json!({
            "path":omission.path.to_string_lossy(), "reason":format!("{:?}", omission.reason),
        })).collect::<Vec<_>>(),
        "source_snapshot":{
            "sha256":snapshot.sha256, "root_kind":snapshot.root_kind, "git_head":snapshot.git_head,
            "git_tree":snapshot.git_tree, "analysis_generation":snapshot.analysis_generation,
            "files":snapshot.files.len(), "coverage":snapshot.coverage,
        },
        "provider_run":provider_run,
    }))
}
