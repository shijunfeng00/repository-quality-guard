use std::collections::BTreeSet;
use std::fs;
use std::path::PathBuf;
use std::process::Command;
use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{SystemTime, UNIX_EPOCH};

use rqg_graph::{
    AnalyzerConfig, FactsAdapter, FilesystemProject, Project, SearchSymbolsParams,
    WorkspaceAnalyzer, open_workspace, search_symbols,
};

const RUST_SOURCE: &str = "pub fn rust_leaf() -> i32 { 1 }\n";
const TYPESCRIPT_SOURCE: &str = "export function ts_leaf() { return 1; }\n";

struct TemporaryWorkspace(PathBuf);

impl TemporaryWorkspace {
    fn new() -> Self {
        static NEXT_ID: AtomicU64 = AtomicU64::new(0);
        let nonce = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .expect("system clock is after Unix epoch")
            .as_nanos();
        let root = std::env::temp_dir().join(format!(
            "rqg-store-runtime-{}-{nonce}-{}",
            std::process::id(),
            NEXT_ID.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&root).expect("create isolated fixture directory");
        Self(root)
    }

    fn multilang() -> Self {
        let fixture = Self::new();
        fs::create_dir(fixture.0.join("src")).expect("create Rust source directory");
        fs::write(fixture.0.join("src/lib.rs"), RUST_SOURCE).expect("write Rust fixture");
        fs::write(fixture.0.join("leaf.ts"), TYPESCRIPT_SOURCE).expect("write TypeScript fixture");
        fixture
    }

    fn git(&self, args: &[&str]) {
        let output = Command::new("git")
            .current_dir(&self.0)
            .args(args)
            .output()
            .expect("run Git for persisted fixture");
        assert!(
            output.status.success(),
            "git {args:?} failed: {}",
            String::from_utf8_lossy(&output.stderr)
        );
    }

    fn persist(&self) {
        self.git(&["init", "--quiet"]);
        self.git(&["add", "--", "."]);
        self.git(&[
            "-c",
            "user.name=RQG Test",
            "-c",
            "user.email=rqg-test@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.hooksPath=.git/hooks",
            "commit",
            "--quiet",
            "-m",
            "multilingual fixture",
        ]);
    }

    fn open(&self) -> WorkspaceAnalyzer {
        let project: Arc<dyn Project> = Arc::new(
            FilesystemProject::new(&self.0).expect("open multilingual filesystem fixture"),
        );
        open_workspace(project, AnalyzerConfig::default()).expect("build native workspace")
    }
}

impl Drop for TemporaryWorkspace {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

type SymbolSnapshot = BTreeSet<(String, String, String)>;

/// @brief 同时读取两种语言的原生声明和生产 Tools 搜索结果。
fn symbol_snapshot(workspace: &WorkspaceAnalyzer, rust_name: &str) -> SymbolSnapshot {
    let analyzer = workspace.analyzer();
    let files = analyzer.project().all_files().expect("list fixture files");
    let facts = FactsAdapter::new(analyzer);
    for (path, name) in [("src/lib.rs", rust_name), ("leaf.ts", "ts_leaf")] {
        let file = files
            .iter()
            .find(|file| file.rel_path() == std::path::Path::new(path))
            .unwrap_or_else(|| panic!("missing fixture file {path}"));
        assert!(
            facts
                .declarations(file)
                .iter()
                .any(|unit| unit.identifier() == name),
            "missing native declaration {name} in {path}"
        );
    }

    let result = search_symbols(
        analyzer,
        SearchSymbolsParams {
            patterns: vec![
                "rust_leaf".into(),
                "rust_replacement".into(),
                "ts_leaf".into(),
            ],
            include_tests: true,
            limit: 20,
        },
    );
    assert!(!result.truncated, "small fixture search was truncated");
    assert!(result.invalid_patterns.is_empty());
    let snapshot: SymbolSnapshot = result
        .files
        .iter()
        .flat_map(|file| {
            file.functions.iter().map(move |hit| {
                assert!(
                    !hit.declaration_id.is_empty(),
                    "search omitted declaration identity"
                );
                assert!(hit.range.end_byte > hit.range.start_byte);
                (
                    file.path.clone(),
                    hit.symbol.clone(),
                    hit.declaration_id.clone(),
                )
            })
        })
        .collect();
    for (path, name) in [("src/lib.rs", rust_name), ("leaf.ts", "ts_leaf")] {
        assert!(
            snapshot
                .iter()
                .any(|(found_path, symbol, _)| { found_path == path && symbol.ends_with(name) }),
            "Tools search omitted {name} in {path}: {snapshot:?}"
        );
    }
    snapshot
}

#[test]
fn multilang_ephemeral_workspace_has_a_store_without_persistent_identity() {
    let fixture = TemporaryWorkspace::multilang();
    let workspace = fixture.open();
    assert!(workspace.persisted_store_path().is_none());
    // 临时工作区仍使用可共享的临时 Store；缺少的是跨构建持久化身份。
    assert!(workspace.store().is_some());
    let _ = symbol_snapshot(&workspace, "rust_leaf");
}

#[test]
fn multilang_persisted_workspace_preserves_lifecycle_consistency_after_reopen_and_edit() {
    let fixture = TemporaryWorkspace::multilang();
    fixture.persist();
    let (store_path, original) = {
        let workspace = fixture.open();
        assert!(workspace.store().is_some());
        let path = workspace
            .persisted_store_path()
            .expect("persisted Store path");
        assert!(path.is_file(), "persistent database was not created");
        (path, symbol_snapshot(&workspace, "rust_leaf"))
    };
    {
        let workspace = fixture.open();
        assert_eq!(workspace.persisted_store_path().as_ref(), Some(&store_path));
        assert_eq!(symbol_snapshot(&workspace, "rust_leaf"), original);
    }

    fs::write(
        fixture.0.join("src/lib.rs"),
        "pub fn rust_replacement() -> i32 { 2 }\n",
    )
    .expect("edit tracked Rust source");
    let workspace = fixture.open();
    let edited = symbol_snapshot(&workspace, "rust_replacement");
    assert!(
        !edited
            .iter()
            .any(|(_, symbol, _)| symbol.ends_with("rust_leaf")),
        "Store search retained the removed declaration"
    );
    let typescript = |snapshot: &SymbolSnapshot| {
        snapshot
            .iter()
            .filter(|(path, _, _)| path == "leaf.ts")
            .cloned()
            .collect::<SymbolSnapshot>()
    };
    assert_eq!(
        typescript(&edited),
        typescript(&original),
        "editing Rust changed the untouched TypeScript declarations"
    );
}

#[cfg(feature = "flow")]
mod flow {
    use super::*;
    use brokk_bifrost_analysis::analyzer::Language;
    use brokk_bifrost_analysis::analyzer::semantic::{
        CancellationToken, IcfgProvider, SemanticBudget, SemanticRequest, type_flow_adapter,
    };
    use brokk_bifrost_flow::{
        FlowWorkspaceState,
        dataflow::{
            SemanticProcedureSummary, SolverWork, SummaryIncompleteReason, SummaryPublicationError,
        },
        type_flow::{FieldSlotIndex, FieldSlotIndexAcquisitionKind, FieldSlotIndexMissReason},
        typestate::ProductionTypestateSolveError,
    };

