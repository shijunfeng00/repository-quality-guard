"""仓库源码/AST 分析快照：一次读取与解析，供多个审计阶段共享。"""

from __future__ import annotations

import ast
import gc
import hashlib
import io
import marshal
import os
import sys
import tempfile
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from fnmatch import fnmatch
from pathlib import Path

from .report_schema import REPORT_FILENAME
from .config import (
    PROJECT_CONFIG_FILES,
    GuardConfig,
    is_test_path,
    private_cache_directory,
)
from .git_utils import run_readonly_git_bytes
from .source_inputs import (
    SourceInput,
    audit_project_config,
    gitlink_source_inputs,
    native_project_config,
    script_project_config,
    source_input,
    source_language,
    source_selection_policy,
    unsupported_source_language,
)
from .worktree_content import (
    WorktreeChanges,
    WorktreeReader,
    WorktreeReadStats,
    git_worktree_paths,
)


@dataclass(slots=True, frozen=True)
class PythonUnit:
    """
    保存单个 Python 文件的源码、AST 与语法错误事实。

    源码解析可按内容与解释器语义跨进程复用；每个快照持有独立 AST，
    消费者对本快照的节点修改不会进入后续快照。该对象不负责规则裁决。
    """

    path: str
    source: str
    tree: ast.Module | None
    syntax_error: tuple[int, int, str] | None = None
    expressions: tuple[ast.expr, ...] | None = field(
        default=None, repr=False, compare=False
    )


@dataclass(slots=True, frozen=True)
class GitIndexInputs:
    """一次捕获的 INDEX 对象身份及同源项目配置。

    records 是 Git 的 NUL 分隔 stage 0 清单；project_configs 只包含其中的
    正式角色配置正文。配置选择和源码分析使用同一记录，不再次读取活动 INDEX。
    """

    records: bytes
    project_configs: dict[str, str]


@dataclass(slots=True, frozen=True)
class LanguageUnit:
    """保存非 Python 源文件的统一源码事实。

    该对象只保存路径、语言与 UTF-8 源码。语言 adapter 必须消费这里的源码，
    不得再次自行读取 Git revision 或工作树，从而保证一个仓库快照只有一个事实 owner。
    """

    path: str
    language: str
    source: str


