"""多语言源码事实适配与跨语言结构规则。"""

from __future__ import annotations

import hashlib
import json
import posixpath
import re
import shutil
import subprocess
import tempfile
from collections import Counter, defaultdict
from contextlib import ExitStack
from dataclasses import asdict, replace
from functools import lru_cache
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from typing import Any

from .analysis_snapshot import RepositoryAnalysisSnapshot, store_content_bytes
from .language_coverage import (
    language_coverage_rows,
    language_coverage_verdict,
    zero_config_native_capabilities,
    script_fact_identity,
)
from .cpp_build_contract import (
    CompilerFamily,
    NativeSyntaxState,
    check_native_syntax,
    TranslationUnitBuildSpec,
    repository_path,
    load_compilation_database,
    load_compilation_database_variants,
    compilation_variant_identity,
    discover_native_build_contracts,
)
from .bootstrap_settings import node_parser_environment
from .process_lifecycle import (
    register_owned_child_process,
    unregister_owned_child_process,
    run_bounded_command,
)
from .config import GuardConfig, private_cache_directory
from .native_build_prepare import prepare_cmake_build_contract
from .definition_rule_objects import (
    DeepNestingRule,
    DefinitionRuleContext,
    HighBranchCountRule,
    ModuleLineLimitRule,
    NormalizedModuleSizeContext,
    OversizedFunctionRule,
)
from .graph_utils import strongly_connected_components
from .model import Definition, Finding
from .local_material import (
    load_local_material,
    local_material_path,
    local_rule_revision,
    save_local_material,
    unpack_findings,
)
from .multilang_rule_objects import (
    CompositionContext,
    CppChangedComplexityRule,
    CppDeltaContext,
    CssDuplicateContext,
    DuplicateCssDeclarationRule,
    DuplicateHtmlIdRule,
    DuplicateScriptDeclarationRule,
    DuplicateScriptShapeRule,
    DynamicCompositionSizeRule,
    ExplicitAnyEscapeRule,
    FeatureDependencyCycleRule,
    GiantScriptOwnerGrowthRule,
    HtmlDuplicateContext,
    NestedHelperGrowthRule,
    ScriptDeltaContext,
    ScriptDuplicateContext,
    ScriptShapeContext,
)
from .syntax_projection import project_source_syntax

_SOURCE = "quality-guard-multilang"
SCRIPT_LANGUAGES = {"javascript", "typescript"}
_NODE_LANGUAGES = SCRIPT_LANGUAGES | {"css"}
_CPP_DECL_KINDS = (
    "FunctionDecl",
    "CXXMethodDecl",
    "CXXConstructorDecl",
    "CXXDestructorDecl",
)
_FUNC_RE = re.compile(
    r"(?P<kind>FunctionDecl|CXXMethodDecl|CXXConstructorDecl|CXXDestructorDecl)\s+"
    r"\S+\s+<(?P<range>[^>]+)>\s+.*?"
    r"(?P<name>[~A-Za-z_][A-Za-z0-9_:~]*)\s+'(?P<sig>[^']+)'"
)
_LOCATION_RE = re.compile(r"^(?P<prefix>.*?):?(?P<line>\d+):(?P<column>\d+)$")


@lru_cache(maxsize=8192)
def _resolve_clang_location_path(prefix: str) -> Path:
    """Resolve each distinct Clang source path once per process."""
    return Path(prefix).resolve()


_BRANCH_NODES = {
    "IfStmt",
    "ForStmt",
    "CXXForRangeStmt",
    "WhileStmt",
    "DoStmt",
    "CaseStmt",
    "ConditionalOperator",
    "CXXCatchStmt",
}
_NEST_NODES = {
    "IfStmt",
    "ForStmt",
    "CXXForRangeStmt",
    "WhileStmt",
    "DoStmt",
    "SwitchStmt",
    "CXXTryStmt",
}


def _script_snapshot_rows(
    node: str, parser: Path, environment: dict[str, str], batches: list[list[dict]]
) -> list[dict] | None:
    """读取 Node 已原子发布的完整脚本快照，不推断项目级 readset 命中。

    仅消费 multilang_parser.js 的 script-project-v1 键及带摘要的原始字节。
    任一侧缺失、损坏或工具不确定时整个批次交给原 parser，保留跨侧复用。
    """
    directory = environment.get("RQG_SCRIPT_PROJECT_CACHE")
    if not directory:
        return None
    if any(
        environment.get(flag) for flag in ("NODE_OPTIONS", "RQG_SCRIPT_READSET_TRACE")
    ):
        return None
    try:
        if not any(Path(directory).glob("[0-9a-f]*.json")):
            return None
        modules = Path(environment["RQG_NODE_MODULES"])
        lock = json.loads(
            (parser.parent.parent / "dependencies.lock.json").read_bytes()
        )
        version = run_bounded_command(
            [node, "--version"], env=environment, stall_timeout=60
        )
        if version.returncode or not version.stdout.startswith("v"):
            return None

        def digest(path: Path) -> str:
            """Bind parser and runtime bytes to the same identity as the JS producer.

            Args:
                path: Installed executable or parser entry point.
            Returns:
                Hexadecimal SHA-256 of this file.
            """
            with path.open("rb") as stream:
                return hashlib.file_digest(stream, "sha256").hexdigest()

        prefix = [
            "script-project-v1",
            digest(parser),
            lock["node"]["typescript"],
            digest(modules / "typescript/lib/typescript.js"),
            digest(modules / "postcss/lib/postcss.js"),
            version.stdout.strip(),
            digest(Path(node)),
        ]
        cached = []
        for batch in batches:
            inputs = [item for item in batch if item["language"] != "css"]
            if not any(item["language"] in SCRIPT_LANGUAGES for item in inputs):
                return None
            encoded = json.dumps(
                [*prefix, inputs], ensure_ascii=False, separators=(",", ":")
            )
            key = hashlib.sha256(encoded.encode()).hexdigest()
            with (Path(directory) / f"{key}.json").open("rb") as stream:
                expected, payload = stream.read(65), stream.read()
            if hashlib.sha256(payload).hexdigest().encode() + b"\n" != expected:
                return None
            record = json.loads(payload)
            match record:
                case {
                    "key": identity,
                    "facts": {"facts": list(), "readsets": list(views)} as value,
                } if identity == key:
                    if not all(
                        isinstance(view, dict)
                        and isinstance(view.get("configPath"), str)
                        and isinstance(view.get("roots"), list)
                        for view in views
                    ):
                        return None
                    cached.append(value)
                case _:
                    return None
        return cached
    except (OSError, ValueError):
        return None


def _node_facts_batch(
    snapshots: list[RepositoryAnalysisSnapshot],
    *,
    graph_facts: bool = True,
    statistics_only: bool = False,
    work_receipts: list[dict[str, Any]] | None = None,
) -> list[list[dict[str, Any]]]:
    """使用随 Skill 发布的 parser 从统一快照提取 JS/TS/CSS 事实。

    Args:
        snapshots: 已读取源文件的统一仓库快照。
        graph_facts: 显式图查询需要的签名、文档和控制流事实；质量规则仅取其消费事实。
        statistics_only: 保留拓扑事实，省略统计不读取的局部值流和文档。

    Returns:
        按输入快照顺序排列的 JS/TS/CSS 静态事实列表。

    Raises:
        RuntimeError: Node/parser 依赖缺失、超时或解析失败。
    """
    batches = []
    for snapshot in snapshots:
        items = [
            {
                "path": path,
                "language": snapshot.language_units[path].language,
                "source": snapshot.language_units[path].source,
                "graph_facts": graph_facts,
                **({"statistics_only": True} if statistics_only else {}),
            }
            for path in snapshot.language_paths
            if snapshot.language_units[path].language in _NODE_LANGUAGES
        ]
        if items:
            items.extend(
                {"path": path, "language": "typescript-config", "source": source}
                for path, source in sorted(snapshot.script_project_configs.items())
            )
        batches.append(items)
    if not any(batches):
        if work_receipts is not None:
            work_receipts.extend({"projects": []} for _ in batches)
        return [[] for _ in batches]
    items = [item for batch in batches for item in batch]

    node = shutil.which("node")
    if node is None:
        raise RuntimeError(
            "仓库包含 JS/TS/CSS，但系统缺少 Node.js；拒绝静默跳过多语言 AST。"
        )
    try:
        environment = node_parser_environment()
    except RuntimeError as error:
        raise RuntimeError(
            "仓库包含 JS/TS/CSS，但锁定 Node parser 依赖尚未安装；"
            "请运行 runtime/install_dependencies.py 或重新 deploy Skill。"
        ) from error
    if any(item["language"] in SCRIPT_LANGUAGES for item in items):
        environment["RQG_SCRIPT_PROJECT_CACHE"] = str(
            private_cache_directory("script-project").resolve()
        )
        environment["RQG_SCRIPT_CONTENT_CACHE"] = str(
            private_cache_directory("script-content").resolve()
        )
    if any(item["language"] == "css" for item in items):
        environment["RQG_CSS_CONTENT_CACHE"] = str(
            private_cache_directory("css-content").resolve()
        )
    if work_receipts is not None:
        environment["RQG_SCRIPT_CACHE_TRACE"] = "1"
        environment["RQG_SCRIPT_WORK_RECEIPTS"] = "1"
    parser = Path(__file__).resolve().parent / "multilang_parser.js"
    cached = None
    if (
        work_receipts is not None
        and not graph_facts
        and any(item["language"] in SCRIPT_LANGUAGES for item in items)
    ):
        cached = _script_snapshot_rows(node, parser, environment, batches)
    # 即使完整命中，Node 仍须核对锁定依赖，并按原有外部读集边界解析 CSS。
    requests = (
        batches
        if cached is None
        else [
            [item for item in batch if item["language"] == "css"] for batch in batches
        ]
    )
    try:
        result = run_bounded_command(
            [node, str(parser)],
            input_text=json.dumps({"snapshots": requests}, ensure_ascii=False),
            env=environment,
            stall_timeout=60,
        )
    except (OSError, RuntimeError) as error:
        raise RuntimeError(f"多语言 AST parser 执行失败或停滞：{error}") from error
    if result.returncode != 0:
        detail = result.stderr.strip() or "unknown error"
        raise RuntimeError(f"多语言 AST parser 失败：{detail}")
    response = json.loads(result.stdout)
    if not isinstance(response, list) or len(response) != len(batches):
        raise RuntimeError("Unexpected snapshot count from multilang parser")
    for index, (batch, rows) in enumerate(zip(batches, response, strict=True)):
        if cached is not None and isinstance(rows, list):
            rows.extend(cached[index]["facts"])
        expected = {
            item["path"]: item for item in batch if item["language"] in _NODE_LANGUAGES
        }
        if (
            not isinstance(rows, list)
            or len(rows) != len(expected)
            or any(
                not isinstance(row, dict) or "path" not in row or "language" not in row
                for row in rows
            )
            or {row["path"] for row in rows} != expected.keys()
        ):
            raise RuntimeError("多语言 parser 返回的事实文件集合与源码快照不一致")
        if cached is not None:
            order = {path: ordinal for ordinal, path in enumerate(expected)}
            rows.sort(key=lambda row: order[row["path"]])
        for row in rows:
            item = expected[row["path"]]
            if row["language"] != item["language"]:
                raise RuntimeError(f"多语言 parser 返回的语言身份不一致：{row['path']}")
            if row["language"] in SCRIPT_LANGUAGES and not script_fact_identity(
                row, item["source"]
            ):
                raise RuntimeError(f"脚本事实缺少本次完整 provider 身份：{row['path']}")
    if work_receipts is not None:
        receipts = [
            json.loads(line)
            for line in result.stderr.splitlines()
            if line.startswith('{"script_project_cache":')
        ]
        if len(receipts) != len(batches) or any(
            not isinstance(row.get("projects"), list) for row in receipts
        ):
            raise RuntimeError("脚本项目执行回执与源码快照不一致")
        if cached is not None:
            for receipt, script in zip(receipts, cached, strict=True):
                receipt["script_project_cache"] = "hit"
                receipt["projects"] = [
                    {
                        "config": view["configPath"],
                        "roots": view["roots"],
                        "status": "REUSED",
                        "reason": "SNAPSHOT_IDENTITY_MATCH",
                    }
                    for view in script["readsets"]
                ]
        work_receipts.extend(receipts)
    return response