    /// @brief 用真实 TypeScript 语义和 ICFG 生成摘要，不伪造完整性证明。
    fn project_leaf(
        workspace: &WorkspaceAnalyzer,
        flow: &FlowWorkspaceState,
    ) -> SemanticProcedureSummary {
        let files = workspace
            .analyzer()
            .project()
            .all_files()
            .expect("list semantic files");
        let file = files
            .iter()
            .find(|file| file.rel_path() == std::path::Path::new("leaf.ts"))
            .expect("find TypeScript semantic fixture");
        let cancellation = CancellationToken::default();
        let mut budget = SemanticBudget::default();
        let materialized = workspace
            .materialize_program_semantics(
                file,
                &mut SemanticRequest::new(&mut budget, &cancellation),
            )
            .expect("materialize native TypeScript semantics");
        let artifact = materialized
            .available_value()
            .expect("available semantic artifact");
        let procedure = artifact
            .procedures()
            .iter()
            .find(|procedure| {
                procedure
                    .locator()
                    .declaration()
                    .segments()
                    .last()
                    .and_then(|segment| segment.name())
                    == Some("ts_leaf")
            })
            .expect("find leaf semantic procedure");
        let handle = artifact
            .procedure_handle(procedure.id())
            .expect("leaf procedure handle");
        let summaries = brokk_bifrost_flow::typestate::project_production_semantic_summaries(
            std::slice::from_ref(&handle),
            &workspace.icfg_provider(),
            &mut SemanticRequest::new(&mut budget, &cancellation),
        )
        .expect("project actual Flow summaries");
        assert_eq!(
            summaries.len(),
            1,
            "leaf fixture has one reachable procedure"
        );
        let summary = summaries
            .summary_for(&handle)
            .expect("summary belongs to leaf")
            .clone();
        let repository = flow.typestate_summaries(workspace);
        let publication = repository.publish_semantic_set(&summaries);
        assert!(!summary.completeness().is_complete());
        assert_eq!(
            summary.completeness().reasons(),
            &[SummaryIncompleteReason::SemanticGap(
                "value transfers are not projected".into()
            ),]
        );
        assert!(
            matches!(
                publication,
                Err(ProductionTypestateSolveError::SemanticPublication(
                    SummaryPublicationError::IncompleteSummary
                ))
            ),
            "native partial summary must be refused as IncompleteSummary: {publication:?}"
        );
        assert!(!repository.contains_semantic_set(&summaries));
        assert!(
            flow.semantic_summaries(workspace)
                .get(summary.key())
                .is_none()
        );
        summary
    }