@dataclass(slots=True, frozen=True)
class RepositoryAnalysisSnapshot:
    """
    保存一个仓库快照中 Python AST 与受支持非 Python 源码的统一事实。

    scanner、接口、架构、语义与语言 adapter 共享该对象，避免重复读取 Git/工作树。
    """

    root: Path
    label: str
    units: dict[str, PythonUnit]
    language_units: dict[str, LanguageUnit] = field(default_factory=dict)
    unsupported_sources: tuple[tuple[str, str], ...] = ()
    syntax_candidate_units: dict[str, LanguageUnit] = field(default_factory=dict)
    script_project_configs: dict[str, str] = field(default_factory=dict)
    native_project_configs: dict[str, str] = field(default_factory=dict)
    inputs: dict[str, SourceInput] = field(default_factory=dict)
    audit_project_configs: dict[str, str] = field(default_factory=dict)
    selection_policy: dict[str, object] = field(default_factory=dict)
    worktree_changes: WorktreeChanges | None = None
    worktree_reads: WorktreeReadStats | None = None
    captured_revision: bool = False

    def is_test_path(self, path: str | Path, project_name: str = "") -> bool:
        """返回本快照已冻结的显式测试或既有非阻断角色。

        Args:
            path: 仓库相对路径。
            project_name: 没有输入清单的旧手工快照所使用的既有 Profile。

        Returns:
            是否应进入测试质量分账；声明测试目录中的辅助代码仍接受测试质量检查。
        """
        item = self.inputs.get(Path(path).as_posix())
        if item is not None:
            return item.role in {"test", "nonblocking"}
        return is_test_path(path, project_name)

    def input_manifest(self) -> dict[str, object]:
        """公开实际源码子集与完整已枚举输入清单，保留覆盖边界。

        Returns:
            包含 schema 标识、各输入路径及其来源信息的字典。
        """
        rows = {path: self.inputs[path].to_dict() for path in sorted(self.inputs)}
        return {
            "schema": "rqg.source-inputs.v1",
            "root": str(self.root),
            "snapshot": self.label,
            "selection_policy": dict(self.selection_policy),
            "content_identity": "sha256 of captured UTF-8 source; null means not read",
            "source_paths": sorted({*self.units, *self.language_units}),
            "syntax_candidate_paths": sorted(self.syntax_candidate_units),
            "unsupported_paths": [path for path, _language in self.unsupported_sources],
            "project_config_paths": sorted(
                {
                    *self.script_project_configs,
                    *self.native_project_configs,
                    *self.audit_project_configs,
                }
            ),
            "files": rows,
            "counts": {
                role: sum(item.role == role for item in self.inputs.values())
                for role in sorted({item.role for item in self.inputs.values()})
            },
        }

    @property
    def paths(self) -> tuple[str, ...]:
        """
        返回稳定排序的仓库相对 Python 路径。

        Returns:
            按字典序排列的仓库相对路径元组。
        """
        return tuple(sorted(self.units))

    @property
    def language_paths(self) -> tuple[str, ...]:
        """返回稳定排序的非 Python 源码路径。"""
        return tuple(sorted(self.language_units))

    def unit(self, relative: str) -> PythonUnit | None:
        """
        按仓库相对路径返回单文件解析单元。

        Args:
            relative: 仓库相对 Python 文件路径。

        Returns:
            路径存在时返回解析单元；不属于当前分析范围时返回 None。
        """
        return self.units[relative] if relative in self.units else None

    def sources(self) -> dict[str, str]:
        """
        返回路径到源码文本的稳定映射副本。

        Returns:
            按稳定路径集合构造的源码映射。
        """
        return {path: self.units[path].source for path in self.paths}

    def trees(self) -> dict[str, ast.Module]:
        """
        返回仅包含语法有效模块的路径到 AST 映射。

        Returns:
            语法解析成功文件的 AST 映射。
        """
        return {
            path: unit.tree
            for path in self.paths
            if (unit := self.units[path]).tree is not None
        }


_PYTHON_PARSE_SCHEMA = "rqg.python-parse.v4"
_PYTHON_PARSE_MAGIC = b"RQG-PYTHON-PARSE\0"
PYTHON_PARSER_IDENTITY = repr(
    (
        _PYTHON_PARSE_SCHEMA,
        sys.implementation.name,
        sys.implementation.cache_tag,
        tuple(sys.version_info),
        sys.flags.optimize,
        "exec",
        True,
        None,
    )
).encode("utf-8")
_AST_CACHE_TYPES = {
    node_type.__name__: node_type
    for node_type in (
        ast.Module,
        ast.FunctionDef,
        ast.AsyncFunctionDef,
        ast.ClassDef,
        ast.Return,
        ast.Delete,
        ast.Assign,
        ast.AugAssign,
        ast.AnnAssign,
        ast.For,
        ast.AsyncFor,
        ast.While,
        ast.If,
        ast.With,
        ast.AsyncWith,
        ast.Match,
        ast.Raise,
        ast.Try,
        ast.TryStar,
        ast.Assert,
        ast.Import,
        ast.ImportFrom,
        ast.Global,
        ast.Nonlocal,
        ast.Expr,
        ast.Pass,
        ast.Break,
        ast.Continue,
        ast.BoolOp,
        ast.NamedExpr,
        ast.BinOp,
        ast.UnaryOp,
        ast.Lambda,
        ast.IfExp,
        ast.Dict,
        ast.Set,
        ast.ListComp,
        ast.SetComp,
        ast.DictComp,
        ast.GeneratorExp,
        ast.Await,
        ast.Yield,
        ast.YieldFrom,
        ast.Compare,
        ast.Call,
        ast.FormattedValue,
        ast.JoinedStr,
        ast.Constant,
        ast.Attribute,
        ast.Subscript,
        ast.Starred,
        ast.Name,
        ast.List,
        ast.Tuple,
        ast.Slice,
        ast.Load,
        ast.Store,
        ast.Del,
        ast.And,
        ast.Or,
        ast.Add,
        ast.Sub,
        ast.Mult,
        ast.MatMult,
        ast.Div,
        ast.Mod,
        ast.Pow,
        ast.LShift,
        ast.RShift,
        ast.BitOr,
        ast.BitXor,
        ast.BitAnd,
        ast.FloorDiv,
        ast.Invert,
        ast.Not,
        ast.UAdd,
        ast.USub,
        ast.Eq,
        ast.NotEq,
        ast.Lt,
        ast.LtE,
        ast.Gt,
        ast.GtE,
        ast.Is,
        ast.IsNot,
        ast.In,
        ast.NotIn,
        ast.comprehension,
        ast.ExceptHandler,
        ast.arguments,
        ast.arg,
        ast.keyword,
        ast.alias,
        ast.withitem,
        ast.match_case,
        ast.MatchValue,
        ast.MatchSingleton,
        ast.MatchSequence,
        ast.MatchMapping,
        ast.MatchClass,
        ast.MatchStar,
        ast.MatchAs,
        ast.MatchOr,
        ast.TypeIgnore,
    )
}
_AST_POSITIONED_TYPES = (
    ast.stmt,
    ast.expr,
    ast.excepthandler,
    ast.pattern,
    ast.arg,
    ast.keyword,
    ast.alias,
)
if sys.version_info >= (3, 12):
    _AST_CACHE_TYPES.update(
        {
            "TypeAlias": ast.TypeAlias,
            "TypeVar": ast.TypeVar,
            "ParamSpec": ast.ParamSpec,
            "TypeVarTuple": ast.TypeVarTuple,
        }
    )
    _AST_POSITIONED_TYPES += (ast.type_param,)