def node_facts(
    snapshot: RepositoryAnalysisSnapshot,
    *,
    graph_facts: bool = True,
    statistics_only: bool = False,
) -> list[dict[str, Any]]:
    """Extract Node parser facts from one immutable snapshot.

    Args:
        snapshot: Source and configuration inputs captured for the repository.
        graph_facts: Include compiler graph projections when requested.
        statistics_only: Retain topology facts and omit unused details.

    Returns:
        Script and CSS facts in snapshot order.
    """
    return _node_facts_batch(
        [snapshot], graph_facts=graph_facts, statistics_only=statistics_only
    )[0]


def _script_usage(
    scripts: list[dict[str, Any]],
) -> tuple[list[tuple[dict[str, Any], dict[str, Any]]], Counter[tuple[str, int, int]]]:
    """Count only TypeChecker-bound observed MAY callsites, by source identity.

    Observed calls are not all runtime calls; no missing-edge proof is inferred.
    """
    definitions: list[tuple[dict[str, Any], dict[str, Any]]] = []
    usage: Counter[tuple[str, int, int]] = Counter()
    for script in scripts:
        for definition in script["definitions"]:
            # Anonymous callbacks are not standalone QG001 candidates, but
            # calls inside them still count as observed uses of their targets.
            if not definition["name"].startswith("<anonymous@"):
                definitions.append((script, definition))
            for call in definition["callsites"]:
                target = call["target"]
                if target is not None:
                    usage[(target["path"], target["line"], target["column"])] += 1
    return definitions, usage


def _script_module_findings(
    scripts: list[dict[str, Any]],
    config: GuardConfig,
) -> list[Finding]:
    """按模块顺序报告 parser diagnostics 和模块规模契约。"""
    findings: list[Finding] = []
    for script in scripts:
        for diagnostic in script["diagnostics"]:
            findings.append(
                Finding(
                    code="QG000",
                    severity="critical",
                    confidence="high",
                    path=script["path"],
                    line=1,
                    column=1,
                    message=(
                        f"{script['language']} 语法解析失败：{diagnostic['message']}"
                    ),
                    suggestion="先修复语法错误，再继续多语言结构审计。",
                    source=_SOURCE,
                )
            )
        findings.extend(
            ModuleLineLimitRule().evaluate(
                NormalizedModuleSizeContext(
                    path=script["path"],
                    lines=script["lines"],
                    config=config,
                    language=script["language"],
                    source=_SOURCE,
                )
            )
        )

    return findings


class _ScriptAggregateIndex:
    """Maintain file contributions to the existing duplicate and growth buckets."""

    def __init__(self, root: Path | None = None, slot: str = "target") -> None:
        """复用同一仓库及比较侧的已验证聚合桶；规则版本独立于 parser 缓存。"""
        self.files: dict[str, tuple[tuple[str, str], set, set, set]] = {}
        self.by_scope: dict[tuple[str, str, str], dict[str, list[dict[str, Any]]]] = {}
        self.shapes: dict[
            str, dict[str, list[tuple[dict[str, Any], dict[str, Any]]]]
        ] = {}
        self.flat: dict[tuple[str, str], dict[str, Any]] = {}
        self.changed_files = 0
        self.evaluated_buckets = 0
        self.bucket_findings: dict[tuple, tuple] = {}
        self.store = (
            None
            if root is None
            else local_material_path(
                "script-aggregate-v1",
                (
                    str(root.resolve()),
                    slot,
                    local_rule_revision(
                        (
                            "multilang",
                            "multilang_rule_objects",
                            "model",
                            "core_rule_contract",
                        )
                    ),
                ),
            )
        )
        if self.store is not None:
            material = load_local_material(self.store)
            if (
                material is not None
                and len(material) == 5
                and all(isinstance(row, dict) for row in material)
            ):
                (
                    self.files,
                    self.by_scope,
                    self.shapes,
                    self.flat,
                    self.bucket_findings,
                ) = material

    def save(self) -> None:
        """仅在当前快照全部桶及规则结果生成后原子发布。"""
        if self.store is not None:
            save_local_material(
                self.store,
                (
                    self.files,
                    self.by_scope,
                    self.shapes,
                    self.flat,
                    self.bucket_findings,
                ),
            )

    def update(self, facts: list[dict[str, Any]]) -> None:
        """Replace only file contributions whose source or semantic identity changed."""
        scripts = {
            row["path"]: row for row in facts if row["language"] in SCRIPT_LANGUAGES
        }
        identities = {
            path: (row["source_sha256"], row["invocation_digest"])
            for path, row in scripts.items()
        }
        changed = {
            path
            for path in self.files.keys() | identities.keys()
            if path not in self.files
            or path not in identities
            or self.files[path][0] != identities[path]
        }
        self.changed_files = len(changed)
        for path in changed:
            old = self.files.pop(path, None)
            if old is not None:
                for kind, buckets, keys in (
                    ("scope", self.by_scope, old[1]),
                    ("shape", self.shapes, old[2]),
                ):
                    for key in keys:
                        self.bucket_findings.pop((kind, key), None)
                        del buckets[key][path]
                    empty = [key for key in keys if not buckets[key]]
                    for key in empty:
                        del buckets[key]
                for key in old[3]:
                    del self.flat[key]
            if path not in scripts:
                continue
            script = scripts[path]
            scopes: defaultdict[tuple[str, str, str], list[dict[str, Any]]] = (
                defaultdict(list)
            )
            shapes: defaultdict[str, list[tuple[dict[str, Any], dict[str, Any]]]] = (
                defaultdict(list)
            )
            flat_keys: set[tuple[str, str]] = set()
            for definition in script["definitions"]:
                if definition["name"].startswith("<anonymous@"):
                    continue
                lines = definition["end_line"] - definition["line"] + 1
                binding = definition["binding"]
                scopes[(path, binding["scope"], binding["name"])].append(definition)
                if lines >= 4 and definition["shape"]:
                    shapes[definition["shape"]].append((script, definition))
                flat_key = (path, definition["qualname"])
                flat_keys.add(flat_key)
                self.flat[flat_key] = {**definition, "lines": lines}
            for key, rows in scopes.items():
                self.bucket_findings.pop(("scope", key), None)
                self.by_scope.setdefault(key, {})[path] = rows
            for key, rows in shapes.items():
                self.bucket_findings.pop(("shape", key), None)
                self.shapes.setdefault(key, {})[path] = rows
            self.files[path] = (identities[path], set(scopes), set(shapes), flat_keys)

    def duplicate_findings(self, facts: list[dict[str, Any]]) -> list[Finding]:
        """只重评变化桶或首个来源顺序改变的桶，仍返回完整当前诊断。"""
        order = {row["path"]: index for index, row in enumerate(facts)}
        findings = []
        self.evaluated_buckets = 0
        for kind, buckets in (("scope", self.by_scope), ("shape", self.shapes)):
            for key, group in sorted(buckets.items()):
                path_order = tuple(sorted(group, key=order.__getitem__))
                cached = self.bucket_findings.get((kind, key))
                decoded = (
                    unpack_findings(cached[1])
                    if cached is not None and cached[0] == path_order
                    else None
                )
                if decoded is None:
                    rows = [row for path in path_order for row in group[path]]
                    decoded = _script_duplicate_findings(
                        {key: rows} if kind == "scope" else {},
                        {key: rows} if kind == "shape" else {},
                    )
                    self.bucket_findings[(kind, key)] = (
                        path_order,
                        [asdict(row) for row in decoded],
                    )
                    self.evaluated_buckets += 1
                findings.extend(decoded)
        return findings

    def delta_findings(self, base: _ScriptAggregateIndex) -> list[Finding]:
        """同一文件的定义未变则增长为零；只比较新旧身份不同的文件。"""
        paths = {
            path
            for path in self.files.keys() | base.files.keys()
            if path not in self.files
            or path not in base.files
            or self.files[path][0] != base.files[path][0]
        }
        return _script_diff_findings(
            [],
            [],
            {key: row for key, row in base.flat.items() if key[0] in paths},
            {key: row for key, row in self.flat.items() if key[0] in paths},
        )


