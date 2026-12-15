//! 使用真实环境库存和原生声明 producer 生成公开 Task 验收的模型目录。

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

use brokk_bifrost_analysis::analyzer::semantic_model::{
    ActivationSelector, ArtifactProducerLimits, ArtifactProductionRequest, AuthoredPayload,
    AuthoredProcedureSummary, AuthoredShard, CatalogOpenMode, CatalogOptions, Completeness,
    Compatibility, CompilerOptions, DependencyPackLimits, DurablePackSource, DurablePackSourceKind,
    ExternalArtifactKind, MemberKind, ParameterPassingMode, Provenance, Safety, VersionConstraint,
    SemanticPackCatalog, compile_pack,
    member_callable_shape_evidence_complete,
};
use brokk_bifrost_core::analyzer::config::PythonRuntimeEnvironmentConfig;
use brokk_bifrost_python_analysis::analyzer::python::external::PythonArtifactPackProducer;
use brokk_bifrost_python_analysis::analyzer::python::runtime_artifact::python_declared_environment_project_config;
use serde_json::{Value, json};

fn read_json(path: &Path) -> Value {
    serde_json::from_slice(&fs::read(path).expect("读取验收输入")).expect("验收输入 JSON")
}

fn write_json(path: &Path, value: &Value) {
    fs::write(path, serde_json::to_vec_pretty(value).expect("序列化验收输入"))
        .expect("写入验收输入");
}

/// 保留其余样本的硬链接字节；只替换当前反例的文件。
fn replace_with_suffix(path: &Path, suffix: &[u8]) {
    let mut bytes = fs::read(path).expect("读取原始反例字节");
    bytes.extend_from_slice(suffix);
    fs::remove_file(path).expect("分离当前反例硬链接");
    fs::write(path, bytes).expect("写入当前反例字节");
}