if sys.version_info >= (3, 14):
    _AST_CACHE_TYPES.update(
        {"TemplateStr": ast.TemplateStr, "Interpolation": ast.Interpolation}
    )


def _encode_python_tree(tree: ast.Module, expressions: list[ast.expr]) -> tuple:
    """由公开字段遍历 API 生成后序纯数据节点，保留共享叶节点及声明的源码位置。"""
    positions = {}
    rows = []
    pending = [(tree, False)]
    while pending:
        node, expanded = pending.pop()
        if node in positions:
            continue
        if not expanded:
            pending.append((node, True))
            pending.extend((child, False) for child in ast.iter_child_nodes(node))
            continue
        scalars = {}
        edges = []
        list_edges = []
        for name, value in ast.iter_fields(node):
            if isinstance(value, ast.AST):
                edges.append((name, positions[value]))
            elif type(value) is list and any(
                isinstance(item, ast.AST) for item in value
            ):
                list_edges.append(
                    (
                        name,
                        [
                            positions[item] if item is not None else None
                            for item in value
                        ],
                    )
                )
            else:
                scalars[name] = value
        if isinstance(node, _AST_POSITIONED_TYPES):
            scalars.update(
                lineno=node.lineno,
                col_offset=node.col_offset,
                end_lineno=node.end_lineno,
                end_col_offset=node.end_col_offset,
            )
        if isinstance(node, ast.expr):
            expressions.append(node)
        positions[node] = len(rows)
        rows.append((type(node).__name__, scalars, edges, list_edges))
    return tuple(rows)


def _decode_python_tree(payload: tuple) -> tuple[ast.Module, tuple[ast.expr, ...]]:
    """按后序数据调用显式注册的标准 AST 构造器；内部合同错误直接传播。"""
    nodes = []
    for kind, fields, edges, list_edges in payload:
        fields.update((name, nodes[target]) for name, target in edges)
        for name, targets in list_edges:
            fields[name] = [
                nodes[target] if target is not None else None for target in targets
            ]
        nodes.append(_AST_CACHE_TYPES[kind](**fields))
    tree = nodes[-1]
    if type(tree) is not ast.Module:
        raise ValueError("Python 解析缓存根节点不是 Module")
    return tree, tuple(node for node in nodes if isinstance(node, ast.expr))