def _definition_findings(
    scripts: list[dict[str, Any]],
    config: GuardConfig,
    aggregate: _ScriptAggregateIndex | None = None,
) -> list[Finding]:
    """生成 JS/TS 函数级通用质量发现。"""
    findings: list[Finding] = []
    definitions, usage = _script_usage(scripts)
    if aggregate is None:
        aggregate = _ScriptAggregateIndex()
        aggregate.update(scripts)

    findings.extend(_script_module_findings(scripts, config))

    for script, definition in definitions:
        lines = definition["end_line"] - definition["line"] + 1
        name = definition["name"]
        symbol = definition["qualname"]
        observed_uses = usage[
            (script["path"], definition["line"], definition["column"])
        ]
        common = {
            "path": script["path"],
            "line": definition["line"],
            "column": definition["column"],
            "symbol": symbol,
            "source": _SOURCE,
        }
        if lines > config.max_function_lines:
            findings.append(
                Finding(
                    code="QG014",
                    severity="critical",
                    confidence="high",
                    message=(
                        f"`{symbol}` 长度 {lines} 行，超过阈值 "
                        f"{config.max_function_lines}。"
                    ),
                    suggestion=(
                        "按独立阶段/副作用拆分，并同时检查 owner 是否因 helper "
                        "extraction 继续膨胀。"
                    ),
                    evidence={"language": script["language"], "lines": lines},
                    **common,
                )
            )
        nesting = definition["max_nesting"]
        if nesting > config.max_nesting:
            findings.append(
                Finding(
                    code="QG016",
                    severity="warning",
                    confidence="high",
                    message=(
                        f"`{symbol}` 最大控制流嵌套 {nesting} 层，超过阈值 "
                        f"{config.max_nesting}。"
                    ),
                    suggestion="使用早返回或阶段化流程降低嵌套。",
                    evidence={
                        "language": script["language"],
                        "max_nesting": nesting,
                    },
                    **common,
                )
            )
        branches = definition["branches"]
        if branches >= config.max_branches:
            findings.append(
                Finding(
                    code="QG017",
                    severity="info",
                    confidence="medium",
                    message=(
                        f"`{symbol}` 估算分支数 {branches}，达到语义提示阈值 "
                        f"{config.max_branches}。"
                    ),
                    suggestion="按上下游契约评估是否能原地简化，必要状态机不必机械拆分。",
                    evidence={
                        "language": script["language"],
                        "branches": branches,
                    },
                    **common,
                )
            )
        if (
            lines < config.short_max_lines
            and observed_uses <= config.low_use_max_calls
            and name not in config.ignored_names
        ):
            findings.append(
                Finding(
                    code="QG001",
                    severity="info",
                    confidence="medium",
                    message=(
                        f"{definition['kind']} `{symbol}` 仅 {lines} 行，"
                        f"编译器观察到 MAY 调用 {observed_uses} 次（不代表入口闭合）。"
                    ),
                    suggestion=(
                        "事件 handler、dispatch callback、稳定谓词可保留；"
                        "纯局部步骤优先内联。"
                    ),
                    evidence={
                        "language": script["language"],
                        "lines": lines,
                        "observed_may_calls": observed_uses,
                    },
                    **common,
                )
            )
        wrapper_target = definition["wrapper_target"]
        if wrapper_target:
            findings.append(
                Finding(
                    code="QG010",
                    severity="info",
                    confidence="high",
                    message=f"`{symbol}` 只委托给 `{wrapper_target}`。",
                    suggestion=("若没有独立契约、校验、日志或语义转换，直接复用目标。"),
                    evidence={
                        "language": script["language"],
                        "target": wrapper_target,
                        "observed_may_calls": observed_uses,
                    },
                    **common,
                )
            )

    findings.extend(aggregate.duplicate_findings(scripts))
    return findings


def _java_definition_findings(
    target: RepositoryAnalysisSnapshot, config: GuardConfig
) -> tuple[list[Finding], int]:
    """Apply the shared QG014/QG016/QG017 rules to Java method syntax facts."""
    java_units = {
        path: unit
        for path, unit in target.language_units.items()
        if unit.language == "java"
    }
    if not java_units:
        return [], 0
    java_snapshot = replace(
        target,
        units={},
        language_units=java_units,
        syntax_candidate_units={},
        unsupported_sources=(),
        script_project_configs={},
        native_project_configs={},
    )
    rules = (OversizedFunctionRule(), DeepNestingRule(), HighBranchCountRule())
    findings: list[Finding] = []
    method_facts = tuple(
        fact
        for fact in project_source_syntax(java_snapshot)
        if fact.kind == "METHOD"
        and fact.raw_kind
        in {
            "method_declaration",
            "constructor_declaration",
        }
    )
    for fact in method_facts:
        if fact.branch_count is None or fact.max_nesting is None or not fact.signature:
            raise RuntimeError(
                f"Java method structural facts incomplete: {fact.path}:{fact.line}"
            )
        parent = PurePosixPath(fact.path).parent.as_posix()
        module = "" if parent == "." else parent.replace("/", ".")
        qualname = (
            f"{fact.scope}.{fact.name}{fact.signature}"
            if fact.scope
            else f"{fact.name}{fact.signature}"
        )
        definition = Definition(
            module=module,
            qualname=qualname,
            name=fact.name,
            kind="method",
            path=Path(fact.path),
            line=fact.line,
            end_line=fact.end_line,
            column=fact.column + 1,
            code_line_count=fact.end_line - fact.line + 1,
            branch_count=fact.branch_count,
            max_nesting=fact.max_nesting,
        )
        context = DefinitionRuleContext(definition, config, lambda _item: {}, False)
        for rule in rules:
            findings.extend(rule.evaluate(context))
    return findings, len(method_facts)


def _go_definition_findings(
    target: RepositoryAnalysisSnapshot, config: GuardConfig
) -> tuple[list[Finding], int]:
    """把 Go 函数与方法语法事实交给共享结构质量规则。"""
    go_units = {
        path: unit
        for path, unit in target.language_units.items()
        if unit.language == "go"
    }
    if not go_units:
        return [], 0
    go_snapshot = replace(
        target,
        units={},
        language_units=go_units,
        syntax_candidate_units={},
        unsupported_sources=(),
        script_project_configs={},
        native_project_configs={},
    )
    rules = (OversizedFunctionRule(), DeepNestingRule(), HighBranchCountRule())
    function_facts = tuple(
        fact
        for fact in project_source_syntax(go_snapshot)
        if fact.language == "go"
        and fact.kind in {"FUNCTION", "METHOD"}
        and fact.raw_kind in {"function_declaration", "method_declaration"}
    )
    findings: list[Finding] = []
    for fact in function_facts:
        if not fact.name or fact.branch_count is None or fact.max_nesting is None:
            raise RuntimeError(
                f"Go function structural facts incomplete: {fact.path}:{fact.line}"
            )
        parent = PurePosixPath(fact.path).parent.as_posix()
        module = "" if parent == "." else parent.replace("/", ".")
        qualname = f"{fact.scope}.{fact.name}" if fact.scope else fact.name
        definition = Definition(
            module=module,
            qualname=qualname,
            name=fact.name,
            kind="method" if fact.kind == "METHOD" else "function",
            path=Path(fact.path),
            line=fact.line,
            end_line=fact.end_line,
            column=fact.column + 1,
            code_line_count=fact.end_line - fact.line + 1,
            branch_count=fact.branch_count,
            max_nesting=fact.max_nesting,
        )
        context = DefinitionRuleContext(definition, config, lambda _item: {}, False)
        for rule in rules:
            findings.extend(rule.evaluate(context))
    return findings, len(function_facts)