fn compile_project(root: &Path, case: &str) -> Value {
    let input = read_json(&root.join("task-input.json"));
    let environment: PythonRuntimeEnvironmentConfig =
        serde_json::from_value(input["environment"].clone()).expect("原生环境描述结构");
    let configuration = python_declared_environment_project_config(
        root, &environment, &DependencyPackLimits::default(), None,
    ).expect("当前真实解释器、源根与标准库字节必须通过原生校验");
    let reviewed_toolchain = VersionConstraint {
        name: "cpython".into(),
        requirement: "=3.12.16".into(),
    };
    let selector: ActivationSelector = serde_json::from_value(json!({
        "toolchain": {"name": &reviewed_toolchain.name, "version": &reviewed_toolchain.requirement},
        "configurations": if case == "generic_only" { Vec::<String>::new() } else { vec![configuration.value.clone()] },
        "targets": [],
    })).expect("原生配置 selector");
    let model_root = root.join(".model-input");
    let limits = ArtifactProducerLimits::default();
    let producer = PythonArtifactPackProducer;
    let artifact = producer.read_stub_source_closure(
        &model_root,
        &[PathBuf::from("asyncio/tasks.pyi"), PathBuf::from("asyncio/futures.pyi"), PathBuf::from("builtins.pyi")],
        16, 8, &limits, None,
    ).expect("使用原生 parser 取得精确声明源集");
    let request = ArtifactProductionRequest {
        path: model_root, artifact_kind: ExternalArtifactKind::PythonStub,
        pack_id: format!("rqg.cpython-pytask.{case}"), pack_version: "1.0.0".into(),
        ecosystem: "python".into(),
        compatibility: Compatibility { bifrost: None, toolchains: vec![reviewed_toolchain] },
        activation: vec![selector.clone()],
        provenance: Provenance { source: "reviewed-cpython-3.12.16-pytask".into(),
            revision: input["task_source_sha256"].as_str().map(str::to_owned), rust_artifact_approximation: None },
        license: "Python-2.0".into(), safety: Safety { generated_code_only: false, review_required: false },
    };
    let production = producer.produce_loaded_source_set(&request, &limits, None, &artifact);
    assert!(production.diagnostics.is_empty(), "原生 stub 生产缺口：{:?}", production.diagnostics);
    assert_eq!(production.completeness, Completeness::Complete,
        "原生 producer 必须完整解析已审阅的有界 stub 源集");
    let mut pack = production.pack.expect("原生声明 pack");
    let (class, initializer) = match &pack.shards[0].payload {
        AuthoredPayload::DeclarationFacts { types, members, .. } => {
            assert!(!types.iter().any(|item| item.name == "asyncio.tasks.Task"),
                "纯 Python fixture 不能为可能指向 C 实现的 Task 名称发布声明");
            let class = types.iter().find(|item| item.name == "asyncio.tasks._PyTask")
                .expect("原生 parser 必须读到 _PyTask 声明");
            let initializer = members.iter().find(|item| item.owner == class.id && item.name == "__init__")
                .expect("原生 parser 必须给出 _PyTask initializer 和实际 formal");
            (class.clone(), initializer.clone())
        }
        _ => panic!("声明 producer 返回了非声明 payload"),
    };
    let signature = initializer.signature.as_ref().expect("原生 callable signature");
    let names = signature.parameters.iter().map(|parameter| parameter.name.as_deref())
        .collect::<Vec<_>>();
    assert_eq!(names, [Some("coro"), Some("loop"), Some("name"), Some("context"), Some("eager_start")]);
    assert_eq!(initializer.member_kind, MemberKind::Method);
    assert!(!initializer.is_static && member_callable_shape_evidence_complete(&initializer));
    assert!(!initializer.callable_family_complete,
        "精确声明 shape 不能冒充完整 overload/override 家族");
    let formals = signature.parameters.iter().map(|parameter| {
        assert!(!parameter.variadic, "受审阅构造器没有 variadic formal");
        json!({"name": parameter.name, "optional": parameter.optional,
               "passing_mode": parameter.passing_mode})
    }).collect::<Vec<_>>();
    // 包完整性来自 producer 的有界输入。构造器之外的类成员集合仍保持开放。
    if let AuthoredPayload::DeclarationFacts { types, .. } = &mut pack.shards[0].payload {
        for item in types { item.callable_surface_complete = false; }
    }
    let summary: AuthoredProcedureSummary = serde_json::from_value(json!({
        "id": "pytask.initializer", "completeness": "complete",
        "target": {"path": "asyncio/tasks.pyi", "symbol": format!("{}.__init__", class.name),
                   "has_receiver": true, "parameter_count": formals.len(), "formals": formals},
        "transfers": [],
        "effects": [{"kind": "unknown_call_boundary", "event": "stdlib.internal-effects"}],
        "concurrency_effects": [{"kind": "task_spawn", "callable": {"kind": "parameter", "ordinal": 0}}],
    })).expect("已审阅 TaskSpawn summary 结构");
    pack.shards.push(AuthoredShard {
        id: "reviewed.task-spawn".into(), activation: vec![selector],
        payload: AuthoredPayload::ProcedureSummaries { summaries: vec![summary] },
        runtime_values: None, runtime_contracts: None, collection_flows: None,
        deferred_yields: None, conditional_type_refinements: None, callable_values: None,
    });
    let compiled = compile_pack(&pack, &CompilerOptions::default())
        .unwrap_or_else(|errors| panic!("原生 compiler 拒绝已审阅 pack：{errors:?}"));
    let catalog = SemanticPackCatalog::open(&root.join(".bifrost/catalog"), CatalogOpenMode::ReadWrite, CatalogOptions::default())
        .expect("创建隔离的真实 semantic catalog");
    catalog.install(&compiled, &DurablePackSource {
        kind: DurablePackSourceKind::Installed,
        source_id: "rqg-reviewed-cpython-pytask-fixture".into(),
    }).expect("通过原生 catalog 安装真实 pack");
    drop(catalog);
    let mut config = read_json(&root.join(".bifrost/packs.json"));
    if matches!(case, "no_descriptor" | "generic_only") {
        config["python_runtime_environments"] = json!([]);
        write_json(&root.join(".bifrost/packs.json"), &config);
    }
    if case == "changed_stdlib" {
        replace_with_suffix(&root.join(".task-runtime/stdlib/asyncio/tasks.py"), b"\n# changed after model selection\n");
    }
    if case == "changed_source" {
        replace_with_suffix(&root.join("app/sample.py"), b"\n# changed after model selection\n");
    }
    let receipt = json!({
        "case": case, "configuration_sha256": configuration.value,
        "manifest_sha256": compiled.manifest.content_sha256,
        "semantic_sha256": compiled.manifest.semantic_sha256,
        "native_class_id": class.id, "native_initializer_id": initializer.id,
        "file": input["file"], "source_sha256": input["source_sha256"],
        "task_source_sha256": input["task_source_sha256"],
        "model_preconditions": ["ACTIVATED_REVIEWED_DEFAULT_EVENT_LOOP"],
        "oracle": "exact _PyTask call returns normally; body/completion/cancellation remain unknown",
    });
    write_json(&root.join("model-build.json"), &receipt);
    receipt
}