def _cached_python_parse(
    raw: bytes, key: str
) -> (
    tuple[ast.Module | None, tuple[int, int, str] | None, tuple[ast.expr, ...] | None]
    | None
):
    """先验证私有 payload 摘要，再核对源码/parser 身份；损坏与旧格式均重建。

    摘要用于发现缓存损坏；它不认证能够同时改写私有 payload 与摘要的同 UID 对手。
    """
    offset = len(_PYTHON_PARSE_MAGIC) + hashlib.sha256().digest_size
    if not raw.startswith(_PYTHON_PARSE_MAGIC) or len(raw) < offset:
        return None
    body = memoryview(raw)[offset:]
    if hashlib.sha256(body).digest() != raw[len(_PYTHON_PARSE_MAGIC) : offset]:
        return None
    try:
        payload = marshal.loads(body)
    except (EOFError, ValueError):
        return None
    if type(payload) is not tuple or len(payload) != 3 or payload[0] != key:
        return None
    encoded, error = payload[1:]
    if type(encoded) is tuple and error is None:
        tree, expressions = _decode_python_tree(encoded)
        return tree, None, expressions
    if encoded is None and type(error) is tuple and len(error) == 3:
        line, column, message = error
        if type(line) is int and type(column) is int and type(message) is str:
            return None, error, None
    raise ValueError("已核验的 Python 解析缓存不符合内部事实合同")


def store_content_bytes(path: Path, payload: bytes) -> None:
    """原子保存派生解析事实；崩溃丢失或截断的缓存由内容 owner 重新构造。

    Args:
        path: 已定位到私有缓存目录的目标文件。
        payload: 已封装的不可变内容字节。
    Returns:
        无返回值，完整写入后原子替换目标。
    """
    descriptor, filename = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    temporary = Path(filename)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _parse_unit(path: str, source: str) -> PythonUnit:
    """解析单文件源码并保留与现有扫描器一致的语法错误位置。"""
    try:
        tree = ast.parse(source, filename=path, type_comments=True)
    except SyntaxError as error:
        return PythonUnit(
            path=path,
            source=source,
            tree=None,
            syntax_error=(error.lineno or 1, error.offset or 1, error.msg),
        )
    return PythonUnit(path=path, source=source, tree=tree)


_AST_RESTORE_LOCK = threading.RLock()


@contextmanager
def _ast_restore_scope():
    """仅在纯内存 AST 批次还原期间暂缓循环 GC，并保留进入前的启用状态。

    锁在修改进程 GC 状态前获取，使同进程并发与重入都有同一生命周期 Owner。
    读取缓存、源码解析及原子写盘都在该范围外完成。
    """
    with _AST_RESTORE_LOCK:
        collecting = gc.isenabled()
        if collecting:
            gc.disable()
        try:
            yield
        finally:
            if collecting:
                gc.enable()


def python_units(sources: dict[str, str]) -> dict[str, PythonUnit]:
    """批量加载内容事实，在单个快照内为每个路径重建独立的 AST。

    Args:
        sources: 相对路径到已捕获源码的映射。
    Returns:
        各相对路径独立持有的语法单元及解析失败信息。
    """
    keys: dict[str, str] = {}
    entries: dict[str, tuple[Path, bytes | None]] = {}
    for relative, source in sources.items():
        key = hashlib.sha256(
            PYTHON_PARSER_IDENTITY + b"\0" + source.encode("utf-8")
        ).hexdigest()
        keys[relative] = key
        if key in entries:
            continue
        directory = private_cache_directory(Path("python-content") / key[:2])
        path = directory / (key + ".bin")
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            raw = None
        entries[key] = path, raw
    units: dict[str, PythonUnit] = {}
    missing: dict[str, list[str]] = {}
    with _ast_restore_scope():
        for relative, source in sources.items():
            key = keys[relative]
            _path, raw = entries[key]
            cached = _cached_python_parse(raw, key) if raw is not None else None
            if cached is None:
                missing.setdefault(key, []).append(relative)
            else:
                units[relative] = PythonUnit(relative, source, *cached)
    pending: dict[str, bytes] = {}
    for key, paths in missing.items():
        relative = paths[0]
        unit = _parse_unit(relative, sources[relative])
        expressions = []
        encoded = (
            _encode_python_tree(unit.tree, expressions)
            if unit.tree is not None
            else None
        )
        units[relative] = replace(unit, expressions=tuple(expressions))
        body = marshal.dumps((key, encoded, unit.syntax_error))
        pending[key] = _PYTHON_PARSE_MAGIC + hashlib.sha256(body).digest() + body
    with _ast_restore_scope():
        for key, paths in missing.items():
            for relative in paths[1:]:
                cached = _cached_python_parse(pending[key], key)
                if cached is None:
                    raise RuntimeError("本次生成的 Python 解析事实无法还原")
                units[relative] = PythonUnit(relative, sources[relative], *cached)
    for key, payload in pending.items():
        store_content_bytes(entries[key][0], payload)
    return {path: units[path] for path in sources}