def _rust_definition_findings(
    target: RepositoryAnalysisSnapshot, config: GuardConfig
) -> tuple[list[Finding], int]:
    """把 Rust 自由函数和 trait/impl 方法交给共享结构质量规则。"""
    rust_units = {
        path: unit
        for path, unit in (
            target.language_units | target.syntax_candidate_units
        ).items()
        if unit.language == "rust"
    }
    if not rust_units:
        return [], 0
    rust_snapshot = replace(
        target,
        units={},
        language_units=rust_units,
        syntax_candidate_units={},
        unsupported_sources=(),
        script_project_configs={},
        native_project_configs={},
    )
    rules = (OversizedFunctionRule(), DeepNestingRule(), HighBranchCountRule())
    function_facts = tuple(
        fact
        for fact in project_source_syntax(rust_snapshot)
        if fact.language == "rust"
        and fact.raw_kind == "function_item"
        and fact.kind in {"FUNCTION", "METHOD"}
    )
    findings: list[Finding] = []
    for fact in function_facts:
        if not fact.name or fact.branch_count is None or fact.max_nesting is None:
            raise RuntimeError(
                f"Rust function structural facts incomplete: {fact.path}:{fact.line}"
            )
        parent = PurePosixPath(fact.path).parent.as_posix()
        module = "" if parent == "." else parent.replace("/", ".")
        qualname = f"{fact.scope}.{fact.name}" if fact.scope else fact.name
        definition = Definition(
            module=module,
            qualname=qualname,
            name=fact.name,
            kind="method" if fact.kind == "METHOD" else "function",
            path=Path(fact.path),
            line=fact.line,
            end_line=fact.end_line,
            column=fact.column + 1,
            code_line_count=fact.end_line - fact.line + 1,
            branch_count=fact.branch_count,
            max_nesting=fact.max_nesting,
        )
        context = DefinitionRuleContext(definition, config, lambda _item: {}, False)
        for rule in rules:
            findings.extend(rule.evaluate(context))
    return findings, len(function_facts)


def _c_definition_findings(
    target: RepositoryAnalysisSnapshot, config: GuardConfig
) -> tuple[list[Finding], int]:
    """把真实 C 函数语法事实交给共享结构质量规则。"""
    c_units = {
        path: unit
        for path, unit in target.language_units.items()
        if unit.language == "c" and Path(path).suffix.lower() == ".c"
    }
    if not c_units:
        return [], 0
    c_snapshot = replace(
        target,
        units={},
        language_units=c_units,
        syntax_candidate_units={},
        unsupported_sources=(),
        script_project_configs={},
        native_project_configs={},
    )
    rules = (OversizedFunctionRule(), DeepNestingRule(), HighBranchCountRule())
    function_facts = tuple(
        fact
        for fact in project_source_syntax(c_snapshot)
        if fact.language == "c"
        and fact.kind == "FUNCTION"
        and fact.raw_kind == "function_definition"
    )
    findings: list[Finding] = []
    for fact in function_facts:
        if not fact.name or fact.branch_count is None or fact.max_nesting is None:
            raise RuntimeError(
                f"C function structural facts incomplete: {fact.path}:{fact.line}"
            )
        parent = PurePosixPath(fact.path).parent.as_posix()
        module = "" if parent == "." else parent.replace("/", ".")
        definition = Definition(
            module=module,
            qualname=fact.name,
            name=fact.name,
            kind="function",
            path=Path(fact.path),
            line=fact.line,
            end_line=fact.end_line,
            column=fact.column + 1,
            code_line_count=fact.end_line - fact.line + 1,
            branch_count=fact.branch_count,
            max_nesting=fact.max_nesting,
        )
        context = DefinitionRuleContext(definition, config, lambda _item: {}, False)
        for rule in rules:
            findings.extend(rule.evaluate(context))
    return findings, len(function_facts)


def _script_duplicate_findings(
    by_scope: dict[tuple[str, str, str], list[dict[str, Any]]],
    shapes: dict[str, list[tuple[dict[str, Any], dict[str, Any]]]],
) -> list[Finding]:
    """Evaluate grouped duplicate definitions without rebuilding the indexes."""
    findings: list[Finding] = []
    duplicate = DuplicateScriptDeclarationRule()
    shapes_rule = DuplicateScriptShapeRule()
    for (path, scope, name), group in by_scope.items():
        findings.extend(
            duplicate.evaluate(ScriptDuplicateContext(path, scope, name, group))
        )
    for group in shapes.values():
        findings.extend(shapes_rule.evaluate(ScriptShapeContext(group)))
    return findings


def _script_architecture_findings(
    scripts: list[dict[str, Any]],
) -> list[Finding]:
    """识别动态 prototype composition 隐藏的 owner surface 与 feature 环。"""
    findings: list[Finding] = []
    bag_module: dict[str, str] = {}
    bag_methods: dict[str, list[dict[str, Any]]] = {}
    classes: dict[str, dict[str, Any]] = {}
    compositions: list[tuple[str, dict[str, Any]]] = []
    type_escapes = 0

    for script in scripts:
        type_escapes += int(script["type_escapes"])
        for bag in script["bags"]:
            bag_module[bag["identity"]] = script["path"]
            bag_methods[bag["identity"]] = bag["methods"]
        classes.update((item["identity"], item) for item in script["classes"])
        compositions.extend((script["path"], item) for item in script["compositions"])

    for module, composition in compositions:
        bags = [name for name in composition["bags"] if name in bag_module]
        modules = sorted({bag_module[name] for name in bags})
        methods = [
            (bag_module[bag], method) for bag in bags for method in bag_methods[bag]
        ]
        method_owners: defaultdict[str, list[str]] = defaultdict(list)
        for owner, method in methods:
            method_owners[method["name"]].append(owner)
        unique_owner = {
            name: owners[0]
            for name, owners in method_owners.items()
            if len(set(owners)) == 1
        }
        edges = [
            (source, unique_owner[call])
            for source, method in methods
            for call in method["calls"]
            if call in unique_owner and unique_owner[call] != source
        ]

        class_fact = classes.get(composition["class_identity"])
        constructor_fields = len(class_fact["constructor_fields"]) if class_fact else 0
        composed_methods = sum(len(bag_methods[name]) for name in bags)
        dependency_graph = {name: set() for name in modules}
        for source, target in edges:
            dependency_graph[source].add(target)
        components = [
            sorted(component)
            for component in strongly_connected_components(dependency_graph)
        ]
        components.sort(key=lambda component: (-len(component), component))
        largest = components[0] if components else []

        context = CompositionContext(
            module,
            composition["class_name"],
            composed_methods,
            constructor_fields,
            modules,
            largest,
            edges,
        )
        findings.extend(DynamicCompositionSizeRule().evaluate(context))
        findings.extend(FeatureDependencyCycleRule().evaluate(context))

    first_path = scripts[0]["path"] if scripts else "."
    findings.extend(ExplicitAnyEscapeRule().evaluate((type_escapes, first_path)))
    return findings


def _css_findings(facts: list[dict[str, Any]]) -> list[Finding]:
    """生成 CSS 语法与精确声明重复候选。"""
    findings: list[Finding] = []
    groups: defaultdict[str, list[tuple[str, dict[str, Any]]]] = defaultdict(list)
    for file_fact in facts:
        if file_fact["language"] != "css":
            continue
        for error in file_fact["errors"]:
            findings.append(
                Finding(
                    code="QG000",
                    severity="critical",
                    confidence="high",
                    path=file_fact["path"],
                    line=1,
                    column=1,
                    message=f"CSS AST 解析失败：{error}",
                    suggestion="修复 CSS 语法后重跑。",
                    source=_SOURCE,
                )
            )
        for rule in file_fact["rules"]:
            if rule["declarations"] >= 3 and rule["normalized"]:
                groups[rule["normalized"]].append((file_fact["path"], rule))

    rule = DuplicateCssDeclarationRule()
    for group in groups.values():
        findings.extend(rule.evaluate(CssDuplicateContext(group)))
    return findings


class _HtmlFacts(HTMLParser):
    """收集 HTML id 定义位置。"""

    def __init__(self) -> None:
        """初始化 HTML id 收集器。

        Returns:
            None。
        """
        super().__init__(convert_charrefs=True)
        self.ids: list[tuple[str, int]] = []

    def handle_starttag(
        self,
        _tag: str,
        attrs: list[tuple[str, str | None]],
    ) -> None:
        """记录开始标签中的 id 属性及其源码行号。

        Args:
            _tag: HTML 标签名称；当前规则不按标签类型分支。
            attrs: 标签属性键值对。

        Returns:
            None。
        """
        for key, value in attrs:
            if key.lower() == "id" and value:
                self.ids.append((value, self.getpos()[0]))


def _html_findings(snapshot: RepositoryAnalysisSnapshot) -> list[Finding]:
    """检查 HTML 文档内重复 id。"""
    findings: list[Finding] = []
    for path in snapshot.language_paths:
        unit = snapshot.language_units[path]
        if unit.language != "html":
            continue
        parser = _HtmlFacts()
        parser.feed(unit.source)
        grouped: defaultdict[str, list[int]] = defaultdict(list)
        for value, line in parser.ids:
            grouped[value].append(line)
        rule = DuplicateHtmlIdRule()
        for value, lines in grouped.items():
            findings.extend(rule.evaluate(HtmlDuplicateContext(path, value, lines)))
    return findings


def _flatten_script_definitions(
    facts: list[dict[str, Any]],
) -> dict[tuple[str, str], dict[str, Any]]:
    """把具名 JS/TS definition 映射为稳定 path/qualname 键。"""
    result: dict[tuple[str, str], dict[str, Any]] = {}
    for file_fact in facts:
        if file_fact["language"] not in SCRIPT_LANGUAGES:
            continue
        for definition in file_fact["definitions"]:
            if definition["name"].startswith("<anonymous@"):
                continue
            item = dict(definition)
            item["lines"] = definition["end_line"] - definition["line"] + 1
            result[(file_fact["path"], definition["qualname"])] = item
    return result


def _script_growth_findings(
    base: dict[tuple[str, str], dict[str, Any]],
    target: dict[tuple[str, str], dict[str, Any]],
) -> list[Finding]:
    """比较既有具名 giant definition 的行数和嵌套定义增长。"""
    findings: list[Finding] = []
    rule = GiantScriptOwnerGrowthRule()
    for key, target_definition in target.items():
        if key not in base:
            continue
        findings.extend(
            rule.evaluate(
                ScriptDeltaContext(
                    key,
                    base[key],
                    target_definition,
                    [],
                )
            )
        )

    return findings