    #[test]
    fn flow_preserves_partial_summary_refusal_across_reopen_and_edit() {
        let fixture = TemporaryWorkspace::multilang();
        fixture.persist();
        let flow = FlowWorkspaceState::new();
        let original = {
            let workspace = fixture.open();
            project_leaf(&workspace, &flow)
        };
        {
            let workspace = fixture.open();
            let reopened = project_leaf(&workspace, &flow);
            assert_eq!(
                reopened.key(),
                original.key(),
                "unchanged source identity changed"
            );
            assert_eq!(reopened.completeness(), original.completeness());
        }
        fs::write(
            fixture.0.join("leaf.ts"),
            "export function ts_leaf() { return 2; }\n",
        )
        .expect("edit TypeScript semantic body");
        let workspace = fixture.open();
        let edited = project_leaf(&workspace, &flow);
        assert_ne!(
            edited.key(),
            original.key(),
            "edited semantics reused stale summary identity"
        );
    }

    /// @brief 验证 Flow 自有缓存的内存复用，以及全新状态从原生 Store 读取。
    #[test]
    fn field_slots_use_flow_memory_cache_then_persistent_store_after_reopen() {
        let fixture = TemporaryWorkspace::new();
        fs::write(
            fixture.0.join("app.py"),
            concat!(
                "class Stored:\n",
                "    pass\n",
                "\n",
                "class Box:\n",
                "    def update(self):\n",
                "        self.value = Stored()\n",
                "        return self.value\n",
            ),
        )
        .expect("write native Python field-slot fixture");
        fixture.persist();
        let cancellation = CancellationToken::default();
        let adapter = type_flow_adapter(Language::Python).expect("Python type-flow adapter");
        let acquire = |workspace: &WorkspaceAnalyzer, flow: &FlowWorkspaceState| {
            let mut budget = SemanticBudget::default();
            let partition = flow.type_flow_summaries().select(
                workspace,
                SolverWork::default_limits(),
                budget.limits(),
            );
            FieldSlotIndex::acquire(
                workspace,
                adapter,
                workspace.icfg_provider().behavior_identity(),
                None,
                &partition.field_slot_indexes(),
                flow.value_flow_cache(),
                &mut budget,
                &cancellation,
            )
            .expect("acquire native field-slot index")
        };
        let (slots, digest) = {
            let workspace = fixture.open();
            assert!(workspace.persisted_store_path().is_some());
            let flow = FlowWorkspaceState::new();
            let cold = acquire(&workspace, &flow);
            assert_eq!(cold.kind, FieldSlotIndexAcquisitionKind::Built);
            assert_eq!(cold.miss_reason, Some(FieldSlotIndexMissReason::KeyMiss));
            assert!(
                cold.published,
                "cold complete field slots were not persisted"
            );
            assert!(!cold.index.slots().is_empty());
            let warm = acquire(&workspace, &flow);
            assert_eq!(warm.kind, FieldSlotIndexAcquisitionKind::MemoryHit);
            assert_eq!(warm.miss_reason, None);
            assert!(!warm.published);
            assert!(Arc::ptr_eq(&cold.index, &warm.index));
            (cold.index.slots().to_vec(), cold.index.digest())
        };
        // @brief 旧工作区、Flow 状态和索引均已释放，命中必须来自持久化 Store。
        let workspace = fixture.open();
        let flow = FlowWorkspaceState::new();
        let reopened = acquire(&workspace, &flow);
        assert_eq!(reopened.kind, FieldSlotIndexAcquisitionKind::PersistentHit);
        assert_eq!(reopened.miss_reason, None);
        assert!(!reopened.published);
        assert_eq!(reopened.index.slots(), slots.as_slice());
        assert_eq!(reopened.index.digest(), digest);
    }
}

#[test]
fn javascript_async_body_completion_does_not_match_ordinary_call_exits() {
    use brokk_bifrost_analysis::analyzer::semantic::{
        CancellationToken, IcfgBoundaryKind, IcfgEdgeKind, IcfgProvider, IcfgSnapshotLimits,
        SemanticBudget, SemanticRequest,
    };

    for extension in ["js", "ts"] {
        let fixture = TemporaryWorkspace::new();
        let path = format!("probe.{extension}");
        fs::write(
            fixture.0.join(&path),
            r#"
async function asynchronous(value) {
    if (value === 0) throw value;
    return value;
}
function synchronous(value) {
    if (value === 0) throw value;
    return value;
}
export function promise_call(value) { return asynchronous(value); }
export function ordinary_call(value) { return synchronous(value); }
"#,
        )
        .expect("write async and synchronous controls");
        let workspace = fixture.open();
        let file = workspace
            .analyzer()
            .project()
            .all_files()
            .expect("list native input")
            .into_iter()
            .find(|file| file.rel_path() == std::path::Path::new(&path))
            .expect("source file");
        let cancellation = CancellationToken::default();
        let mut budget = SemanticBudget::default();
        let materialized = workspace
            .materialize_program_semantics(
                &file,
                &mut SemanticRequest::new(&mut budget, &cancellation),
            )
            .expect("get native procedures");
        let artifact = materialized.available_value().expect("semantic artifact");
        let provider = workspace.icfg_provider();
        for (name, promise) in [("ordinary_call", false), ("promise_call", true)] {
            let procedure = artifact
                .procedures()
                .iter()
                .find(|row| row.locator().declaration().segments().last()
                    .and_then(|segment| segment.name()) == Some(name))
                .and_then(|row| artifact.procedure_handle(row.id()))
                .expect("exact caller handle");
            let [call] = procedure.semantics().call_sites() else {
                panic!("one call site in {name}");
            };
            let origin = procedure.call_site_handle(call.id).expect("call handle");
            let graph = provider
                .snapshot(
                    &procedure,
                    IcfgSnapshotLimits::new(3, 1000, 4000).expect("bounded ICFG"),
                    &mut SemanticRequest::new(&mut budget, &cancellation),
                )
                .expect("native ICFG");
            let graph = graph.available_value().expect("available native ICFG");
            let edges = graph.edges().iter().filter(|row| row.origin.as_ref() == Some(&origin));
            assert!(edges.clone().any(|edge| edge.kind == IcfgEdgeKind::Call));
            assert!(edges.clone().any(|edge| edge.kind == IcfgEdgeKind::CallToNormalContinuation));
            let matched: Vec<_> = edges
                .filter(|edge| matches!(edge.kind, IcfgEdgeKind::NormalReturn | IcfgEdgeKind::ExceptionalReturn))
                .map(|edge| edge.kind)
                .collect();
            if promise {
                assert!(matched.is_empty(), "{extension} Promise completion used body exit edges: {matched:?}");
                assert!(graph.boundaries().iter().any(|row| row.origin.as_ref() == Some(&origin)
                    && matches!(row.kind, IcfgBoundaryKind::Continuation { .. })));
            } else {
                assert!(matched.contains(&IcfgEdgeKind::NormalReturn), "{extension} synchronous normal return");
                assert!(matched.contains(&IcfgEdgeKind::ExceptionalReturn), "{extension} synchronous exceptional return");
            }
        }
    }
}


mod workspace_subpath_exports {
    //! 用真实清单和现有 resolver 验证精确子路径与不可裁决边界。