def worktree_analysis_snapshot(
    root: Path, config: GuardConfig, include_syntax_candidates: bool = False
) -> RepositoryAnalysisSnapshot:
    """
    一次读取当前工作树受支持源码，并解析 Python AST。

    Args:
        root: Git 工作树根目录。
        config: 当前扫描配置。
        include_syntax_candidates: 显式收集 Java/Rust 源码候选，仅用于语法观察。

    Returns:
        WORKTREE 对应的统一源码与 AST 快照。
    """
    paths, index_records = git_worktree_paths(root)
    python_sources: dict[str, str] = {}
    language_units: dict[str, LanguageUnit] = {}
    unsupported: list[tuple[str, str]] = []
    candidates: dict[str, LanguageUnit] = {}
    project_configs: dict[str, str] = {}
    native_configs: dict[str, str] = {}
    audit_configs: dict[str, str] = {}
    inputs = gitlink_source_inputs(root, config, records=index_records)
    with WorktreeReader(root) as reader:
        for relative in paths:
            if relative == REPORT_FILENAME or relative in inputs:
                continue
            status = reader.inspect(relative)
            boundary = ""
            if status is None:
                boundary = "missing"
            elif not status.regular:
                boundary = "non_regular" if status.directory else "missing"
            inputs[relative] = source_input(relative, config, boundary=boundary)
            if boundary:
                continue
            language = source_language(relative, config)
            is_project_config = script_project_config(relative, config)
            is_native_config = native_project_config(relative, config)
            is_audit_config = audit_project_config(relative)
            candidate_language = ""
            if not language:
                candidate_language = unsupported_source_language(relative, config)
                if candidate_language:
                    unsupported.append((relative, candidate_language))
                if not (is_project_config or is_native_config or is_audit_config) and (
                    not include_syntax_candidates
                    or candidate_language not in {"java", "rust"}
                ):
                    continue
            _, content = reader.read(relative, status, include_body=True)
            if content is None:
                raise RuntimeError(f"没有捕获到工作树源码: {relative}")
            try:
                # Preserve the universal-newline semantics of Path.read_text.
                source = (
                    content.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
                )
            except UnicodeDecodeError as error:
                raise RuntimeError(f"源码不是 UTF-8: {relative}") from error
            inputs[relative] = source_input(relative, config, source)
            if is_audit_config:
                audit_configs[relative] = source
            elif is_native_config:
                native_configs[relative] = source
            elif is_project_config:
                project_configs[relative] = source
            elif candidate_language:
                candidates[relative] = LanguageUnit(
                    relative, candidate_language, source
                )
            elif language == "python":
                python_sources[relative] = source
            else:
                language_units[relative] = LanguageUnit(relative, language, source)
        changes = reader.update_manifest(
            f"analysis:{include_syntax_candidates}",
            {
                relative: "|".join(
                    (item.role, item.sha256 or "", item.git_object or "")
                )
                for relative, item in inputs.items()
                if item.role != "missing"
            },
        )
    return RepositoryAnalysisSnapshot(
        root.resolve(),
        "WORKTREE",
        python_units(python_sources),
        language_units,
        tuple(sorted(unsupported)),
        candidates,
        project_configs,
        native_configs,
        inputs,
        audit_configs,
        source_selection_policy(config),
        changes,
        reader.stats,
    )