def _script_diff_findings(
    base_facts: list[dict[str, Any]],
    target_facts: list[dict[str, Any]],
    base_index: dict[tuple[str, str], dict[str, Any]] | None = None,
    target_index: dict[tuple[str, str], dict[str, Any]] | None = None,
) -> list[Finding]:
    """检测 giant owner 恶化和同 owner 内 helper laundering。"""
    base = (
        base_index
        if base_index is not None
        else _flatten_script_definitions(base_facts)
    )
    target = (
        target_index
        if target_index is not None
        else _flatten_script_definitions(target_facts)
    )
    findings: list[Finding] = []

    findings.extend(_script_growth_findings(base, target))

    for key, base_definition in base.items():
        if base_definition["lines"] <= 500 and base_definition["nested_defs"] < 50:
            continue
        prefix = f"{key[1]}."
        direct_depth = prefix.count(".")
        before = {
            qualname
            for path, qualname in base
            if path == key[0]
            and qualname.startswith(prefix)
            and qualname.count(".") == direct_depth
        }
        after = {
            qualname
            for path, qualname in target
            if path == key[0]
            and qualname.startswith(prefix)
            and qualname.count(".") == direct_depth
        }
        added = sorted(after - before)
        target_definition = target[key] if key in target else base_definition
        findings.extend(
            NestedHelperGrowthRule().evaluate(
                ScriptDeltaContext(
                    key,
                    base_definition,
                    target_definition,
                    added,
                )
            )
        )
    return findings


def _changed_cpp_paths(
    base: RepositoryAnalysisSnapshot,
    target: RepositoryAnalysisSnapshot,
) -> list[str]:
    """返回相对基线真实变化的 C/C++ 源文件。"""
    return [
        path
        for path in target.language_paths
        if target.language_units[path].language in {"c", "cpp"}
        and (
            path not in base.language_units
            or base.language_units[path].source != target.language_units[path].source
        )
    ]


def _cpp_source_metrics(
    snapshot: RepositoryAnalysisSnapshot, paths: list[str]
) -> dict[str, dict[tuple[str, str], dict[str, Any]]]:
    """按语法作用域匹配唯一函数，不将重载或不完整单元当作新函数。"""
    units = {
        path: snapshot.language_units[path]
        for path in paths
        if path in snapshot.language_units
        and snapshot.language_units[path].language == "cpp"
    }
    if not units:
        return {}
    view = replace(
        snapshot,
        units={},
        language_units=units,
        syntax_candidate_units={},
        unsupported_sources=(),
        script_project_configs={},
        native_project_configs={},
    )
    result: dict[str, dict[tuple[str, str], dict[str, Any]]] = {}
    ambiguous: set[str] = set()
    for fact in project_source_syntax(view, cpp_structure_only=True):
        if fact.raw_kind == "translation_unit":
            result.setdefault(fact.path, {})
        if fact.raw_kind != "function_definition":
            continue
        symbol = f"{fact.scope}.{fact.name}" if fact.scope else fact.name
        key = fact.path, symbol
        rows = result.setdefault(fact.path, {})
        if (
            not fact.name
            or key in rows
            or fact.branch_count is None
            or fact.max_nesting is None
        ):
            ambiguous.add(fact.path)
            continue
        rows[key] = dict(
            path=fact.path,
            symbol=symbol,
            line=fact.line,
            end_line=fact.end_line,
            lines=fact.end_line - fact.line + 1,
            branches=fact.branch_count,
            max_nesting=fact.max_nesting,
            provider=fact.provider,
            source_sha256=fact.source_sha256,
        )
    return {path: rows for path, rows in result.items() if path not in ambiguous}


def _cpp_changed_findings(
    base: RepositoryAnalysisSnapshot,
    target: RepositoryAnalysisSnapshot,
    config: GuardConfig,
    base_materialized_root: Path | None = None,
    target_materialized_root: Path | None = None,
) -> list[Finding]:
    """先比较同源语法事实，预处理和重载歧义留给原生语义提供方。"""
    changed = _changed_cpp_paths(base, target)
    if not changed:
        return []
    source_metrics = [
        _cpp_source_metrics(snapshot, changed) for snapshot in (base, target)
    ]
    old, new = source_metrics
    simple = {path for path in new if path in old or path not in base.language_units}
    base_metrics = {
        key: value for path in simple for key, value in old.get(path, {}).items()
    }
    target_metrics = {key: value for path in simple for key, value in new[path].items()}
    unresolved = [path for path in changed if path not in simple]
    if unresolved:
        compiler = shutil.which("clang++") or shutil.which("clang")
        current_native, available = _cpp_metrics(
            target, unresolved, compiler, target_materialized_root
        )
        previous_native, previous_available = _cpp_metrics(
            base, sorted(available), compiler, base_materialized_root
        )
        base_metrics.update(previous_native)
        target_metrics.update(
            {
                key: value
                for key, value in current_native.items()
                if key[0] in previous_available or key[0] not in base.language_units
            }
        )
    findings: list[Finding] = []
    for key, current in target_metrics.items():
        baseline = base_metrics[key] if key in base_metrics else None
        findings.extend(
            CppChangedComplexityRule().evaluate(
                CppDeltaContext(
                    current,
                    baseline,
                    config,
                )
            )
        )
    return findings


def _clang_location(
    token: str,
    current_file: Path | None,
) -> tuple[Path | None, int | None]:
    """解析 Clang AST location token，并保留 line/col 的当前文件上下文。"""
    value = token.strip()
    if value.startswith("line:"):
        match = re.match(r"line:(\d+):\d+$", value)
        return current_file, int(match.group(1)) if match else None
    if value.startswith("col:"):
        return current_file, None
    match = _LOCATION_RE.match(value)
    if match is None:
        return current_file, None
    prefix = match.group("prefix")
    if prefix.endswith("line"):
        return current_file, int(match.group("line"))
    return _resolve_clang_location_path(prefix), int(match.group("line"))


def clang_line_range(
    range_text: str,
    current_file: Path | None,
) -> tuple[Path | None, int | None, int | None]:
    """解析 Clang AST source range，并保留当前文件上下文。

    Args:
        range_text: Clang 文本 AST ``<...>`` 内的 range 内容。
        current_file: 上一条 location 已解析出的当前源文件。

    Returns:
        解析后的文件、起始行和结束行；单行 ``col`` 终点沿用起始行。
    """
    parts = [part.strip() for part in range_text.split(",", 1)]
    file_path, start = _clang_location(parts[0], current_file)
    if len(parts) == 1:
        return file_path, start, start
    end_file, end = _clang_location(parts[1], file_path)
    if end is None:
        end = start
    return end_file or file_path, start, end


