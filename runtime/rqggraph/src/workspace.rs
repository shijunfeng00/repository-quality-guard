use std::error::Error;
use std::path::{Path, PathBuf};
use std::sync::Arc;

use brokk_bifrost_analysis::analyzer::{WorkspaceAnalyzer, store::StoreError};
use brokk_bifrost_analysis::analyzer::packs_document::WorkspacePacksConfig;
use brokk_bifrost_core::analyzer::{config::AnalyzerConfig, project::Project};
use brokk_bifrost_core::gitblob::has_object_database;
use brokk_bifrost_core::retention_budget::RetentionBudget;

/// 由原生配置与目录 owner 解析模型输入；此步骤不创建分析工作区。
pub fn installed_python_model_inputs(
    root: &Path,
) -> Result<(Option<WorkspacePacksConfig>, PathBuf), Box<dyn Error>> {
    installed_python_model_inputs_from(root, root)
}

/// 从冻结源码读取选择文档；安装目录始终由原始仓库持有。
pub fn installed_python_model_inputs_from(
    source_root: &Path,
    catalog_owner: &Path,
) -> Result<(Option<WorkspacePacksConfig>, PathBuf), Box<dyn Error>> {
    use brokk_bifrost_analysis::analyzer::packs_document::load_workspace_packs_config_at;
    use brokk_bifrost_analysis::analyzer::semantic_model::default_semantic_pack_catalog_root;

    let config = load_workspace_packs_config_at(source_root)?;
    let catalog_root = config
        .as_ref()
        .and_then(|config| config.catalog())
        .map(|relative| catalog_owner.join(relative))
        .unwrap_or_else(|| default_semantic_pack_catalog_root(catalog_owner));
    Ok((config, catalog_root))
}

pub fn open_workspace(
    project: Arc<dyn Project>,
    config: AnalyzerConfig,
) -> Result<WorkspaceAnalyzer, StoreError> {
    let budget = RetentionBudget::new(config.retention_budget_bytes());
    let workspace = if has_object_database(project.root()) {
        WorkspaceAnalyzer::build_persisted_with_budget(Arc::clone(&project), config.clone(), &budget)?
    } else {
        WorkspaceAnalyzer::build_ephemeral_footgun_with_budget(
            Arc::clone(&project),
            config.clone(),
            &budget,
        )?
    };
    activate_installed_python_models(&workspace, &config, project.root())
        .map_err(|error| StoreError::new(format!("Python model activation failed: {error}")))?;
    Ok(workspace)
}

/// 复用 Bifrost 已安装模型激活；所有 Graph 入口共享同一模型选择和运行时校验。
///
/// 仅使用已存在的 catalog，不安装 pack、不执行外部解释器。
/// catalog 按原生 owner 的 ReadWrite 合同登记激活状态和 lease。
/// Session 每次请求再次进入此 owner，由 Bifrost 校验 catalog 及运行时输入身份。
pub fn activate_installed_python_models(
    workspace: &WorkspaceAnalyzer,
    analyzer_config: &AnalyzerConfig,
    root: &Path,
) -> Result<(), Box<dyn Error>> {
    activate_installed_python_models_from(workspace, analyzer_config, root, root)
}

/// 保持冻结源码的模型选择与原始仓库的安装资产归属独立。
pub fn activate_installed_python_models_from(
    workspace: &WorkspaceAnalyzer,
    analyzer_config: &AnalyzerConfig,
    source_root: &Path,
    catalog_owner: &Path,
) -> Result<(), Box<dyn Error>> {
    use brokk_bifrost_analysis::analyzer::packs_document::{
        WorkspaceActivationSources,
        activate_selected_installed_workspace_semantic_sources_in_catalog,
    };
    use brokk_bifrost_analysis::analyzer::semantic_model::{
        CatalogOpenMode, CatalogOptions, SemanticPackCatalog,
        SemanticModelRuntimeOutcome,
    };
    use brokk_bifrost_analysis::analyzer::workspace::DependencyPackEcosystem;
    use brokk_bifrost_core::cancellation::CancellationToken;

    if !workspace
        .analyzer()
        .project()
        .analyzer_languages()
        .contains(&brokk_bifrost_core::analyzer::Language::Python)
    {
        return Ok(());
    }
    let was_published = workspace
        .analyzer()
        .active_semantic_model_snapshot()
        .is_some_and(|snapshot| {
            snapshot.python_runtime().is_some()
                || snapshot
                    .active_models()
                    .shards()
                    .iter()
                    .any(|shard| shard.manifest.language == "python")
        });
    let (config, catalog_root) =
        match installed_python_model_inputs_from(source_root, catalog_owner) {
            Ok(inputs) => inputs,
            Err(error) => {
                workspace.invalidate_dependency_pack_state(&[DependencyPackEcosystem::Python]);
                return Err(error);
            }
        };
    if !catalog_root.is_dir() {
        workspace.invalidate_dependency_pack_state(&[DependencyPackEcosystem::Python]);
        if was_published {
            return Err("Python semantic catalog disappeared after activation; reopen workspace".into());
        }
        return Ok(());
    }
    let catalog = match SemanticPackCatalog::open(
        &catalog_root,
        CatalogOpenMode::ReadWrite,
        CatalogOptions::default(),
    ) {
        Ok(catalog) => catalog,
        Err(error) => {
            workspace.invalidate_dependency_pack_state(&[DependencyPackEcosystem::Python]);
            return Err(error.into());
        }
    };
    let activation = activate_selected_installed_workspace_semantic_sources_in_catalog(
        workspace,
        analyzer_config,
        &catalog,
        WorkspaceActivationSources {
            catalog_root: catalog_owner,
            workspace_model_root: None,
            config: config.as_ref(),
            intrinsic_shipped_models: false,
        },
        &[],
        &CancellationToken::default(),
        &[DependencyPackEcosystem::Python],
    );
    // 原生安装激活在没有可发布输入时会保留旧 overlay；查询入口必须
    // 显式撤销该语言旧证据，不能把 catalog 删除/空选择当成旧模型仍有效。
    match activation {
        Ok(Some(installed)) => match installed.activation.outcome.runtime {
            // Ready 是模型 overlay 的发布结果，不要求 python_runtime provider。
            // 合法 GenericModel/stdlib 声明能力在没有运行时证明时仍然保留。
            Some(SemanticModelRuntimeOutcome::Ready { .. }) => Ok(()),
            None => {
                workspace.invalidate_dependency_pack_state(&[DependencyPackEcosystem::Python]);
                if was_published {
                    Err("Python semantic activation no longer publishes a model context; reopen workspace".into())
                } else {
                    Ok(())
                }
            }
            Some(outcome) => {
                workspace.invalidate_dependency_pack_state(&[DependencyPackEcosystem::Python]);
                Err(format!("Python semantic activation is incomplete: {outcome:?}").into())
            }
        },
        Ok(None) => {
            workspace.invalidate_dependency_pack_state(&[DependencyPackEcosystem::Python]);
            if was_published {
                Err("Python semantic activation selection disappeared; reopen workspace".into())
            } else {
                Ok(())
            }
        }
        Err(error) => {
            workspace.invalidate_dependency_pack_state(&[DependencyPackEcosystem::Python]);
            Err(error.into())
        }
    }
}