def directory_inputs(
    root: Path, config: GuardConfig
) -> tuple[dict[str, SourceInput], list[Path]]:
    """Collect the exact directory boundaries and file candidates for CURRENT.

    Directory audits include Git-ignored files. Their source manifest also records
    excluded and nested trees even when no file under them is read.

    Args:
        root: Repository or directory to enumerate.
        config: Effective source selection policy.
    Returns:
        Boundary records and candidate paths in snapshot order.
    """
    inputs: dict[str, SourceInput] = {}
    candidates_paths: list[Path] = []
    subtree_excludes = tuple(
        pattern for pattern in config.exclude if pattern.endswith("/**")
    )
    for current, directories, filenames in os.walk(root, followlinks=False):
        parent = Path(current)
        descend = []
        for name in directories:
            child = parent / name
            relative = child.relative_to(root).as_posix()
            if relative in inputs:
                continue
            if (child / ".git").exists():
                inputs[relative] = source_input(
                    relative, config, boundary="nested_repository"
                )
            elif any(fnmatch(relative + "/", pattern) for pattern in subtree_excludes):
                inputs[relative + "/"] = source_input(
                    relative + "/", config, boundary="excluded_subtree"
                )
            else:
                descend.append(name)
        directories[:] = descend
        candidates_paths.extend(parent / filename for filename in filenames)
    return inputs, sorted(candidates_paths)


def directory_analysis_snapshot(
    root: Path, config: GuardConfig, include_syntax_candidates: bool = False
) -> RepositoryAnalysisSnapshot:
    """
    一次读取普通目录中的受支持源码，并解析 Python AST。

    Args:
        root: 待读取的普通目录根路径。
        config: 当前扫描配置。
        include_syntax_candidates: 显式收集 Java/Rust 源码候选，仅用于语法观察。

    Returns:
        DIRECTORY 对应的统一源码与 AST 快照。
    """
    python_sources: dict[str, str] = {}
    language_units: dict[str, LanguageUnit] = {}
    unsupported: list[tuple[str, str]] = []
    candidates: dict[str, LanguageUnit] = {}
    project_configs: dict[str, str] = {}
    native_configs: dict[str, str] = {}
    audit_configs: dict[str, str] = {}
    inputs, candidates_paths = directory_inputs(root, config)
    for candidate in candidates_paths:
        if not candidate.is_file():
            continue
        relative = candidate.relative_to(root).as_posix()
        if relative == REPORT_FILENAME:
            continue
        inputs[relative] = source_input(relative, config)
        language = source_language(relative, config)
        is_project_config = script_project_config(relative, config)
        is_native_config = native_project_config(relative, config)
        is_audit_config = audit_project_config(relative)
        candidate_language = ""
        if not language:
            candidate_language = unsupported_source_language(relative, config)
            if candidate_language:
                unsupported.append((relative, candidate_language))
            if not (is_project_config or is_native_config or is_audit_config) and (
                not include_syntax_candidates
                or candidate_language
                not in {
                    "java",
                    "rust",
                }
            ):
                continue
        try:
            source = candidate.read_text(encoding="utf-8")
        except UnicodeDecodeError as error:
            raise RuntimeError(f"源码不是 UTF-8: {relative}") from error
        inputs[relative] = source_input(relative, config, source)
        if is_audit_config:
            audit_configs[relative] = source
        elif is_native_config:
            native_configs[relative] = source
        elif is_project_config:
            project_configs[relative] = source
        elif candidate_language:
            candidates[relative] = LanguageUnit(relative, candidate_language, source)
        elif language == "python":
            python_sources[relative] = source
        else:
            language_units[relative] = LanguageUnit(relative, language, source)
    return RepositoryAnalysisSnapshot(
        root.resolve(),
        "DIRECTORY",
        python_units(python_sources),
        language_units,
        tuple(sorted(unsupported)),
        candidates,
        project_configs,
        native_configs,
        inputs,
        audit_configs,
        source_selection_policy(config),
    )