def clang_error_detail(stderr: str, limit: int = 1600) -> str:
    """Keep the actionable tail of a long Clang diagnostic without losing context.

    Args:
        stderr: Complete Clang diagnostic text.
        limit: Maximum number of characters retained in the rendered detail.

    Returns:
        The complete diagnostic when short enough, otherwise a stable head/tail view.
    """
    detail = stderr.strip()
    if len(detail) <= limit:
        return detail
    head = max(200, limit // 4)
    tail = limit - head - len("\n...\n")
    return f"{detail[:head]}\n...\n{detail[-tail:]}"


def cpp_include_directive(source_line: str) -> tuple[str, str] | None:
    """Parse one literal C/C++ include directive without inferring macro semantics.

    Args:
        source_line: One repository-authored source line.

    Returns:
        ``(opener, token)`` for literal quote/angle includes, otherwise ``None``.
    """
    stripped = source_line.lstrip()
    if not stripped.startswith("#"):
        return None
    directive = stripped[1:].lstrip()
    if not directive.startswith("include"):
        return None
    remainder = directive[len("include") :].lstrip()
    if len(remainder) < 3 or remainder[0] not in {'"', "<"}:
        return None
    opener = remainder[0]
    closing = '"' if opener == '"' else ">"
    end = remainder.find(closing, 1)
    if end <= 1:
        return None
    return opener, remainder[1:end].replace("\\", "/")


def cpp_include_roots(
    cpp_units: dict[str, Any],
) -> defaultdict[str, set[str]]:
    """索引仓库内 include 后缀及其可能的本地搜索根。

    Args:
        cpp_units: 以仓库相对路径为键的 C/C++ 源码单元。

    Returns:
        include 后缀到候选搜索根的集合；多个根保留为歧义供解析方拒绝。
    """
    roots_by_token: defaultdict[str, set[str]] = defaultdict(set)
    for relative in cpp_units:
        parts = PurePosixPath(relative).parts
        for start in range(len(parts)):
            token = "/".join(parts[start:])
            prefix = "/".join(parts[:start])
            roots_by_token[token].add(prefix if prefix else ".")
    return roots_by_token


def cpp_resolve_include(
    current: str,
    directive: tuple[str, str],
    cpp_units: dict[str, Any],
    roots_by_token: defaultdict[str, set[str]],
) -> tuple[str | None, str | None]:
    """使用与 Clang 装配相同的本地路径规则解析字面量 include。

    Args:
        current: 包含该指令的仓库相对源码路径。
        directive: 已读取的起始定界符和 include 路径文本。
        cpp_units: 本次快照中的 C/C++ 源码单元。
        roots_by_token: include 后缀对应的候选本地搜索根。

    Returns:
        命中的源码路径与额外搜索根；当前目录命中无需额外根，无法唯一解析时
        两项均为 None。该结果不声明仓库外系统头文件存在或不存在。
    """
    opener, raw_token = directive
    token = posixpath.normpath(raw_token)
    source_parent = PurePosixPath(current).parent.as_posix()
    relative_candidate = posixpath.normpath(posixpath.join(source_parent, token))
    if relative_candidate in cpp_units:
        return relative_candidate, None
    if token in cpp_units:
        return token, "."
    candidates = roots_by_token[token]
    is_bare_angle = opener == "<" and "/" not in token
    if is_bare_angle or len(candidates) != 1:
        return None, None
    include_root = next(iter(candidates))
    resolved = posixpath.normpath(posixpath.join(include_root, token))
    return (resolved, include_root) if resolved in cpp_units else (None, None)


def _cpp_header_consumers(
    snapshot: RepositoryAnalysisSnapshot,
    header_paths: list[str],
) -> dict[str, tuple[str, ...]]:
    """Find authored C++ translation units that transitively include each header."""
    cpp_units = {
        PurePosixPath(path).as_posix(): unit
        for path, unit in snapshot.language_units.items()
        if unit.language in {"c", "cpp"}
    }
    requested = set(header_paths)
    consumer_depths: dict[str, dict[str, int]] = {path: {} for path in requested}
    roots_by_token = cpp_include_roots(cpp_units)
    for translation_unit in sorted(cpp_units):
        if PurePosixPath(translation_unit).suffix not in {".cpp", ".cc", ".cxx"}:
            continue
        pending = [(translation_unit, 0)]
        visited_depth = {translation_unit: 0}
        cursor = 0
        while cursor < len(pending):
            current, depth = pending[cursor]
            cursor += 1
            for source_line in cpp_units[current].source.splitlines():
                directive = cpp_include_directive(source_line)
                if directive is None:
                    continue
                resolved, _include_root = cpp_resolve_include(
                    current, directive, cpp_units, roots_by_token
                )
                if resolved is None:
                    continue
                next_depth = depth + 1
                if resolved in requested:
                    previous = consumer_depths[resolved].get(translation_unit)
                    if previous is None or next_depth < previous:
                        consumer_depths[resolved][translation_unit] = next_depth
                if next_depth < visited_depth.get(resolved, next_depth + 1):
                    visited_depth[resolved] = next_depth
                    pending.append((resolved, next_depth))
    result: dict[str, tuple[str, ...]] = {}
    for path, depths in consumer_depths.items():
        if not depths:
            result[path] = ()
            continue
        nearest = min(depths.values())
        result[path] = tuple(
            sorted(
                translation_unit
                for translation_unit, depth in depths.items()
                if depth == nearest
            )
        )
    return result


def clang_include_args(
    snapshot: RepositoryAnalysisSnapshot,
    root: Path,
    relative_paths: list[str],
) -> dict[str, tuple[str, ...]]:
    """Build deterministic per-translation-unit local include arguments.

    Only repository-authored literal includes participate. Quote includes may
    resolve to one unique local header root; angle includes without a path
    component remain compiler/system owned. Resolution follows only headers
    reachable from the requested translation unit, so an unrelated vendored
    ``include/`` tree cannot shadow system headers for every C++ file.

    Args:
        snapshot: Shared repository source snapshot.
        root: Materialized repository root passed to Clang.
        relative_paths: Translation units that will be parsed.

    Returns:
        Mapping from each requested path to flattened ``-I <dir>`` arguments.
    """
    cpp_units = {
        PurePosixPath(path).as_posix(): unit
        for path, unit in snapshot.language_units.items()
        if unit.language in {"c", "cpp"}
    }
    roots_by_token = cpp_include_roots(cpp_units)

    arguments: dict[str, tuple[str, ...]] = {}
    for requested in relative_paths:
        requested_path = PurePosixPath(requested).as_posix()
        include_directories: set[Path] = set()
        pending = [requested_path] if requested_path in cpp_units else []
        visited: set[str] = set()
        while pending:
            current = pending.pop()
            if current in visited:
                continue
            visited.add(current)
            for source_line in cpp_units[current].source.splitlines():
                directive = cpp_include_directive(source_line)
                if directive is None:
                    continue
                resolved, include_root = cpp_resolve_include(
                    current, directive, cpp_units, roots_by_token
                )
                if resolved is None:
                    continue
                if include_root is not None:
                    include_directories.add((root / include_root).resolve())
                pending.append(resolved)

        flattened = [
            argument
            for include_dir in sorted(include_directories)
            for argument in ("-I", str(include_dir))
        ]
        arguments[requested] = tuple(flattened)
    return arguments


def _ast_node_column(text: str, kinds: tuple[str, ...] | set[str]) -> int:
    """返回 Clang 文本 AST 行中最左侧目标节点列。"""
    positions = [text.find(kind) for kind in kinds]
    valid = [position for position in positions if position >= 0]
    return min(valid, default=-1)


_CLANG_PATH_VALUE_FLAGS = {
    "-I",
    "-isystem",
    "-iquote",
    "-include",
    "-isysroot",
    "--sysroot",
}
_CLANG_OUTPUT_VALUE_FLAGS = {"-o", "-MF", "-MT", "-MQ", "-MJ"}
_CLANG_DROP_FLAGS = {"-c", "-M", "-MM", "-MD", "-MMD", "-MP"}


def _remap_build_path(
    spec: TranslationUnitBuildSpec,
    materialized_root: Path,
    value: str,
) -> str:
    """Remap repository-owned compile paths into the immutable materialized snapshot."""
    relative = repository_path(spec.repository_root, spec.directory, value)
    if relative is None:
        return value
    return str((materialized_root / relative).resolve())


def _clang_semantic_arguments(
    spec: TranslationUnitBuildSpec,
    materialized_root: Path,
    relative_path: str,
    compiler_index: int,
) -> list[str]:
    """Normalize one authored Clang command for AST dumping in a materialized snapshot."""
    command: list[str] = []
    arguments = spec.arguments[compiler_index + 1 :]
    index = 0
    source_added = False
    while index < len(arguments):
        argument = arguments[index]
        if argument in _CLANG_DROP_FLAGS:
            index += 1
            continue
        if argument in _CLANG_OUTPUT_VALUE_FLAGS:
            index += 2
            continue
        if any(
            argument.startswith(prefix) for prefix in ("-o", "-MF", "-MT", "-MQ", "-MJ")
        ):
            index += 1
            continue
        if argument in _CLANG_PATH_VALUE_FLAGS and index + 1 < len(arguments):
            command.extend(
                [
                    argument,
                    _remap_build_path(spec, materialized_root, arguments[index + 1]),
                ]
            )
            index += 2
            continue
        if argument.startswith("-I") and len(argument) > 2:
            command.append(
                "-I" + _remap_build_path(spec, materialized_root, argument[2:])
            )
            index += 1
            continue
        authored_path = repository_path(spec.repository_root, spec.directory, argument)
        if authored_path == relative_path:
            command.append(str((materialized_root / relative_path).resolve()))
            source_added = True
        elif Path(argument).is_absolute():
            command.append(_remap_build_path(spec, materialized_root, argument))
        else:
            command.append(argument)
        index += 1
    if not source_added:
        command.append(str((materialized_root / relative_path).resolve()))
    command.extend(["-fsyntax-only", "-Xclang", "-ast-dump"])
    return command


def clang_ast_invocation(
    spec: TranslationUnitBuildSpec,
    materialized_root: Path,
    relative_path: str,
) -> tuple[list[str], Path] | None:
    """Build a semantic AST invocation from a native-Clang build contract.

    Args:
        spec: Authoritative translation-unit build contract.
        materialized_root: Immutable source snapshot used for semantic extraction.
        relative_path: Repository-relative translation-unit source path.

    Returns:
        Clang AST command and working directory, or ``None`` when the authored build
        contract is not native Clang or the compiler is unavailable.
    """
    if spec.family is not CompilerFamily.CLANG:
        return None
    compiler_index = next(
        (
            index
            for index, argument in enumerate(spec.arguments)
            if argument == spec.compiler
        ),
        None,
    )
    if compiler_index is None:
        return None
    resolved_compiler = (
        shutil.which(spec.compiler)
        if not Path(spec.compiler).is_absolute()
        else spec.compiler
    )
    if resolved_compiler is None or not Path(resolved_compiler).exists():
        return None
    command = [
        str(resolved_compiler),
        *_clang_semantic_arguments(
            spec, materialized_root, relative_path, compiler_index
        ),
    ]
    try:
        relative_cwd = spec.directory.resolve().relative_to(
            spec.repository_root.resolve()
        )
    except ValueError:
        cwd = spec.directory
    else:
        cwd = (materialized_root / relative_cwd).resolve()
        cwd.mkdir(parents=True, exist_ok=True)
    return command, cwd


def exploratory_clang_invocation(
    clang: str | None,
    source: Path,
    root: Path,
    include_args: tuple[str, ...] | list[str],
) -> tuple[list[str], Path] | None:
    """Probe non-authoritative structural facts without inventing build truth.

    The fixed frontend dialect is only a best-effort AST exploration. It does
    not establish the project's native C++ standard, and must not suppress
    missing build contracts (coverage only); native compiler failures stay in execution evidence.

    Args:
        clang: Clang executable supplied by toolchain discovery.
        source: Materialized translation unit to inspect.
        root: Working directory for the syntax tree process.
        include_args: Resolved include paths for structural exploration.

    Returns:
        Clang AST command and working directory, or None without Clang.
    """
    if clang is None:
        return None
    return (
        [
            clang,
            "-std=c++20",
            "-fsyntax-only",
            "-Xclang",
            "-ast-dump",
            *include_args,
            str(source),
        ],
        root,
    )


def _gcc_clang_semantic_spec(
    spec: TranslationUnitBuildSpec,
    clang: str,
) -> TranslationUnitBuildSpec | None:
    """Translate only documented GCC C++20 semantic no-ops into a Clang TU.

    The authored GCC command remains the native build contract. Clang is a separate
    semantic provider; warning switches are omitted because they do not affect AST
    binding, and GCC's redundant ``-fconcepts`` is omitted only when an explicit
    C++20-or-newer ``-std`` contract is present. Every other flag is preserved.
    """
    compiler_index = next(
        (
            index
            for index, argument in enumerate(spec.arguments)
            if argument == spec.compiler
        ),
        None,
    )
    if compiler_index is None:
        return None
    arguments = list(spec.arguments[compiler_index + 1 :])
    standards = [
        argument.removeprefix("-std=")
        for argument in arguments
        if argument.startswith("-std=")
    ]
    if not standards:
        return None
    standard = standards[-1]
    match = re.fullmatch(r"(?:gnu\+\+|c\+\+)(2a|2b|2c|[0-9]{2})", standard)
    if match is None:
        return None
    version = {"2a": 20, "2b": 23, "2c": 26}.get(match.group(1))
    if version is None:
        try:
            version = int(match.group(1))
        except ValueError:
            return None
    translated: list[str] = []
    for argument in arguments:
        if argument == "-fconcepts":
            if version < 20:
                return None
            continue
        if argument.startswith("-W") or argument in {"-pedantic", "-pedantic-errors"}:
            continue
        translated.append(argument)
    return replace(
        spec,
        compiler=clang,
        arguments=tuple([*spec.arguments[:compiler_index], clang, *translated]),
        family=CompilerFamily.CLANG,
    )


def cpp_semantic_invocation(
    relative_path: str,
    materialized_root: Path,
    build_specs: dict[str, TranslationUnitBuildSpec],
    fallback_clang: str | None,
    fallback_include_args: tuple[str, ...] | list[str],
) -> tuple[list[str], Path] | None:
    """Resolve a compiler-backed C++ semantic command without changing native build truth.

    Native Clang commands are consumed unchanged. GCC commands may use the separately
    identified Clang semantic provider only when the authored command declares C++20+
    and the only removed language switch is the GCC-only, C++20-redundant ``-fconcepts``;
    diagnostic-only warning switches are excluded. Unknown flags are never guessed.

    Args:
        relative_path: Repository-relative translation-unit source path.
        materialized_root: Immutable source snapshot used by the provider.
        build_specs: Authoritative compilation-database contracts keyed by TU path.
        fallback_clang: Best-effort provider used only for explicitly exploratory units.
        fallback_include_args: Include arguments for exploratory units without build contracts.

    Returns:
        Semantic-provider command and working directory, or ``None`` when no compatible
        compiler-backed provider is available.
    """
    if relative_path not in build_specs:
        return None
    spec = build_specs[relative_path]
    if spec.family is CompilerFamily.CLANG:
        return clang_ast_invocation(spec, materialized_root, relative_path)
    if spec.family is not CompilerFamily.GCC:
        return None
    clang = shutil.which("clang++") or shutil.which("clang")
    if clang is None:
        return None
    translated = _gcc_clang_semantic_spec(spec, clang)
    if translated is None:
        return None
    return clang_ast_invocation(translated, materialized_root, relative_path)


def _cpp_metric_declaration(
    text: str,
    location_file: Path | None,
    source_path: Path,
    relative_path: str,
) -> tuple[Path | None, dict[str, Any] | None] | None:
    """Decode one Clang function declaration line into a metric record when relevant."""
    declaration = _FUNC_RE.search(text)
    declaration_column = _ast_node_column(text, _CPP_DECL_KINDS)
    if declaration is None or declaration_column < 0:
        return None
    location_file, start, end = clang_line_range(
        declaration.group("range"), location_file
    )
    if location_file != source_path or start is None or end is None:
        return location_file, None
    symbol = f"{declaration.group('name')} {declaration.group('sig')}"
    return location_file, {
        "path": relative_path,
        "line": start,
        "end_line": end,
        "lines": end - start + 1,
        "branches": 0,
        "max_nesting": 0,
        "depth": declaration_column,
        "symbol": symbol,
    }


def _update_cpp_metric_structure(
    text: str, current: dict[str, Any], controls: list[int]
) -> bool:
    """Consume one structural AST line and report whether the current function remains active."""
    structural_kinds = _BRANCH_NODES | _NEST_NODES | {"BinaryOperator"}
    node_column = _ast_node_column(text, structural_kinds)
    if node_column < 0:
        return True
    if node_column <= current["depth"]:
        return False
    while controls and controls[-1] >= node_column:
        controls.pop()
    kind = next(
        (
            candidate
            for candidate in structural_kinds
            if text.find(candidate) == node_column
        ),
        "",
    )
    if kind in _BRANCH_NODES or (
        kind == "BinaryOperator" and ("'&&'" in text or "'||'" in text)
    ):
        current["branches"] += 1
    if kind in _NEST_NODES:
        controls.append(node_column)
        current["max_nesting"] = max(current["max_nesting"], len(controls))
    return True


def _collect_cpp_metric_stream(
    stream: Any,
    relative_path: str,
    source_path: Path,
) -> dict[tuple[str, str], dict[str, Any]]:
    """Collect function metrics from one successful Clang text-AST stream."""
    metrics: dict[tuple[str, str], dict[str, Any]] = {}
    current: dict[str, Any] | None = None
    controls: list[int] = []
    location_file: Path | None = None
    for raw_line in stream:
        text = raw_line.rstrip("\n")
        # Clang emits a file-qualified source location on the first AST node
        # after a file transition, then abbreviates later locations to
        # ``line:``/``col:``.  That first node is often a VarDecl or another
        # non-function node, so file context must be updated independently of
        # function-declaration parsing.
        location = re.search(r"<([^<>]+)>", text)
        if location is not None:
            updated_file, _, _ = clang_line_range(location.group(1), location_file)
            if updated_file is not None:
                location_file = updated_file
        declaration = _cpp_metric_declaration(
            text, location_file, source_path, relative_path
        )
        if declaration is not None:
            location_file, current = declaration
            controls = []
            if current is not None:
                metrics[(relative_path, current["symbol"])] = current
            continue
        if current is not None and not _update_cpp_metric_structure(
            text, current, controls
        ):
            current = None
            controls = []
    return metrics


def _cpp_metric_invocation(
    command: list[str],
    cwd: Path,
    relative_path: str,
    source_path: Path,
) -> dict[tuple[str, str], dict[str, Any]] | None:
    """Run one semantic-provider command and return atomic metrics for a successful TU."""
    process = subprocess.Popen(
        command,
        cwd=cwd,
        text=True,
        encoding="utf-8",
        errors="surrogateescape",
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    register_owned_child_process(process)
    try:
        stream = process.stdout
        if stream is None:
            process.kill()
            process.wait()
            return None
        with stream:
            metrics = _collect_cpp_metric_stream(
                stream, relative_path, source_path.resolve()
            )
        return metrics if process.wait() == 0 else None
    finally:
        unregister_owned_child_process(process)


def _cpp_metrics(
    snapshot: RepositoryAnalysisSnapshot,
    paths: list[str],
    fallback_clang: str | None,
    materialized_root: Path | None = None,
) -> tuple[dict[tuple[str, str], dict[str, Any]], set[str]]:
    """提取 C++ 结构指标，并显式返回语义 provider 可用的 TU。"""
    metrics: dict[tuple[str, str], dict[str, Any]] = {}
    available_paths: set[str] = set()
    temporary = (
        tempfile.TemporaryDirectory(prefix="rqg-cpp-")
        if materialized_root is None
        else None
    )
    try:
        root = materialized_root or Path(temporary.name)
        if temporary is not None:
            for path, unit in snapshot.language_units.items():
                if unit.language in {"c", "cpp"}:
                    destination = root / path
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    destination.write_text(unit.source, encoding="utf-8")
        build_specs = load_compilation_database(snapshot)
        header_paths = [
            path
            for path in paths
            if path not in build_specs
            and PurePosixPath(path).suffix in {".h", ".hpp", ".hh", ".hxx"}
        ]
        header_consumers = _cpp_header_consumers(snapshot, header_paths)
        command_paths = sorted(
            {
                command_path
                for path in paths
                for command_path in (
                    (path,) if path in build_specs else header_consumers.get(path, ())
                )
                if command_path in build_specs
            }
        )
        include_args_by_path = clang_include_args(snapshot, root, command_paths)
        for relative_path in paths:
            source = root / relative_path
            if not source.is_file():
                continue
            command_paths = (
                (relative_path,)
                if relative_path in build_specs
                else tuple(
                    path
                    for path in header_consumers.get(relative_path, ())
                    if path in build_specs
                )
            )
            if not command_paths:
                continue
            contexts: list[dict[tuple[str, str], dict[str, Any]]] = []
            for command_path in command_paths:
                invocation = cpp_semantic_invocation(
                    command_path,
                    root,
                    build_specs,
                    fallback_clang,
                    include_args_by_path[command_path],
                )
                if invocation is None:
                    contexts = []
                    break
                command, cwd = invocation
                collected = _cpp_metric_invocation(command, cwd, relative_path, source)
                if collected is None:
                    contexts = []
                    break
                contexts.append(collected)
            if not contexts or any(context != contexts[0] for context in contexts[1:]):
                continue
            metrics.update(contexts[0])
            available_paths.add(relative_path)
    finally:
        if temporary is not None:
            temporary.cleanup()
    return metrics, available_paths


def _multilang_findings_prepared(
    target: RepositoryAnalysisSnapshot,
    config: GuardConfig,
    base: RepositoryAnalysisSnapshot | None,
    trusted_java_compile: bool,
    target_build_preparation: dict[str, object],
    base_build_preparation: dict[str, object] | None,
    target_materialized_root: Path | None,
    base_materialized_root: Path | None,
) -> tuple[list[Finding], dict[str, Any]]:
    """从已准备的统一源码快照生成 JS/TS/CSS/HTML/C/C++ 结构事实和发现。"""
    snapshots = [target] if base is None else [target, base]
    receipts = []
    facts_by_snapshot = _node_facts_batch(
        snapshots, graph_facts=False, work_receipts=receipts
    )
    target_facts = facts_by_snapshot[0]
    scripts = [item for item in target_facts if item["language"] in SCRIPT_LANGUAGES]
    aggregate = _ScriptAggregateIndex(target.root, "target")
    aggregate.update(target_facts)
    base_aggregate = None
    if base is not None:
        base_aggregate = _ScriptAggregateIndex(target.root, "base")
        base_aggregate.update(facts_by_snapshot[1])
    from .cpp_contracts import cpp_contracts

    findings = _definition_findings(scripts, config, aggregate)
    cpp_reviews, cpp_observations = cpp_contracts(target, config)
    findings.extend(cpp_reviews)
    java_findings, java_method_count = _java_definition_findings(target, config)
    findings.extend(java_findings)
    c_findings, c_function_count = _c_definition_findings(target, config)
    findings.extend(c_findings)
    go_findings, go_function_count = _go_definition_findings(target, config)
    findings.extend(go_findings)
    rust_findings, rust_function_count = _rust_definition_findings(target, config)
    findings.extend(rust_findings)
    findings.extend(_script_architecture_findings(scripts))
    findings.extend(_css_findings(target_facts))
    findings.extend(_html_findings(target))

    if base is not None:
        findings.extend(aggregate.delta_findings(base_aggregate))
        findings.extend(
            _cpp_changed_findings(
                base,
                target,
                config,
                base_materialized_root,
                target_materialized_root,
            )
        )

    findings.sort(
        key=lambda finding: (
            finding.path,
            finding.line,
            finding.column,
            finding.code,
            finding.symbol,
        )
    )
    counts = Counter(unit.language for unit in target.language_units.values())
    counts.update(unit.language for unit in target.syntax_candidate_units.values())
    counts["python"] += len(target.units)
    unsupported_counts = Counter(language for _, language in target.unsupported_sources)
    cpp_build_variants = load_compilation_database_variants(target)
    cpp_build_specs = {
        path: variants[0]
        for path, variants in cpp_build_variants.items()
        if len(variants) == 1
    }
    native_build_discovery = discover_native_build_contracts(target, cpp_build_specs)
    compiler_families = Counter(spec.family.value for spec in cpp_build_specs.values())
    cpp_translation_units = tuple(
        path
        for path in target.language_paths
        if Path(path).suffix.lower() in {".c", ".cpp", ".cc", ".cxx"}
        and target.language_units[path].language in {"c", "cpp"}
        and not any(
            part.lower() in {"3rd_party", "third_party", "vendor", "vendored"}
            for part in PurePosixPath(path).parts[:-1]
        )
    )
    for path in cpp_translation_units:
        unit = target.language_units[path]
        findings.extend(
            ModuleLineLimitRule().evaluate(
                NormalizedModuleSizeContext(
                    path=path,
                    lines=unit.source.count("\n") + 1,
                    config=config,
                    language=unit.language,
                    source=_SOURCE,
                )
            )
        )
    missing_cpp_contracts = tuple(
        path for path in cpp_translation_units if path not in cpp_build_specs
    )
    native_counts: Counter[str] = Counter()
    native_states: dict[str, NativeSyntaxState] = {}
    native_failures: list[dict[str, object]] = []
    native_unavailable: list[str] = []
    # 编译数据库由项目构建系统生成；按原始语言标准和编译器验证，绝不凭文件名猜测 -std。
    for path in cpp_translation_units:
        spec = cpp_build_specs.get(path)
        if spec is None:
            continue
        source = target.root / path
        unit = target.language_units[path]
        if (
            not source.is_file()
            or source.read_text(encoding="utf-8", errors="surrogateescape")
            != unit.source
        ):
            native_unavailable.append(path)
            continue
        result = check_native_syntax(spec)
        native_counts[result.state.value] += 1
        native_states[path] = result.state
        if result.state is NativeSyntaxState.UNAVAILABLE:
            native_unavailable.append(path)
        if result.state is NativeSyntaxState.FAIL:
            # Compiler failures are external execution facts, not static QG
            # violations; preserve diagnosis and scope for explicit review.
            native_failures.append(
                {
                    "path": path,
                    "compiler_family": spec.family.value,
                    "command": result.command,
                    "returncode": result.returncode,
                    "stderr": result.stderr[:4000],
                }
            )
    findings.sort(
        key=lambda finding: (
            finding.path,
            finding.line,
            finding.column,
            finding.code,
            finding.symbol,
        )
    )
    language_coverage = language_coverage_rows(
        target,
        config,
        cpp_translation_units,
        cpp_build_specs,
        native_states,
        target_facts,
    )
    java_compilation = None
    if trusted_java_compile:
        from .relation_graph import RepositoryRelationGraph

        graph = RepositoryRelationGraph(target)
        java_compilation = graph.observe_java_compiler(trusted_compile=True)
    summary = {
        "files": dict(sorted(counts.items())),
        "language_coverage": language_coverage,
        "language_coverage_verdict": language_coverage_verdict(language_coverage),
        "zero_config_native_capabilities": zero_config_native_capabilities(
            target,
            language_coverage,
            cpp_build_specs,
            native_states,
            target_facts,
            java_compilation,
        ),
        "total_files": sum(counts.values()),
        "unsupported_source_candidates": dict(sorted(unsupported_counts.items())),
        "unsupported_source_candidate_files": len(target.unsupported_sources),
        "language_detection_basis": "repository paths and exact suffixes; not runtime/compiler proof",
        "findings": len(findings),
        "java_method_count": java_method_count,
        "c_function_count": c_function_count,
        "go_function_count": go_function_count,
        "rust_function_count": rust_function_count,
        "parser": (
            "bundled TypeScript/PostCSS + HTMLParser + Tree-sitter C/Java/Go/Rust; C/C++ build contract + optional Clang AST"
        ),
        "cpp_build_contracts": len(cpp_build_specs),
        "cpp_multi_target_contracts": {
            path: tuple(
                {
                    "variant_id": compilation_variant_identity(spec),
                    "database": spec.database.relative_to(target.root).as_posix(),
                    "compiler": spec.compiler,
                    "compiler_family": spec.family.value,
                    "arguments": spec.arguments,
                    "semantic_binding": "UNKNOWN",
                }
                for spec in variants
            )
            for path, variants in cpp_build_variants.items()
            if len(variants) > 1
        },
        "cpp_build_systems": native_build_discovery["build_systems"],
        "cpp_build_discovery_state": native_build_discovery["status"],
        "cpp_compiler_families": dict(sorted(compiler_families.items())),
        "cpp_translation_units": len(cpp_translation_units),
        "cpp_missing_native_build_contracts": len(missing_cpp_contracts),
        "cpp_semantic_coverage": "NOT_MEASURED",
        "cpp_contract_observations": cpp_observations,
        "cpp_native_syntax": dict(sorted(native_counts.items())),
        "cpp_native_failures": native_failures,
        "cpp_native_unavailable": len(native_unavailable),
        "cpp_native_unavailable_paths": sorted(native_unavailable),
        "cpp_missing_build_paths": sorted(missing_cpp_contracts),
        "cpp_build_preparation": target_build_preparation,
        "cpp_baseline_build_preparation": base_build_preparation,
    }
    if java_compilation is not None:
        summary["java_compiler_source_set"] = java_compilation
    aggregate.save()
    if base_aggregate is not None:
        base_aggregate.save()
    if (
        scripts
        or base_aggregate is not None
        and any(item["language"] in SCRIPT_LANGUAGES for item in facts_by_snapshot[1])
    ):
        # 工作量回执与确定性的语义报告分离，避免暖态改变 Finding 身份。
        identity = hashlib.sha256(str(target.root.resolve()).encode()).hexdigest()
        receipt = {
            "schema": "rqg.script-work.v1",
            "snapshots": [
                {
                    "label": snapshot.label,
                    "projects": work["projects"],
                    "evaluated_buckets": index.evaluated_buckets,
                }
                for snapshot, work, index in zip(
                    snapshots, receipts, [aggregate, base_aggregate]
                )
            ],
        }
        store_content_bytes(
            private_cache_directory("script-work") / (identity + ".json"),
            json.dumps(receipt, sort_keys=True).encode(),
        )
    return findings, summary


def multilang_findings(
    target: RepositoryAnalysisSnapshot,
    config: GuardConfig,
    base: RepositoryAnalysisSnapshot | None = None,
    trusted_java_compile: bool = False,
) -> tuple[list[Finding], dict[str, Any]]:
    """准备快照自己的 CMake 编译合同，再运行统一多语言生产扫描。

    CMake 生成的数据库只在本次扫描生命周期内有效；基线与目标分别从
    各自快照物化，不能共享当前工作树的构建配置。
    """
    with ExitStack() as stack:
        target, target_preparation, target_root = stack.enter_context(
            prepare_cmake_build_contract(target)
        )
        if base is not None:
            base, base_preparation, base_root = stack.enter_context(
                prepare_cmake_build_contract(base)
            )
        else:
            base_preparation = None
            base_root = None
        return _multilang_findings_prepared(
            target,
            config,
            base,
            trusted_java_compile,
            target_preparation,
            base_preparation,
            target_root,
            base_root,
        )