    use rqg_graph::{AnalyzerConfig, FactsAdapter, FilesystemProject, Project, open_workspace};
    use std::path::{Path, PathBuf};
    use std::sync::Arc;
    use std::sync::atomic::{AtomicUsize, Ordering};

    static NEXT_FIXTURE: AtomicUsize = AtomicUsize::new(0);

    struct Fixture(PathBuf);

    impl Fixture {
        fn new(files: &[(&str, &str)]) -> Self {
            let root = std::env::temp_dir().join(format!(
                "bifrost-subpath-{}-{}",
                std::process::id(),
                NEXT_FIXTURE.fetch_add(1, Ordering::Relaxed),
            ));
            std::fs::create_dir(&root).unwrap();
            for (path, contents) in files {
                let path = root.join(path);
                std::fs::create_dir_all(path.parent().unwrap()).unwrap();
                std::fs::write(path, contents).unwrap();
            }
            Self(root)
        }

        fn resolve(&self, specifier: &str) -> Vec<PathBuf> {
            std::fs::write(
                self.0.join("client.ts"),
                format!("import {{ run }} from {specifier:?};\nexport const result = run;\n"),
            ).unwrap();
            let project: Arc<dyn Project> = Arc::new(FilesystemProject::new(&self.0).unwrap());
            let importer = project.file_by_rel_path(Path::new("client.ts")).unwrap();
            let workspace = open_workspace(project, AnalyzerConfig::default()).unwrap();
            let facts = FactsAdapter::new(workspace.analyzer());
            let imports = facts.imports(&importer).unwrap();
            assert_eq!(imports.len(), 1);
            let provider = facts.import_provider(&importer).unwrap();
            provider.imported_files_from_infos(&importer, &imports).unwrap()
                .into_iter()
                .map(|file| file.rel_path().to_path_buf())
                .collect()
        }
    }