def _git_entries(records: bytes, indexed: bool) -> list[tuple[str, str, str]]:
    """读取 Git 的 NUL 分隔对象记录，保留特殊文件名及唯一 stage 0 约束。"""
    entries = []
    paths = set()
    for record in records.split(b"\0"):
        if not record:
            continue
        metadata, raw_path = record.split(b"\t", 1)
        fields = metadata.decode("ascii").split()
        relative = raw_path.decode("utf-8", errors="surrogateescape")
        if indexed and fields[2] != "0":
            raise RuntimeError(f"Git INDEX 输入尚未解决合并：{relative}")
        if relative in paths:
            raise RuntimeError(f"Git 快照输入路径重复：{relative}")
        paths.add(relative)
        entries.append((relative, fields[0], fields[1] if indexed else fields[2]))
    return entries


def _git_blob_digest(content: bytes, object_id: str) -> str:
    """按 Git 对象的长度前缀和已选哈希算法验证缓存正文。"""
    algorithm = {40: "sha1", 64: "sha256"}[len(object_id)]
    digest = hashlib.new(algorithm)
    digest.update(b"blob " + str(len(content)).encode("ascii") + b"\0")
    digest.update(content)
    return digest.hexdigest()


def _git_blob_contents(root: Path, object_ids: tuple[str, ...]) -> dict[str, bytes]:
    """复用不可变 blob 正文，仅将未缓存对象交给一次 cat-file --batch。"""
    result = {}
    missing = {}
    for object_id in dict.fromkeys(object_ids):
        directory = private_cache_directory(Path("git-blobs") / object_id[:2])
        path = directory / object_id
        try:
            content = path.read_bytes()
        except FileNotFoundError:
            missing[object_id] = path
            continue
        if _git_blob_digest(content, object_id) == object_id:
            result[object_id] = content
        else:
            missing[object_id] = path
    if not missing:
        return result
    completed = run_readonly_git_bytes(
        root,
        ("cat-file", "--batch"),
        input_data="".join(object_id + "\n" for object_id in missing).encode("ascii"),
    )
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"无法批量读取 Git 源码对象：{detail}")
    stream = io.BytesIO(completed.stdout)
    for object_id, path in missing.items():
        header = stream.readline().decode("ascii").rstrip("\n").split()
        if len(header) != 3 or header[:2] != [object_id, "blob"]:
            raise RuntimeError(f"Git 源码对象缺失或类型不符：{object_id}")
        content = stream.read(int(header[2]))
        if stream.read(1) != b"\n" or _git_blob_digest(content, object_id) != object_id:
            raise RuntimeError(f"Git 源码对象正文不完整：{object_id}")
        result[object_id] = content
        store_content_bytes(path, content)
    if stream.read(1):
        raise RuntimeError("Git 源码对象批响应含未声明内容")
    return result


def capture_index_inputs(root: Path) -> GitIndexInputs:
    """一次捕获 INDEX 对象身份和同源项目配置，供角色选择及后续源码分析共同消费。

    Args:
        root: 待审 Git 工作树根目录。

    Returns:
        唯一 stage 0 对象记录及其中的项目配置正文；后续工作树或 INDEX 修改不改变它。
    """
    listed = run_readonly_git_bytes(root, ("ls-files", "--stage", "-z"))
    if listed.returncode != 0:
        detail = listed.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(detail or "无法读取固定 Git INDEX")
    configs = [
        (relative, object_id)
        for relative, mode, object_id in _git_entries(listed.stdout, True)
        if relative in PROJECT_CONFIG_FILES and mode != "160000"
    ]
    blobs = _git_blob_contents(
        root, tuple(object_id for _relative, object_id in configs)
    )
    return GitIndexInputs(
        listed.stdout,
        {relative: blobs[object_id].decode("utf-8") for relative, object_id in configs},
    )