#[test]
fn stub_method_shapes_preserve_native_ordinary_formals() {
    let scratch = super::TemporaryWorkspace::new();
    fs::write(scratch.0.join("api.pyi"), r#"
class Example:
    def instance(this, value: int, /, optional: str = "x", *, flag: bool = False) -> int: ...
    @classmethod
    def from_value(cls, value: int, *, flag: bool = False) -> Example: ...
    @staticmethod
    def static(value: int, /, *, flag: bool = False) -> int: ...
    def variadic(this, *values: int, **options: str) -> int: ...
    def no_receiver(): ...
    def splat_receiver(*args): ...
    def keyword_receiver(*, self): ...
def free(value: int, /, *, flag: bool = False) -> int: ...
"#).expect("写入独立声明形状反例");
    let producer = PythonArtifactPackProducer;
    let limits = ArtifactProducerLimits::default();
    let artifact = producer.read_stub_source_closure(
        &scratch.0, &[PathBuf::from("api.pyi")], 4, 4, &limits, None,
    ).expect("原生 parser 读取声明");
    let request = ArtifactProductionRequest {
        path: scratch.0.clone(), artifact_kind: ExternalArtifactKind::PythonStub,
        pack_id: "rqg.native-python-ordinary-formals".into(), pack_version: "1.0.0".into(),
        ecosystem: "python".into(), compatibility: Compatibility { bifrost: None, toolchains: Vec::new() },
        activation: Vec::new(),
        provenance: Provenance { source: "native-parameter-projection-fixture".into(),
            revision: None, rust_artifact_approximation: None },
        license: "MIT".into(), safety: Safety { generated_code_only: false, review_required: false },
    };
    let production = producer.produce_loaded_source_set(&request, &limits, None, &artifact);
    assert_eq!(production.diagnostics.iter()
        .filter(|item| item.code == "python.callable.receiver_shape").count(), 3);
    assert!(production.diagnostics.iter()
        .all(|item| item.code == "python.callable.receiver_shape"));
    let pack = production.pack.expect("不完整方法保留声明，shape 保持开放");
    let AuthoredPayload::DeclarationFacts { members, .. } = &pack.shards[0].payload else {
        panic!("原生 producer 必须发布声明 payload");
    };
    let member = |name: &str| members.iter().find(|item| item.name == name)
        .unwrap_or_else(|| panic!("缺少独立声明 {name}"));
    let names = |name: &str| member(name).signature.as_ref().expect("完整声明 shape")
        .parameters.iter().map(|parameter| parameter.name.as_deref()).collect::<Vec<_>>();
    assert_eq!(names("instance"), [Some("value"), Some("optional"), Some("flag")]);
    assert_eq!(names("from_value"), [Some("value"), Some("flag")]);
    assert_eq!(names("static"), [Some("value"), Some("flag")]);
    assert_eq!(names("free"), [Some("value"), Some("flag")]);
    assert!(member("static").is_static);
    let instance = member("instance").signature.as_ref().unwrap();
    assert_eq!(instance.parameters.iter().map(|parameter| parameter.passing_mode).collect::<Vec<_>>(),
        [ParameterPassingMode::PositionalOnly, ParameterPassingMode::PositionalOrNamed, ParameterPassingMode::NamedOnly]);
    assert_eq!(instance.parameters.iter().map(|parameter| parameter.optional).collect::<Vec<_>>(),
        [false, true, true]);
    let variadic = member("variadic").signature.as_ref().unwrap();
    assert_eq!(names("variadic"), [Some("values"), Some("options")]);
    assert!(variadic.parameters.iter().all(|parameter| parameter.variadic));
    assert_eq!(variadic.parameters.iter().map(|parameter| parameter.passing_mode).collect::<Vec<_>>(),
        [ParameterPassingMode::PositionalOnly, ParameterPassingMode::NamedOnly]);
    for name in ["instance", "from_value", "static", "variadic", "free"] {
        assert!(member_callable_shape_evidence_complete(member(name)));
        assert!(!member(name).callable_family_complete);
    }
    for name in ["no_receiver", "splat_receiver", "keyword_receiver"] {
        assert!(member(name).signature.is_none());
        assert!(!member_callable_shape_evidence_complete(member(name)));
    }
}

#[test]
fn build_checked_stdlib_task_fixture() {
    let scratch = super::TemporaryWorkspace::new();
    let output = std::env::var_os("RQG_TASK_FIXTURE_ROOT").map(PathBuf::from)
        .unwrap_or_else(|| scratch.0.join("checked-task"));
    assert!(!output.exists(), "RQG_TASK_FIXTURE_ROOT 必须是全新目录，不能覆盖已有结果");
    let python = std::env::var_os("RQG_TASK_FIXTURE_PYTHON").unwrap_or_else(|| "python3".into());
    let script = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../test_support/checked_task_fixture.py");
    let status = Command::new(python).arg(&script).arg("--prepare").arg(&output).status()
        .expect("运行真实 CPython 输入准备器");
    assert!(status.success(), "Task 真实环境不满足固定 Oracle；不得签 PASS 或伪造环境");
    let input = read_json(&output.join("input-manifest.json"));
    let mut models = Vec::new();
    for case in input["cases"].as_array().expect("固定场景清单") {
        let name = case["case"].as_str().expect("场景名称");
        models.push(compile_project(&output.join(name), name));
    }
    write_json(&output.join("READY.json"), &json!({"schema_version": 1, "models": models,
        "state": "native-model-inputs-built; public Graph and Audit acceptance still required"}));
}