    impl Drop for Fixture {
        fn drop(&mut self) {
            std::fs::remove_dir_all(&self.0).unwrap();
        }
    }

    #[test]
    fn exact_package_subpaths_use_the_manifest_for_unscoped_and_scoped_names() {
        let fixture = Fixture::new(&[
            ("client.ts", "export {};"),
            ("packages/runtime/package.json", r#"{"name":"runtime","exports":{"./runs":"./src/runs.ts"}}"#),
            ("packages/runtime/src/runs.ts", "export const run = 1;"),
            ("packages/scoped/package.json", r#"{"name":"@fixture/runtime","exports":{"./runs":"./src/runs.ts"}}"#),
            ("packages/scoped/src/runs.ts", "export const run = 2;"),
        ]);
        assert_eq!(fixture.resolve("runtime/runs"), [PathBuf::from("packages/runtime/src/runs.ts")]);
        assert_eq!(fixture.resolve("@fixture/runtime/runs"), [PathBuf::from("packages/scoped/src/runs.ts")]);
        assert!(fixture.resolve("runtime/missing").is_empty());
    }

    #[test]
    fn conditional_pattern_null_and_escaping_exports_do_not_choose_a_target() {
        let fixture = Fixture::new(&[
            ("client.ts", "export {};"),
            ("packages/runtime/package.json", r#"{"name":"runtime","exports":{"./conditional":{"import":"./src/runs.ts","require":"./src/other.ts"},"./array":["./src/runs.ts"],"./pattern/*":"./src/*.ts","./blocked":null,"./escape":"./../outside.ts"}}"#),
            ("packages/runtime/src/runs.ts", "export const run = 1;"),
            ("packages/runtime/src/other.ts", "export const run = 2;"),
            ("packages/outside.ts", "export const run = 3;"),
        ]);
        for specifier in ["runtime/conditional", "runtime/array", "runtime/pattern/runs", "runtime/blocked", "runtime/escape"] {
            assert!(fixture.resolve(specifier).is_empty(), "{specifier}");
        }
    }

    #[test]
    fn explicit_tsconfig_alias_keeps_precedence_over_package_export() {
        let fixture = Fixture::new(&[
            ("client.ts", "export {};"),
            ("tsconfig.json", r#"{"compilerOptions":{"paths":{"runtime/runs":["./override.ts"]}}}"#),
            ("override.ts", "export const run = 2;"),
            ("packages/runtime/package.json", r#"{"name":"runtime","exports":{"./runs":"./src/runs.ts"}}"#),
            ("packages/runtime/src/runs.ts", "export const run = 1;"),
        ]);
        assert_eq!(fixture.resolve("runtime/runs"), [PathBuf::from("override.ts")]);
    }

    #[test]
    fn duplicate_workspace_package_names_leave_subpaths_unresolved() {
        let fixture = Fixture::new(&[
            ("client.ts", "export {};"),
            ("packages/first/package.json", r#"{"name":"runtime","exports":{"./runs":"./src/runs.ts"}}"#),
            ("packages/first/src/runs.ts", "export const run = 1;"),
            ("packages/second/package.json", r#"{"name":"runtime","exports":{"./other":"./src/other.ts"}}"#),
            ("packages/second/src/other.ts", "export const run = 2;"),
        ]);
        assert!(fixture.resolve("runtime/runs").is_empty());
        assert!(fixture.resolve("runtime/other").is_empty());
    }

    #[test]
    fn invalid_package_name_cannot_shadow_an_exact_export_subpath() {
        let fixture = Fixture::new(&[
            ("client.ts", "export {};"),
            ("packages/a-invalid/package.json", r#"{"name":"runtime/runs","main":"./fake.ts"}"#),
            ("packages/a-invalid/fake.ts", "export const run = 0;"),
            ("packages/z-runtime/package.json", r#"{"name":"runtime","exports":{"./runs":"./src/runs.ts"}}"#),
            ("packages/z-runtime/src/runs.ts", "export const run = 1;"),
        ]);
        assert_eq!(fixture.resolve("runtime/runs"), [PathBuf::from("packages/z-runtime/src/runs.ts")]);
    }
}

// 真实 Task 模型生成器与既有用例共用测试二进制，避免重复链接。
#[path = "support/checked_task_models.rs"]
mod checked_stdlib_task_fixture;