def _git_analysis_snapshot(
    root: Path,
    label: str,
    config: GuardConfig,
    records: bytes,
    indexed: bool,
    include_syntax_candidates: bool,
) -> RepositoryAnalysisSnapshot:
    """从一次固定 Git 对象清单和共享 blob 正文构造完整源码快照。"""
    inputs = gitlink_source_inputs(
        root,
        config,
        None if indexed else label,
        require_merged_index=indexed,
        records=records,
    )
    unsupported = []
    selected = []
    for relative, mode, object_id in _git_entries(records, indexed):
        if (
            relative == REPORT_FILENAME
            or relative in inputs
            or (not indexed and mode not in {"100644", "100755"})
        ):
            continue
        inputs[relative] = source_input(relative, config)
        language = source_language(relative, config)
        is_project_config = script_project_config(relative, config)
        is_native_config = native_project_config(relative, config)
        is_audit_config = audit_project_config(relative)
        candidate_language = ""
        if not language:
            candidate_language = unsupported_source_language(relative, config)
            if candidate_language:
                unsupported.append((relative, candidate_language))
            if not (is_project_config or is_native_config or is_audit_config) and (
                not include_syntax_candidates
                or candidate_language not in {"java", "rust"}
            ):
                continue
        selected.append(
            (
                relative,
                object_id,
                language,
                candidate_language,
                is_audit_config,
                is_native_config,
                is_project_config,
            )
        )
    blobs = _git_blob_contents(root, tuple(row[1] for row in selected))
    python_sources = {}
    language_units = {}
    candidates = {}
    project_configs = {}
    native_configs = {}
    audit_configs = {}
    for (
        relative,
        object_id,
        language,
        candidate_language,
        is_audit_config,
        is_native_config,
        is_project_config,
    ) in selected:
        try:
            source = blobs[object_id].decode("utf-8")
        except UnicodeDecodeError as error:
            raise RuntimeError(f"源码不是 UTF-8: {relative}") from error
        inputs[relative] = source_input(relative, config, source)
        if is_audit_config:
            audit_configs[relative] = source
            continue
        if is_native_config:
            native_configs[relative] = source
            continue
        if is_project_config:
            project_configs[relative] = source
            continue
        if candidate_language:
            candidates[relative] = LanguageUnit(relative, candidate_language, source)
            continue
        if language == "python":
            python_sources[relative] = source
            continue
        language_units[relative] = LanguageUnit(relative, language, source)
    return RepositoryAnalysisSnapshot(
        root.resolve(),
        label,
        python_units(python_sources),
        language_units,
        tuple(sorted(unsupported)),
        candidates,
        project_configs,
        native_configs,
        inputs,
        audit_configs,
        source_selection_policy(config),
        captured_revision=not indexed,
    )


def revision_analysis_snapshot(
    root: Path,
    revision: str,
    config: GuardConfig,
    include_syntax_candidates: bool = False,
) -> RepositoryAnalysisSnapshot:
    """读取不可变 Git 树及其所需 blob，复用跨提交相同内容的源码与解析事实。

    Args:
        root: Git 工作树根目录。
        revision: 已解析或可解析的 Git revision。
        config: 当前扫描配置。
        include_syntax_candidates: 显式收集 Java/Rust 源码候选，仅用于语法观察。

    Returns:
        指定 revision 对应的统一源码与 AST 快照。
    """
    resolved = run_readonly_git_bytes(
        root, ("rev-parse", "--verify", f"{revision}^{{tree}}")
    )
    if resolved.returncode != 0:
        detail = resolved.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(detail or f"无法解析 Git 快照：{revision}")
    tree = resolved.stdout.decode("ascii").strip()
    listed = run_readonly_git_bytes(root, ("ls-tree", "-r", "-z", tree))
    if listed.returncode != 0:
        detail = listed.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(detail or f"无法读取 Git 快照：{revision}")
    return _git_analysis_snapshot(
        root, revision, config, listed.stdout, False, include_syntax_candidates
    )


def index_analysis_snapshot(
    root: Path,
    config: GuardConfig,
    include_syntax_candidates: bool = False,
    *,
    inputs: GitIndexInputs | None = None,
) -> RepositoryAnalysisSnapshot:
    """从一次固定 INDEX 身份批量读取所需 blob，供 staged 审计共同消费。

    Args:
        root: Git 工作树根目录。
        config: 当前扫描配置。
        include_syntax_candidates: 显式收集 Java/Rust 源码候选，仅用于语法观察。
        inputs: 已在配置选择前捕获的 INDEX；省略时由此入口捕获一次。

    Returns:
        INDEX 对应的统一源码与 AST 快照。
    """
    captured = inputs if inputs is not None else capture_index_inputs(root)
    return _git_analysis_snapshot(
        root, "INDEX", config, captured.records, True, include_syntax_candidates
    )
