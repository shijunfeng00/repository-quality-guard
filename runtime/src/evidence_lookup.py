"""查询权威 QG 修复规则和同一源码快照的静态仓库调用证据。"""

from __future__ import annotations

import argparse
import ast
import contextvars
import hashlib
import itertools
import os
import json
import queue
import subprocess
import sys
import tempfile
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator, TextIO

from .config import (
    get_graph_cli_executable,
    private_cache_directory,
    runtime_cache_root,
    graph_cache_key,
    trace_cache_enabled,
)
from .trace_cache import TraceCache
from .native_audit import CURRENT_IMAGE, AuditImage
from .process_lifecycle import (
    register_owned_child_process,
    unregister_owned_child_process,
)

ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class GraphQueryResult:
    """Validated result from one Rust Graph operation.

    The record payload remains in the native schema while identity, coverage,
    provider provenance, and diagnostics stay available to every consumer.
    """

    operation: str
    native_schema: str
    snapshot: dict[str, object]
    provider_run: dict[str, object]
    records: tuple[dict[str, object], ...]
    coverage: dict[str, object]
    diagnostics: tuple[dict[str, object], ...]
    status: str
    native_document: dict[str, object] | None = None

    @property
    def call_limit_reached(self) -> bool:
        """识别原生明确回执的关系数量截断，保留用户请求的有界 OPEN。

        Returns:
            原生数量限制和实际截断计数同时匹配时为 True；不描述求解成功。
        """
        termination = self.provider_run.get("termination")
        query = self.coverage.get("query")
        return (
            self.operation == "calls"
            and isinstance(termination, dict)
            and termination.get("status") == "budget_exhausted"
            and termination.get("reason") == "call_relation_limit"
            and isinstance(query, dict)
            and type(query.get("targets_truncated")) is int
            and query["targets_truncated"] > 0
        )

    @property
    def query_failed(self) -> bool:
        """识别实际失败或中断；正常的开放覆盖不等于执行失败。

        原生顶层状态、ProviderRun 与 query termination 必须共同保留。
        已获得的正向 Witness 仍可读取，但不能用零退出码代签失败的查询。

        Returns:
            原生执行失败、取消、预算中断或 panic；合法关系数量截断除外。
        """
        failed = {
            "error",
            "failed",
            "cancelled",
            "budget_exhausted",
            "query_stopped",
            "exceeded_budget",
            "site_budget_exceeded",
        }
        states = [self.status.lower()]
        for termination in (
            self.provider_run.get("termination"),
            self.coverage.get("query_termination"),
            self.coverage.get("termination"),
        ):
            if isinstance(termination, dict):
                if (
                    self.call_limit_reached
                    and termination.get("status") == "budget_exhausted"
                    and termination.get("reason") == "call_relation_limit"
                ):
                    continue
                states.append(termination.get("status"))
        if self.native_document is not None:
            states.append(self.native_document["status"])
        native = self.coverage.get("native_semantics")
        native_stopped = False
        if isinstance(native, dict):
            native_stopped = native.get("query_stopped") is True
            states.append(native.get("outcome"))
        return (
            any(isinstance(state, str) and state in failed for state in states)
            or bool(self.coverage.get("provider_panics"))
            or self.coverage.get("query_stopped") is True
            or native_stopped
        )


def native_source_bytes(
    root: Path,
    result: GraphQueryResult,
    selected: set[str],
    *,
    language: str | None = None,
    source_reader: Callable[[str], bytes] | None = None,
) -> dict[str, bytes]:
    """读取原生声明源码，并用第二次 Graph 快照确认读取期间身份未变。

    Graph 是 SourceSnapshot 身份的唯一所有者。消费端不复制 Rust 的快照
    序列化协议，而是比较两次独立原生查询的 SHA256；只有整个 Workspace
    身份保持一致，才接受两次查询之间读取的源码字节。

    Args:
        root: Source root owned by the Graph query.
        result: Initial declarations response with full source inventory.
        selected: Source paths whose bytes the caller needs.
        language: Optional analysis scope for the confirming declarations query.
        source_reader: Optional worktree owner that verifies the selected path's
            current identity before supplying bytes.

    Returns:
        Captured source bytes after verifying the full snapshot identity.
    """
    if result.query_failed:
        raise RuntimeError(
            f"Graph 初始源码快照查询失败: {result.diagnostics} "
            f"终止原因={result.provider_run.get('termination')} "
            f"原生异常={result.coverage.get('provider_panics')}"
        )
    snapshot = result.snapshot
    file_rows = result.coverage["files"]
    root_path = root.resolve(strict=True)
    sources: dict[str, bytes] = {}
    seen: set[str] = set()
    for row in file_rows:
        relative = row["path"]
        relative_path = Path(relative)
        if (
            relative in seen
            or relative_path.is_absolute()
            or ".." in relative_path.parts
        ):
            raise ValueError(f"Graph 快照路径无效: {relative}")
        seen.add(relative)
        if relative not in selected:
            continue
        path = (root_path / relative_path).resolve(strict=True)
        if not path.is_relative_to(root_path) or not path.is_file():
            raise ValueError(f"Graph 快照源码路径无效: {relative}")
        sources[relative] = (
            path.read_bytes() if source_reader is None else source_reader(relative)
        )
    if len(seen) != snapshot["files"]:
        raise ValueError("Graph declarations 文件清单与 SourceSnapshot 数量不一致")
    if set(sources) != selected.intersection(seen):
        raise ValueError("Graph declarations 未覆盖全部选定源码文件")
    confirmation = query_graph(
        root, "declarations", language=language, timeout_seconds=120
    )
    if confirmation.query_failed:
        raise RuntimeError(f"Graph 源码快照复核失败: {confirmation.diagnostics}")
    if (
        confirmation.snapshot["sha256"] != snapshot["sha256"]
        or confirmation.snapshot["files"] != snapshot["files"]
        or confirmation.provider_run.get("semantic_model_sha256")
        != result.provider_run.get("semantic_model_sha256")
    ):
        raise ValueError("读取期间 Graph SourceSnapshot 或模型身份已变化")
    return sources


@dataclass(frozen=True, slots=True)
class ContractSchemaFieldInput:
    """One source-bound TypedDict field contract passed to native Graph.
    字段身份由原生声明和源码快照确认，供 Graph 请求使用。
    """

    schema_symbol_id: str
    path: str
    source_sha256: str
    line: int
    field: str
    required: bool
    type_binding: str


@dataclass(frozen=True, slots=True)
class ContractProducerInput:
    """One source-bound producer declaration, not a Python-derived flow edge.
    该结构仅传递生产者声明，不包含 Python 推导的调用边。
    """

    schema_symbol_id: str
    producer_symbol_id: str
    path: str
    source_sha256: str
    line: int
    declaration_kind: str


@dataclass(frozen=True, slots=True)
class ContractConsumerBindingInput:
    """One TypedDict-annotated consumer parameter, even when it has no field read.
    即便形参没有读取字段，也保留其声明身份。
    """

    schema_symbol_id: str
    consumer_symbol_id: str
    path: str
    source_sha256: str
    line: int
    column: int
    receiver: str
    declared_type: str


@dataclass(frozen=True, slots=True)
class ContractConsumerInput:
    """One source-bound consumer field read, without Python guard/path verdicts.
    此输入不携带 Python 守卫分析或路径判定。
    """

    schema_symbol_id: str
    consumer_symbol_id: str
    path: str
    source_sha256: str
    line: int
    column: int
    receiver: str
    field: str
    observation: str


@dataclass(frozen=True, slots=True)
class ContractEvidenceInput:
    """Stable domain DTO; Bifrost independently revalidates every source fact.
    Graph 会重新验证输入中每项源代码事实。
    """

    source_snapshot_sha256: str
    schema_fields: tuple[ContractSchemaFieldInput, ...]
    producers: tuple[ContractProducerInput, ...]
    consumer_bindings: tuple[ContractConsumerBindingInput, ...]
    consumers: tuple[ContractConsumerInput, ...]
    python_file_count: int
    python_parsed_file_count: int
    python_parse_failures: tuple[str, ...]
    schema: str = "rqg.graph.contract_evidence.request.v1"

    def to_payload(self) -> dict[str, object]:
        """Return the exact JSON request contract without legacy solver facts.
        Returns:
            不包含旧求解器事实的 JSON 兼容请求对象。
        """
        return {
            "schema": self.schema,
            "source_snapshot_sha256": self.source_snapshot_sha256,
            "schema_fields": [
                {
                    "schema_symbol_id": row.schema_symbol_id,
                    "path": row.path,
                    "source_sha256": row.source_sha256,
                    "line": row.line,
                    "field": row.field,
                    "required": row.required,
                    "type_binding": row.type_binding,
                }
                for row in self.schema_fields
            ],
            "producers": [
                {
                    "schema_symbol_id": row.schema_symbol_id,
                    "producer_symbol_id": row.producer_symbol_id,
                    "path": row.path,
                    "source_sha256": row.source_sha256,
                    "line": row.line,
                    "declaration_kind": row.declaration_kind,
                }
                for row in self.producers
            ],
            "consumer_bindings": [
                {
                    "schema_symbol_id": row.schema_symbol_id,
                    "consumer_symbol_id": row.consumer_symbol_id,
                    "path": row.path,
                    "source_sha256": row.source_sha256,
                    "line": row.line,
                    "column": row.column,
                    "receiver": row.receiver,
                    "declared_type": row.declared_type,
                }
                for row in self.consumer_bindings
            ],
            "consumers": [
                {
                    "schema_symbol_id": row.schema_symbol_id,
                    "consumer_symbol_id": row.consumer_symbol_id,
                    "path": row.path,
                    "source_sha256": row.source_sha256,
                    "line": row.line,
                    "column": row.column,
                    "receiver": row.receiver,
                    "field": row.field,
                    "observation": row.observation,
                }
                for row in self.consumers
            ],
            "domain_coverage": {
                "python_file_count": self.python_file_count,
                "python_parsed_file_count": self.python_parsed_file_count,
                "complete": not self.python_parse_failures,
                "parse_failures": list(self.python_parse_failures),
            },
        }


def build_contract_evidence_input(
    repository: Path,
    declarations: GraphQueryResult,
    target: dict[str, object],
) -> ContractEvidenceInput:
    """Project only TypedDict domain contracts from one native declaration snapshot.
        No RepositoryRelationGraph, Python call graph, guard solver, parameter
        forwarding facts, or side-effect facts are built or passed to Rust.

    Args:
        repository: 待分析仓库根目录。
        declarations: 同一源码快照的原生声明查询结果。
        target: 选定的 TypedDict 字段、生产者和消费者合同。

    Returns:
        交由原生 Graph 复核的 ContractEvidenceInput。
    """
    if (
        declarations.operation != "declarations"
        or declarations.native_schema != "rqg.graph.declarations.v1"
        or declarations.query_failed
        or not isinstance(declarations.snapshot.get("sha256"), str)
    ):
        raise ValueError(
            "ContractEvidenceInput requires a validated declarations snapshot"
        )
    target_id = target.get("declaration_id")
    target_path = target.get("source_path")
    if not isinstance(target_id, str) or not isinstance(target_path, str):
        raise ValueError("contract-evidence target must be a native declaration")
    if not any(
        row.get("declaration_id") == target_id
        and row.get("source_path") == target_path
        and row.get("kind") in {"function", "method"}
        for row in declarations.records
    ):
        raise ValueError(
            "contract-evidence target is not in the native declaration snapshot"
        )

    file_rows = declarations.coverage.get("files", ())
    if not isinstance(file_rows, (list, tuple)):
        raise ValueError("native declaration file coverage is unavailable")
    python_paths = tuple(
        sorted(
            {
                row["path"]
                for row in file_rows
                if isinstance(row, dict)
                and row.get("language") == "python"
                and isinstance(row.get("path"), str)
            }
        )
    )
    from runtime.src.analysis_snapshot import (
        PythonUnit,
        RepositoryAnalysisSnapshot,
    )
    from runtime.src.topology_facts import (
        OwnerKind,
        RepositoryTopology,
        SymbolFact,
        Visibility,
    )
    from runtime.src.typed_consumers import (
        typed_consumer_bindings,
        typed_consumer_facts,
    )
    from runtime.src.typed_schema import typed_return_facts, typed_schema_facts
    from runtime.src.native_schema_references import native_schema_bindings

    root = repository.resolve(strict=True)
    units: dict[str, PythonUnit] = {}
    parse_failures: list[str] = []
    for relative in python_paths:
        path = Path(relative)
        resolved = (root / path).resolve()
        if path.is_absolute() or not resolved.is_relative_to(root) or resolved == root:
            raise ValueError(f"native source path escapes repository: {relative}")
        try:
            source = resolved.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError) as error:
            raise ValueError(
                f"cannot read native Python source {relative}: {error}"
            ) from error
        try:
            tree = ast.parse(source, filename=relative, type_comments=True)
            syntax_error = None
        except SyntaxError as error:
            tree = None
            syntax_error = (error.lineno or 1, error.offset or 1, error.msg)
            parse_failures.append(relative)
        units[relative] = PythonUnit(relative, source, tree, syntax_error)

    symbols: list[SymbolFact] = []
    native_symbol_ids: dict[str, str] = {}
    for row in declarations.records:
        if row.get("language") != "python" or row.get("kind") not in {
            "class",
            "function",
            "method",
        }:
            continue
        relative = row.get("source_path")
        source_range = row.get("source_range")
        if (
            not isinstance(relative, str)
            or relative not in units
            or not isinstance(source_range, dict)
        ):
            continue
        start_line = source_range.get("start_line")
        end_line = source_range.get("end_line")
        if (
            type(start_line) is not int
            or type(end_line) is not int
            or start_line < 1
            or end_line < start_line
        ):
            continue
        qualified_name = str(row.get("qualified_name") or row.get("name") or "")
        domain_symbol_id = qualified_name
        if not domain_symbol_id or domain_symbol_id in native_symbol_ids:
            raise ValueError(
                f"ambiguous native declaration identity: {relative}:{domain_symbol_id}"
            )
        native_symbol_ids[domain_symbol_id] = str(row["declaration_id"])
        symbols.append(
            SymbolFact(
                symbol_id=domain_symbol_id,
                language="python",
                kind=str(row["kind"]),
                owner_id=qualified_name.rpartition(".")[0],
                owner_kind=(
                    OwnerKind.CLASS if row["kind"] == "method" else OwnerKind.MODULE
                ),
                visibility=Visibility.UNKNOWN,
                path=Path(relative),
                line=start_line,
                end_line=end_line,
                lines=end_line - start_line + 1,
                name=str(row.get("name") or ""),
                module=Path(relative).with_suffix("").as_posix().replace("/", "."),
                qualname=qualified_name,
                nested=False,
                fingerprint="",
                signature=str(row.get("signature") or ""),
            )
        )
    symbol_rows = tuple(
        sorted(symbols, key=lambda row: (row.path.as_posix(), row.line, row.symbol_id))
    )
    snapshot = RepositoryAnalysisSnapshot(root, "GRAPH_SOURCE_SNAPSHOT", units)
    declarations_topology = RepositoryTopology(symbol_rows, (), ())
    schema_fields, producers = typed_schema_facts(snapshot, declarations_topology)
    consumer_topology = RepositoryTopology(
        symbol_rows,
        (),
        (),
        typed_schema_fields=schema_fields,
    )
    # Reuse the certified annotation-reference adapter used by Audit; do not
    # invent import edges or infer a schema from the terminal spelling.
    domain_target = next(
        (key for key, value in native_symbol_ids.items() if value == target_id),
        None,
    )
    native_bindings = {}
    if domain_target is not None:
        native_bindings, _ = native_schema_bindings(
            snapshot,
            consumer_topology,
            frozenset(python_paths),
            contract_target=domain_target,
            declarations=declarations,
        )
    native_returns = {
        (path, symbol): (binding.schema_symbol_id, "DECLARED_RETURN")
        for (path, symbol, receiver), binding in native_bindings.items()
        if not receiver
    }
    # A certified native annotation replaces the corresponding structural
    # projection. Do not concatenate two versions of the same declaration or
    # allow the older spelling-based candidate to override the native identity.
    producers = (
        *(
            row
            for row in producers
            if (row.path.as_posix(), row.producer_symbol_id) not in native_returns
        ),
        *typed_return_facts(snapshot, consumer_topology, native_returns),
    )
    consumer_bindings = (
        *(
            row
            for row in typed_consumer_bindings(snapshot, consumer_topology)
            if (row.path.as_posix(), row.consumer_symbol_id, row.receiver)
            not in native_bindings
        ),
        *typed_consumer_bindings(
            snapshot, consumer_topology, native_bindings=native_bindings
        ),
    )
    consumers = typed_consumer_facts(
        snapshot,
        consumer_topology,
        consumer_bindings,
        include_guard_observations=False,
    )
    target_bindings = tuple(
        row
        for row in consumer_bindings
        if native_symbol_ids.get(row.consumer_symbol_id) == target_id
        and row.path.as_posix() == target_path
    )
    target_consumers = tuple(
        row
        for row in consumers
        if native_symbol_ids.get(row.consumer_symbol_id) == target_id
        and row.path.as_posix() == target_path
    )
    schema_ids = {row.schema_symbol_id for row in (*target_bindings, *target_consumers)}
    selected_fields = tuple(
        ContractSchemaFieldInput(
            native_symbol_ids[row.schema_symbol_id],
            row.path.as_posix(),
            row.source_sha256,
            row.line,
            row.field,
            row.required,
            row.type_binding,
        )
        for row in sorted(
            (fact for fact in schema_fields if fact.schema_symbol_id in schema_ids),
            key=lambda fact: (fact.path.as_posix(), fact.line, fact.field),
        )
    )
    selected_producers = tuple(
        ContractProducerInput(
            native_symbol_ids[row.schema_symbol_id],
            native_symbol_ids.get(row.producer_symbol_id, row.producer_symbol_id),
            row.path.as_posix(),
            row.source_sha256,
            row.line,
            row.kind,
        )
        for row in sorted(
            (fact for fact in producers if fact.schema_symbol_id in schema_ids),
            key=lambda fact: (
                fact.path.as_posix(),
                fact.line,
                fact.producer_symbol_id,
                fact.kind,
            ),
        )
    )
    selected_bindings = tuple(
        ContractConsumerBindingInput(
            native_symbol_ids[row.schema_symbol_id],
            native_symbol_ids[row.consumer_symbol_id],
            row.path.as_posix(),
            row.source_sha256,
            row.line,
            row.column,
            row.receiver,
            row.declared_type,
        )
        for row in sorted(
            target_bindings,
            key=lambda fact: (
                fact.path.as_posix(),
                fact.line,
                fact.column,
                fact.receiver,
            ),
        )
    )
    selected_consumers = tuple(
        ContractConsumerInput(
            native_symbol_ids[row.schema_symbol_id],
            native_symbol_ids[row.consumer_symbol_id],
            row.path.as_posix(),
            row.source_sha256,
            row.line,
            row.column,
            row.receiver,
            row.field,
            row.observation,
        )
        for row in sorted(
            target_consumers,
            key=lambda fact: (fact.path.as_posix(), fact.line, fact.column, fact.field),
        )
    )
    return ContractEvidenceInput(
        source_snapshot_sha256=str(declarations.snapshot["sha256"]),
        schema_fields=selected_fields,
        producers=selected_producers,
        consumer_bindings=selected_bindings,
        consumers=selected_consumers,
        python_file_count=len(python_paths),
        python_parsed_file_count=len(units) - len(parse_failures),
        python_parse_failures=tuple(sorted(parse_failures)),
    )


_GRAPH_COMMANDS = frozenset(
    (
        "declarations",
        "references",
        "imports",
        "exports",
        "calls",
        "inheritance",
        "flow-state",
        "async-usage",
        "contract-evidence",
    )
)

_PYTHON_SCOPED_GRAPH_COMMANDS = frozenset(
    {"declarations", "references", "imports", "flow-state", "async-usage"}
)

_ACTIVE_GRAPH_SESSION: contextvars.ContextVar[
    tuple[
        Path,
        subprocess.Popen[str],
        queue.Queue[str | None],
        threading.Thread,
        Iterator[int],
        float | None,
        TextIO,
        dict[str, bool],
    ]
    | None
] = contextvars.ContextVar("rqg_active_graph_session", default=None)


def _read_graph_session_responses(
    process: subprocess.Popen[str], responses: queue.Queue[str | None]
) -> None:
    """Forward JSONL responses from the owned Graph process to its waiting query."""
    if process.stdout is None:
        responses.put(None)
        return
    try:
        for line in process.stdout:
            responses.put(line)
    finally:
        responses.put(None)


def _stop_graph_session(
    process: subprocess.Popen[str],
    stderr: TextIO,
    reader: threading.Thread | None,
    *,
    grace_seconds: float = 2,
) -> tuple[int | None, str]:
    """Close a Graph JSONL process and return its exit diagnostics."""
    close_error = ""
    if process.stdin is not None and not process.stdin.closed:
        try:
            process.stdin.close()
        except OSError as exc:
            if process.poll() is None:
                close_error = f"Graph Session stdin close failed: {exc}"
    if process.poll() is None:
        try:
            process.wait(timeout=grace_seconds)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
    try:
        if reader is not None:
            reader.join()
        if process.stdout is not None and not process.stdout.closed:
            process.stdout.close()
        stderr.flush()
        stderr.seek(0)
        detail = stderr.read().strip()
        stderr.close()
    finally:
        unregister_owned_child_process(process)
    if close_error:
        detail = f"{detail}\n{close_error}".strip()
    return process.returncode, detail


class GraphSessionUnusableError(RuntimeError):
    """表示 JSONL 会话已退休，不能继续匹配请求和响应。

    调用方必须结束当前会话；需要再次查询时由新的会话重新取得快照身份。
    """


def _poison_graph_session(process, stderr, reader, state: dict[str, bool]) -> None:
    """Stop and retire a session that can no longer match JSONL responses."""
    if state["closed"]:
        return
    state["closed"] = True
    if process.poll() is None:
        try:
            process.terminate()
        except ProcessLookupError as exc:
            sys.stderr.write(f"[QG evidence] 会话退休时 Graph 子进程已退出: {exc}\n")
    _stop_graph_session(process, stderr, reader)


@contextmanager
def graph_session(
    repository: Path,
    timeout_seconds: float | None = None,
    *,
    cache_root: Path | None = None,
    catalog_only: bool = False,
    trace_only: bool = False,
) -> Iterator[None]:
    """为固定仓库快照持有一个 JSONL Graph 进程。

    Args:
        repository: 复用不可变 Graph 工作区的源码仓库。
        timeout_seconds: 每条 JSONL 回应的最大等待时间；``None`` 不设回应时限。
        cache_root: 可选的原生解析缓存目录，私有审计镜像使用独立绑定。
        catalog_only: 仅为 API 目录提取声明，审计镜像始终使用完整工作区。
        trace_only: 普通调用图延后本地 Partial Flow 求解，保留全仓调用索引。

    Yields:
        None。上下文内的 ``query_graph`` 复用当前进程，并拒绝会话期间变化的源码快照。

    Raises:
        RuntimeError: Graph 进程未能正常启动、回应或退出。
    """
    root = repository.resolve(strict=True)
    image = CURRENT_IMAGE.get()
    if image is None or image.root != root:
        with _graph_process(
            root,
            timeout_seconds,
            cache_root=cache_root,
            catalog_only=catalog_only,
            trace_only=trace_only,
        ) as session:
            with _use_session(session):
                yield
        return
    if image.session is None:
        image.check_generation()
        image.session = image.stack.enter_context(
            _graph_process(root, None, image.binding())
        )
        image.starts += 1
    session = image.session
    with _use_session((*session[:5], timeout_seconds, *session[6:])):
        yield


@contextmanager
def _use_session(session):
    """Temporarily bind a request to its verified repository and restore the caller on exit."""
    token = _ACTIVE_GRAPH_SESSION.set(session)
    try:
        yield
    finally:
        _ACTIVE_GRAPH_SESSION.reset(token)


def _graph_environment(root: Path, cache_root: Path | None = None) -> dict[str, str]:
    """Use one external native cache unless a caller explicitly selects one."""
    env = dict(os.environ)
    env.pop("RQG_CATALOG_SYNTAX", None)
    env.pop("BIFROST_DEFER_TRACE_PARTIAL_FLOWS", None)
    if cache_root is not None:
        env["BIFROST_CACHE_ROOT"] = str(cache_root)
        if "BIFROST_CACHE_DIR" in env:
            del env["BIFROST_CACHE_DIR"]
    elif not env.get("BIFROST_CACHE_DIR") and not env.get("BIFROST_CACHE_ROOT"):
        cache = runtime_cache_root() / "api-graph"
        if cache.resolve().is_relative_to(root.resolve()):
            raise ValueError("Graph cache must be outside the repository")
        env["BIFROST_CACHE_ROOT"] = str(private_cache_directory("api-graph"))
    return env


@contextmanager
def _graph_process(
    root: Path,
    timeout_seconds: float | None,
    binding: str | None = None,
    *,
    cache_root: Path | None = None,
    catalog_only: bool = False,
    trace_only: bool = False,
):
    """Own one JSONL child and terminate it before releasing the session pipes."""
    executable = get_graph_cli_executable()
    cache_owner = Path(json.loads(binding)["origin"]) if binding else root
    env = _graph_environment(cache_owner, cache_root)
    if catalog_only and binding is None:
        env["RQG_CATALOG_SYNTAX"] = "1"
    if trace_only and not catalog_only and binding is None:
        env["BIFROST_DEFER_TRACE_PARTIAL_FLOWS"] = "1"
        # Deferred publications contain IR but may lack flow heads. Keep them
        # separate from eager audit/value-flow caches and their coverage state.
        for key in ("BIFROST_CACHE_DIR", "BIFROST_CACHE_ROOT"):
            if env.get(key):
                env[key] = str(Path(env[key]) / "rqg-trace-deferred-v1")
    stderr = tempfile.TemporaryFile(mode="w+t", encoding="utf-8")
    if binding:
        env["RQG_PRIVATE_AUDIT_IMAGE"] = binding
        # Private scans retain a writer while Python workers and test rules run.
        # Bound its page cache per process without overriding an explicit budget.
        env.setdefault("BIFROST_SQLITE_WRITER_CACHE_KIB", "131072")
    try:
        process = subprocess.Popen(
            [executable, "session", "--repo", str(root)],
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stderr,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
    except BaseException:
        stderr.close()
        raise
    register_owned_child_process(process)
    responses: queue.Queue[str | None] = queue.Queue()
    request_ids = itertools.count()
    reader = threading.Thread(
        target=_read_graph_session_responses,
        args=(process, responses),
        name="rqg-graph-session-reader",
        daemon=True,
    )
    try:
        reader.start()
    except BaseException:
        _stop_graph_session(process, stderr, None)
        raise
    state = {"closed": False}
    try:
        yield (
            root,
            process,
            responses,
            reader,
            request_ids,
            timeout_seconds,
            stderr,
            state,
        )
    except BaseException:
        if not state["closed"]:
            _stop_graph_session(process, stderr, reader)
        raise
    else:
        if not state["closed"]:
            return_code, detail = _stop_graph_session(
                process, stderr, reader, grace_seconds=10
            )
            if return_code != 0:
                raise RuntimeError(f"Graph Session 退出码异常: {return_code}: {detail}")


def _read_graph_document(
    root: Path,
    operation: str,
    arguments: list[str],
    timeout_seconds: float | None,
    *,
    use_session: bool = True,
) -> object:
    """Read one JSON document using the active session or a one-shot process.

    Args:
        root: Validated source repository root.
        operation: Graph command name for diagnostic context.
        arguments: Command and query selectors excluding the repository path.
        timeout_seconds: Optional time limit for this response.
        use_session: 元数据只读请求使用独立进程，避免创建源码快照或分析工作区。

    Returns:
        Decoded Graph document for command-specific validation.
    """
    session = _ACTIVE_GRAPH_SESSION.get() if use_session else None
    if session is not None:
        (
            session_root,
            process,
            responses,
            reader,
            request_ids,
            session_timeout,
            stderr,
            state,
        ) = session
        if session_root != root:
            raise ValueError("Graph Session 与查询 repository 不一致")
        if state["closed"]:
            raise GraphSessionUnusableError("Graph Session 已不可用")
        if process.poll() is not None or process.stdin is None or process.stdin.closed:
            _poison_graph_session(process, stderr, reader, state)
            raise GraphSessionUnusableError("Graph Session 已提前退出或 stdin 不可用")
        request_id = next(request_ids)
        command = {"id": request_id, "argv": arguments}
        trace_cache = _TRACE_CACHE.get()
        receipt_key = ["native-read-receipt-v1", arguments]
        partition_keys = None
        if (
            trace_cache is not None
            and trace_cache.root == root
            and state.get("interactive_reads") is True
            and timeout_seconds is None
            and session_timeout is None
            and operation in {"calls", "calls-batch", "flow-state"}
        ):
            command["rqg_read_scope"] = trace_cache.facts.identity
            if (
                state.get("partition_reads") is True
                and operation == "calls-batch"
                and arguments[1] in {"incoming", "outgoing", "planned"}
            ):
                selectors = json.loads(arguments[2])
                if arguments[1] != "planned":
                    selectors = [(arguments[1], item) for item in selectors]
                partition_keys = [
                    [
                        f"native-{direction}-partition-v1",
                        item["file"],
                        item["target_id"],
                    ]
                    for direction, item in selectors
                ]
                command["rqg_partition_reads"] = {
                    "scope": trace_cache.facts.identity,
                    "encoding": "opaque-json-v1",
                    "items": [trace_cache.facts.load(key) for key in partition_keys],
                }
            else:
                previous = trace_cache.facts.load(receipt_key)
                if previous is not None:
                    command["rqg_prior_reads"] = previous
        request = json.dumps(command, ensure_ascii=False, separators=(",", ":"))
        try:
            process.stdin.write(request + "\n")
            process.stdin.flush()
            line = responses.get(
                timeout=timeout_seconds
                if timeout_seconds is not None
                else session_timeout
            )
        except queue.Empty as exc:
            _poison_graph_session(process, stderr, reader, state)
            raise GraphSessionUnusableError("Graph Session 查询超时") from exc
        except (BrokenPipeError, OSError) as exc:
            _poison_graph_session(process, stderr, reader, state)
            raise GraphSessionUnusableError("Graph Session 写入失败") from exc
        if line is None:
            stderr.flush()
            stderr.seek(0)
            detail = stderr.read().strip()
            _poison_graph_session(process, stderr, reader, state)
            raise GraphSessionUnusableError(f"Graph Session 未返回查询结果: {detail}")
        try:
            response = json.loads(line)
        except json.JSONDecodeError as exc:
            _poison_graph_session(process, stderr, reader, state)
            raise GraphSessionUnusableError("Graph Session 返回无效 JSONL") from exc
        if not isinstance(response, dict):
            _poison_graph_session(process, stderr, reader, state)
            raise GraphSessionUnusableError("Graph Session 响应必须是 JSON object")
        try:
            response_schema = response["schema"]
            response_id = response["id"]
        except KeyError as exc:
            _poison_graph_session(process, stderr, reader, state)
            raise GraphSessionUnusableError(
                "Graph Session 响应缺少 schema 或 id"
            ) from exc
        if response_schema != "rqg.graph.session.v1" or response_id != request_id:
            _poison_graph_session(process, stderr, reader, state)
            raise GraphSessionUnusableError("Graph Session 响应身份或协议不匹配")
        if response.get("error") is not None:
            raise RuntimeError(f"Graph Session 查询失败: {response['error']}")
        state["local_batch"] = response.get("local_batch") is True
        state["flow_batch"] = response.get("flow_batch") is True
        document = response.get("result")
        if not isinstance(document, dict):
            _poison_graph_session(process, stderr, reader, state)
            raise GraphSessionUnusableError("Graph Session result 必须是 JSON object")
        if operation == "snapshot-key":
            state["interactive_reads"] = document.get("interactive_reads") is True
            state["partition_reads"] = document.get("partition_reads") is True
            state["trace_roots"] = document.get("trace_roots") is True
            state["trace_plan"] = document.get("trace_plan") is True
        if partition_keys is not None and arguments[1] != "planned":
            for key, row in zip(partition_keys, document["items"], strict=True):
                result = row.get("result")
                if not isinstance(result, dict):
                    continue
                partition = result.pop("rqg_interactive_read_receipt", None)
                if partition is not None:
                    trace_cache.facts.stage(key, partition)
        receipt = document.pop("rqg_interactive_read_receipt", None)
        if receipt is not None and "rqg_read_scope" in command:
            trace_cache.facts.stage(receipt_key, receipt)
    else:
        command = [
            get_graph_cli_executable(),
            *arguments,
            "--repo",
            str(root),
        ]
        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                text=True,
                check=True,
                timeout=timeout_seconds,
                env=_graph_environment(root),
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"Graph 查询超时: {operation}") from exc
        except subprocess.CalledProcessError as exc:
            raise RuntimeError(
                f"Graph 查询失败: {operation}: {exc.stderr.strip()}"
            ) from exc
        try:
            document = json.loads(completed.stdout)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Graph 返回无效 JSON: {operation}") from exc
    return document


def native_model_catalog_present(repository: Path) -> bool:
    """复用原生模型输入 owner，核验真实配置及 catalog 的存在性。

    Args:
        repository: 待验证模型输入的仓库根目录。

    Returns:
        原生解析出的 catalog 已存在，须继续执行完整模型激活与身份查询。

    Raises:
        RuntimeError: 原生执行失败、超时或模型配置无效。
        ValueError: 元数据响应的协议、仓库身份或必填字段无效。
    """
    root = repository.resolve()
    image = CURRENT_IMAGE.get()
    if image is not None and image.root == root:
        # 原生会话验证冻结视图与原仓安装目录归属；元数据不发布模型。
        image.check_generation()
        with graph_session(root, timeout_seconds=30):
            document = _read_graph_document(root, "model-inputs", ["model-inputs"], 30)
    else:
        document = _read_graph_document(
            root, "model-inputs", ["model-inputs"], 30, use_session=False
        )
    if not isinstance(document, dict):
        raise ValueError("原生模型输入响应必须是 JSON object")
    if (
        document.get("schema") != "rqg.graph.model-inputs.v1"
        or document.get("repository") != str(root)
        or not isinstance(document.get("catalog_root"), str)
        or not document["catalog_root"]
        or type(document.get("catalog_present")) is not bool
    ):
        raise ValueError("原生模型输入响应的协议、仓库身份或 catalog 字段无效")
    return document["catalog_present"]


def _session_image(root: Path) -> AuditImage | None:
    """Return the image only while its original Graph process owns this session.

    Args:
        root: Resolved repository directory used by the active query.

    Returns:
        The owning audit image, or None for a detached or expired session.
    """
    image = CURRENT_IMAGE.get()
    session = _ACTIVE_GRAPH_SESSION.get()
    if (
        image is not None
        and image.root == root
        and image.session is not None
        and session is not None
        and session[1] is image.session[1]
        and not session[-1]["closed"]
        and session[1].poll() is None
        and os.name == "posix"
    ):
        return image
    return None


def _cached_answer(
    image: AuditImage | None, key: tuple[str, ...]
) -> GraphQueryResult | None:
    """Count logical queries per file, including those transported in one frame.

    Args:
        image: Audit image bound to the live Graph session.
        key: Individual query arguments in native command order.

    Returns:
        The answer for the current generation, or None on a cache miss.
    """
    if image is None:
        return None
    if key not in image.answers:
        image.requests += 1
        return None
    image.check_generation()
    image.hits += 1
    image.answers.move_to_end(key)
    return image.answers[key]


def _remember_answer(
    image: AuditImage | None, key: tuple[str, ...], result: GraphQueryResult
) -> None:
    """Keep validated, model-independent results in the bounded session cache.

    Args:
        image: Audit image bound to the live Graph session.
        key: Individual query arguments in native command order.
        result: Decoded answer with its provider identity and query status.

    Returns:
        None. Failed and model-dependent answers remain uncached.
    """
    if (
        image is None
        or result.query_failed
        or result.provider_run.get("semantic_model_sha256")
    ):
        return
    image.answers[key] = result
    if len(image.answers) > 64:
        image.answers.popitem(last=False)


def query_graph(
    repository: Path,
    operation: str,
    *,
    target_id: str | None = None,
    target_fqn: str | None = None,
    file: str | None = None,
    direction: str | None = None,
    max_files: int | None = None,
    max_sites: int | None = None,
    contract_input: ContractEvidenceInput | None = None,
    local_origins: bool = False,
    parameter_ports: bool = False,
    parameter_read_at: tuple[int, int] | None = None,
    language: str | None = None,
    timeout_seconds: float | None = None,
) -> GraphQueryResult:
    """Execute one native Graph operation and preserve its source-bound facts.

    Args:
        repository: Absolute or relative path to the repository being queried.
        operation: 原生查询职责。``declarations`` 返回声明；``async-usage``
            一次返回指定文件的协程构造、交付及 Task 证据；``flow-state``
            返回完整的原生流程与语义投影。
        target_id: Stable declaration ID for a targeted query, when available.
        target_fqn: Fully qualified declaration name for a targeted query.
        file: Repository-relative source path required by targeted queries.
        direction: Native query direction such as incoming, outgoing, or ancestors.
        max_files: Maximum caller files to inspect for incoming call queries.
        max_sites: Maximum call/reference sites returned by the native query.
        contract_input: Source-bound TypedDict domain DTO required by
            ``contract-evidence``; it contains no Python-derived graph/guard/effect proof.
        parameter_ports: Preserve full flow and only project native parameter identities.
        parameter_read_at: Optional exact argument byte interval for a scoped port probe.
        local_origins: Request local scalar provenance without cross-call pruning or field analysis.
        language: Optional Python analyzer scope. Older CLIs that reject the
            scope option retain their original full-workspace query behavior.
        timeout_seconds: Optional process or active-session response timeout.

    Returns:
        A validated GraphQueryResult with native records and source identities.
    """
    if operation not in _GRAPH_COMMANDS:
        raise ValueError(f"不支持的 Graph 操作: {operation}")
    root = repository.resolve(strict=True)
    if not root.is_dir():
        raise ValueError(f"源码根目录不是目录: {root}")

    targeted = operation in ("references", "calls", "inheritance", "contract-evidence")
    procedure_flow = operation == "flow-state" and target_id is not None
    if procedure_flow and (language is not None or local_origins):
        raise ValueError("过程 Flow 只支持无过滤的原生语义范围")
    if (targeted or procedure_flow) != (
        target_id is not None or target_fqn is not None
    ):
        raise ValueError(f"{operation} 的 target-id / target-fqn 参数不符合命令合同")
    if target_id is not None and target_fqn is not None:
        raise ValueError("target-id 与 target-fqn 只能选择其一")
    if target_id is not None and file is None:
        raise ValueError("target-id 必须同时提供 --file")
    if operation == "contract-evidence":
        if (
            target_id is None
            or target_fqn is not None
            or file is None
            or contract_input is None
        ):
            raise ValueError(
                "contract-evidence 需要 --target-id、--file 和 ContractEvidenceInput"
            )
    elif contract_input is not None:
        raise ValueError("ContractEvidenceInput 仅供 contract-evidence 使用")
    if operation in {"flow-state", "async-usage"} and file is None:
        raise ValueError(f"{operation} 必须提供 --file")
    if file is not None:
        requested = Path(file)
        resolved = (root / requested).resolve()
        if (
            requested.is_absolute()
            or not resolved.is_relative_to(root)
            or resolved == root
        ):
            raise ValueError("--file 必须是仓库内相对文件路径")
        file = resolved.relative_to(root).as_posix()
    if direction is not None and operation not in ("calls", "inheritance"):
        raise ValueError(f"{operation} 不支持 direction")
    if operation == "calls" and direction not in ("incoming", "outgoing"):
        raise ValueError("calls 需要 incoming / outgoing")
    if operation == "inheritance" and direction not in (
        "ancestors",
        "descendants",
        "member-family",
    ):
        raise ValueError("inheritance 需要 ancestors / descendants / member-family")
    if max_files is not None and operation not in ("references", "calls"):
        raise ValueError(f"{operation} 不支持 max-files")
    if max_sites is not None and operation != "calls":
        raise ValueError(f"{operation} 不支持 max-sites")

    if language is not None and (
        operation not in _PYTHON_SCOPED_GRAPH_COMMANDS or language != "python"
    ):
        raise ValueError("当前操作不支持指定的 Graph 语言范围")
    arguments = [operation]
    if parameter_ports:
        if operation != "flow-state" or language is not None or local_origins:
            raise ValueError("形参追踪仅适用于无语言过滤的 flow-state")
        arguments.append("--parameter-ports")
    if parameter_read_at is not None:
        start, end = parameter_read_at
        if not parameter_ports or target_id is None or not 0 <= start < end:
            raise ValueError("形参读取需要目标声明与有效的实参字节范围")
        arguments.extend(("--parameter-read-at", f"{start}:{end}"))
    if local_origins:
        if operation != "flow-state" or language != "python":
            raise ValueError("局部控制流仅适用于 Python flow-state")
        arguments.append("--local-origins")
    if language is not None:
        arguments.extend(("--language", language))
    contract_tempdir = None
    if contract_input is not None:
        contract_tempdir = tempfile.TemporaryDirectory(prefix="rqg-contract-evidence-")
        contracts_path = Path(contract_tempdir.name) / "contracts.json"
        contracts_path.write_text(
            json.dumps(
                contract_input.to_payload(), ensure_ascii=False, separators=(",", ":")
            ),
            encoding="utf-8",
        )
        arguments.extend(("--contracts-json", str(contracts_path)))
    for option, value in (
        ("--target-id", target_id),
        ("--target-fqn", target_fqn),
        ("--file", file),
        ("--direction", direction),
        ("--max-files", max_files),
        ("--max-sites", max_sites),
    ):
        if value is not None:
            if isinstance(value, int) and value < 1:
                raise ValueError(f"{option} 必须为正整数")
            arguments.extend((option, str(value)))
    if timeout_seconds is not None and timeout_seconds <= 0:
        raise ValueError("timeout_seconds 必须为正数")
    image = _session_image(root) if contract_input is None else None
    query_key = tuple(arguments)
    cached = _cached_answer(image, query_key)
    if cached is not None:
        return cached
    evidence_cache = (
        _VARIABLE_NATIVE_CACHE.get()
        if timeout_seconds is None and operation in {"calls", "flow-state"}
        else None
    )
    document = evidence_cache[0].load(query_key) if evidence_cache else None
    cache_hit = (
        isinstance(document, dict)
        and document.get("source_snapshot", {}).get("sha256") == evidence_cache[1]
    )
    if not cache_hit:
        try:
            document = _read_graph_document(root, operation, arguments, timeout_seconds)
        except RuntimeError as error:
            if (
                local_origins
                or language is None
                or isinstance(error, GraphSessionUnusableError)
            ):
                raise
            # The two older CLI families reject an unrecognized option or restrict
            # the supported option to imports. A native query failure is final.
            first_line = str(error).partition("\n")[0]
            if not first_line.endswith(
                ("unknown option: --language", "--language is valid only for imports")
            ):
                raise
            document = _read_graph_document(
                root, operation, [operation, *arguments[3:]], timeout_seconds
            )
            language = None

    result = _decode_graph(
        document,
        operation,
        parameter_ports,
        file,
        language,
        local_origins,
        target_id=target_id if procedure_flow else None,
        parameter_read_at=parameter_read_at,
    )
    if (
        evidence_cache
        and not cache_hit
        and result.snapshot.get("sha256") == evidence_cache[1]
    ):
        _stage_trace(
            evidence_cache[0], query_key, document, result, reusable_edge=False
        )
    _remember_answer(image, query_key, result)
    return result


def query_python_flows(
    root: Path, paths: list[str], *, local_origins: bool = False
) -> dict[str, GraphQueryResult]:
    """在同一原生会话中按输入顺序请求 Python 参数流，逐份校验来源。

    Args:
        root: 会话绑定的源码根目录。
        local_origins: 只请求局部来源，和完整参数流分别绑定及校验。
        paths: 按调用顺序排列的相对路径，可包含当前会话已缓存的文件。

    Returns:
        本次已完成的文件及其证据。未声明批量能力的会话只处理首项。
    """
    capability = "local_batch" if local_origins else "flow_batch"
    session = _ACTIVE_GRAPH_SESSION.get()
    image = _session_image(root.resolve())
    if (
        len(paths) > 1
        and image is not None
        and not image.auxiliary
        and not image.answers
        and session is not None
        and capability not in session[-1]
        and trace_cache_enabled()
        and (image.origin / ".git").exists()
    ):
        # 先由当前原生进程确认 Python 工作区、模型和批处理能力。
        query_graph(root, "imports", file=paths[0], language="python")
    # A one-file tail has the same native run_files contract as the rest of
    # its batch. Keep it eligible for the verified image cache on the next
    # scan. Direct requests and providers without batch support stay one-shot.
    if (
        session is None
        or not session[-1].get(capability)
        or (len(paths) == 1 and (image is None or image.auxiliary))
    ):
        path = paths[0]
        return {
            path: query_graph(
                root,
                "flow-state",
                file=path,
                language="python",
                local_origins=local_origins,
            )
        }
    keys = {
        path: (
            "flow-state",
            *(("--local-origins",) if local_origins else ()),
            "--language",
            "python",
            "--file",
            path,
        )
        for path in paths
    }
    results = {}
    missing = []
    for path, key in keys.items():
        cached = _cached_answer(image, key)
        if cached is None:
            missing.append(path)
        else:
            results[path] = cached
    if missing:
        results.update(
            _request_python_flows(root, missing, local_origins=local_origins)
        )
    identities = {
        (
            result.snapshot.get("sha256"),
            result.provider_run.get("semantic_model_sha256"),
        )
        for result in results.values()
    }
    if len(identities) != 1 or not next(iter(identities))[0]:
        raise ValueError("Graph 参数流快照或模型不一致")
    for path in missing:
        _remember_answer(image, keys[path], results[path])
    return {path: results[path] for path in paths}


def _flow_generation(image: AuditImage | None):
    """以当前只读镜像和本次原生查询的完整来源确定可复用的代次。

    Args:
        image: 仍由当前进程持有的审计源码镜像。

    Returns:
        经原生工作区确认的查询缓存和快照。临时路径、模型或不完整来源不跨进程复用。
    """
    if image is None or image.auxiliary or not trace_cache_enabled():
        return None
    image.check_generation()
    for result in image.answers.values():
        provider = result.provider_run
        store = provider.get("store")
        if (
            result.operation == "flow-state"
            or result.query_failed
            or not result.snapshot.get("sha256")
            or not result.snapshot.get("coverage", {}).get("listing_complete")
            or result.snapshot["coverage"].get("omitted_files") != 0
            or not provider.get("sha256")
            or not provider.get("analyzer_config_sha256")
            or provider.get("semantic_model_sha256")
            or not isinstance(store, dict)
            or store.get("mode") != "persistent"
            or store.get("root") != str(image.origin)
        ):
            continue
        options = sorted(
            (k, v) for k, v in os.environ.items() if k.startswith("BIFROST_")
        )
        identity = json.dumps(
            [image.scope, result.snapshot, provider, graph_cache_key(), options],
            sort_keys=True,
        )
        return TraceCache(image.origin, identity), result.snapshot
    return None


def _flow_matches(results, snapshot):
    """逐文件保留静态分析的开放边界，拒绝运行失败、中断和模型依赖。

    Args:
        results: 已按原生协议解码的文件到参数流的映射。
        snapshot: 由当前活跃原生进程报告的快照。

    Returns:
        所有文件均可在这个代次复用时为真。
    """
    return all(
        result.snapshot == snapshot
        and not result.query_failed
        and result.provider_run.get("sha256")
        and not result.provider_run.get("semantic_model_sha256")
        and not result.coverage["omissions"]
        and result.coverage["query"]["parse_completeness"] == "complete"
        and result.provider_run.get("termination")
        in (
            {"status": "complete"},
            {"status": "partial", "reason": "flow_state_partial"},
        )
        for result in results.values()
    )


def _request_python_flows(
    root: Path, paths: list[str], *, local_origins: bool = False
) -> dict[str, GraphQueryResult]:
    """仅复用同一不可变视图内的参数流，不存储规则结论或审阅结果。

    Args:
        root: 已发布的源码镜像。
        local_origins: 只请求局部来源，和完整参数流分别绑定及校验。
        paths: 按调用顺序排列的未命中文件。

    Returns:
        经同一协议解码并绑定到请求文件的原生参数流。
    """
    operation = "flow-local-batch" if local_origins else "flow-state-batch"
    request = [operation, json.dumps(paths)]
    image = _session_image(root.resolve())
    generation = _flow_generation(image)
    if generation:
        cache, snapshot = generation
        stored = cache.load(request)
        if stored is not None:
            try:
                results = _decode_python_flows(
                    paths, stored, local_origins=local_origins
                )
                if _flow_matches(results, snapshot):
                    image.check_generation()
                    return results
            except (KeyError, TypeError, ValueError, AttributeError) as error:
                sys.stderr.write(
                    f"[QG evidence] 参数流缓存协议校验失败，重新查询原生进程：{error}\n"
                )
    reply = _read_graph_document(root, operation, request, None)
    results = _decode_python_flows(paths, reply, local_origins=local_origins)
    if generation and _flow_matches(results, snapshot):
        image.check_generation()
        cache.stage(request, reply)
        cache.commit()
    return results


def _decode_python_flows(paths, reply, *, local_origins=False):
    """逐一校验原生响应的协议、数量、顺序、路径及语言范围。

    Args:
        local_origins: 只请求局部来源，和完整参数流分别绑定及校验。
        paths: 查询文件列表。
        reply: 批量参数流文档。

    Returns:
        通过原生协议检查的逐文件结果。
    """
    if reply.get("schema") != "rqg.graph.flow_batch.v1":
        raise ValueError("Graph 参数流批次协议不符")
    results = {}
    prefix = "flow-state:local-origins" if local_origins else "flow-state"
    for path, item in zip(paths, reply["items"], strict=True):
        result = _decode_graph(
            item,
            "flow-state",
            file=path,
            language="python",
            local_origins=local_origins,
        )
        if (
            item["query"]["file"] != path
            or result.provider_run.get("query_scope")
            != f"{prefix}:file:{path}:language:python"
        ):
            raise ValueError("Graph 参数流文件或范围不匹配")
        results[path] = result
    return results


def _decode_graph(
    document,
    operation,
    parameter_ports=False,
    file=None,
    language=None,
    local_origins=False,
    *,
    target_id=None,
    parameter_read_at=None,
):
    """Validate live, batched and stored Graph documents identically."""
    schema = {
        "flow-state": "rqg.graph.flow_state.v1",
        "async-usage": "rqg.graph.async-usage.v1",
        "contract-evidence": "rqg.graph.contract_evidence.v1",
    }.get(operation, f"rqg.graph.{operation}.v1")
    if not isinstance(document, dict):
        raise ValueError("Graph 返回协议必须是 JSON object")
    try:
        document_schema = document["schema"]
    except KeyError as exc:
        raise ValueError("Graph 返回协议缺少 schema") from exc
    if document_schema != schema:
        raise ValueError(f"Graph 返回协议不符: 预期 {schema}")

    native_status = document["status"]
    if native_status not in (
        "complete",
        "partial",
        "unsupported",
        "cancelled",
        "budget_exhausted",
        "failed",
    ):
        raise ValueError(f"Graph 返回未知查询状态: {native_status}")
    snapshot = document.get("source_snapshot")
    provider = document.get("provider_run")
    diagnostics = document.get("diagnostics", [])
    if diagnostics is None:
        diagnostics = []
    if not isinstance(diagnostics, list):
        raise ValueError("Graph diagnostics 必须是数组")
    diagnostics = [
        x if isinstance(x, dict) else {"message": str(x)} for x in diagnostics
    ]
    if not isinstance(snapshot, dict) or not snapshot.get("sha256"):
        diagnostics.append({"reason": "source_snapshot_not_exposed_by_native_command"})
        snapshot = {}
    if not isinstance(provider, dict):
        diagnostics.append({"reason": "provider_run_not_exposed_by_native_command"})
        provider = {}
    model_digest = provider.get("semantic_model_sha256")
    if model_digest is not None and (
        not isinstance(model_digest, str)
        or len(model_digest) != 64
        or any(character not in "0123456789abcdef" for character in model_digest)
    ):
        raise ValueError("Graph semantic_model_sha256 必须是原生 SHA256 摘要")
    if parameter_ports or target_id is not None:
        projection = ":parameter-ports" if parameter_ports else ""
        target = f":target:{target_id}" if target_id is not None else ""
        if parameter_read_at is not None:
            target += f":read:{parameter_read_at[0]}:{parameter_read_at[1]}"
        if provider.get("query_scope") != f"flow-state{projection}:file:{file}{target}":
            raise ValueError("Graph Flow 范围回执不符")
    if language == "python" and operation == "imports":
        expected_scope = (
            f"imports:language:python:file:{file}"
            if file is not None
            else "imports:language:python"
        )
        workspace = document.get("workspace")
        if (
            not isinstance(workspace, dict)
            or workspace.get("language_scope") != "python"
            or provider.get("query_scope") != expected_scope
        ):
            raise ValueError("Graph imports language scope 回执不符")
    elif language == "python":
        observed_scope = provider.get("query_scope")
        if (
            local_origins
            and observed_scope
            != f"flow-state:local-origins:file:{file}:language:python"
        ):
            raise ValueError("Graph 局部控制流范围回执不符")
        if not isinstance(observed_scope, str) or not observed_scope.endswith(
            ":language:python"
        ):
            raise ValueError("Graph language scope 回执不符")

    key = {
        "declarations": "declarations",
        "references": "result",
        "imports": "imports",
        "exports": "exports",
        "calls": "calls",
        "inheritance": "targets",
        "flow-state": "procedures",
        "async-usage": "native_semantics",
        "contract-evidence": "witnesses",
    }[operation]
    try:
        rows = document[key]
        if operation == "async-usage":
            if not isinstance(rows, dict):
                raise ValueError("Graph native_semantics 必须是原生语义对象")
            rows = rows["procedures"]
    except KeyError as exc:
        raise ValueError(f"Graph 原生协议缺少 {key}") from exc
    if operation == "references" and isinstance(rows, dict):
        rows = [rows]
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError(f"Graph {key} 必须是原生事实数组")
    omissions = document.get("omissions", [])
    if not isinstance(omissions, list):
        raise ValueError("Graph omissions 必须是数组")
    status = (
        "PARTIAL"
        if native_status in ("cancelled", "budget_exhausted")
        else native_status.upper()
    )
    if status == "FAILED":
        status = "ERROR"
    termination = provider.get("termination")
    if isinstance(termination, dict) and termination.get("status") != "complete":
        if status == "COMPLETE":
            status = "PARTIAL"
    if not snapshot or not provider or omissions or document.get("provider_panics"):
        if status == "COMPLETE":
            status = "PARTIAL"
    coverage = {"workspace": document.get("workspace", {}), "omissions": omissions}
    # 声明查询的逐文件覆盖是 Catalog 判断零命中与未分析的原生依据。
    if "files" in document:
        file_rows = document["files"]
        if not isinstance(file_rows, list) or any(
            not isinstance(row, dict) for row in file_rows
        ):
            raise ValueError("Graph files 必须是原生文件覆盖数组")
        coverage["files"] = file_rows
    if language == "python" and operation == "imports":
        file_rows = coverage.get("files")
        workspace = coverage["workspace"]
        if (
            not snapshot.get("sha256")
            or not provider.get("sha256")
            or not isinstance(file_rows, list)
            or not isinstance(workspace, dict)
            or workspace.get("files_queried") != len(file_rows)
            or not isinstance(workspace.get("files_total"), int)
            or workspace["files_total"] < len(file_rows)
            or any(row.get("language") != "python" for row in file_rows)
            or any(row.get("language") != "python" for row in rows)
        ):
            raise ValueError("Graph imports language coverage 回执不符")
    elif language == "python" and (
        not snapshot.get("sha256") or not provider.get("sha256")
    ):
        raise ValueError("Graph language coverage 缺少来源身份")
    if "provider_panics" in document:
        coverage["provider_panics"] = document["provider_panics"]
    for key in (
        "query",
        "workspace_calls",
        "proof_authority",
        "target_coverage",
        "entry_coverage",
        "return_sources",
        "native_semantics",
        "provider",
        "provider_commit",
        "provider_version",
        "proof_summary",
        "effects",
        "contract_inputs",
        "termination",
        "query_termination",
        "query_stopped",
    ):
        if key in document:
            coverage[key] = document[key]
    result = GraphQueryResult(
        operation=operation,
        native_schema=schema,
        snapshot=snapshot,
        provider_run=provider,
        records=tuple(rows),
        coverage=coverage,
        diagnostics=tuple(diagnostics),
        status=status,
        native_document=document
        if operation in {"contract-evidence", "references"}
        else None,
    )

    return result


def _ensure_source_imports() -> None:
    """在独立 CLI 模式使用真实 Skill 根目录而非目标仓库的模块。"""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """Attach evidence query flags to the official parser.

    Args:
        parser: Public CLI parser that owns evidence query options.

    Returns:
        None; registers options on the supplied parser.
    """
    parser.description = (
        "查询当前项目的函数/方法调用、继承关系、QG 规则和 API 能力。"
        "默认项目为当前目录。"
    )
    parser.epilog = """常见用法：
  python .agents/skills/repository-quality-guard/scripts/quality_guard.py evidence --symbol calculate_tax
  python .agents/skills/repository-quality-guard/scripts/quality_guard.py evidence --symbol calculate_tax --file src/tax.py
  python .agents/skills/repository-quality-guard/scripts/quality_guard.py evidence --file src/tax.py --line 42
  python .agents/skills/repository-quality-guard/scripts/quality_guard.py evidence --symbol calculate_tax --direction callees
  python .agents/skills/repository-quality-guard/scripts/quality_guard.py evidence --rule QG003
  python .agents/skills/repository-quality-guard/scripts/quality_guard.py evidence --api "订单税额计算"

定位规则：--symbol 可单独查询，也可与 --file、--line 组合缩小范围。
通常只需符号名和文件；出现多个候选时先用 --file，再必要时补 --line。"""
    parser.formatter_class = argparse.RawDescriptionHelpFormatter
    parser.add_argument(
        "--references", action="store_true", help="按声明查询引用位置和所属函数"
    )
    parser.add_argument("--rule", action="append", default=[], metavar="QG003")
    parser.add_argument(
        "--api", metavar="CAPABILITY", help="从已有 API Catalog BM25 检索能力"
    )
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--output", help="API 目录，默认位于项目外")
    parser.add_argument("--graph-action", help=argparse.SUPPRESS)
    parser.add_argument("--repo", type=Path, help="项目目录（默认当前目录）")
    parser.add_argument(
        "--contract-evidence",
        action="store_true",
        help="查询目标函数的原生契约证据并输出 JSON",
    )
    parser.add_argument(
        "--full", action="store_true", default=True, help="展开原生证明、诊断及源码摘要"
    )
    parser.add_argument(
        "--trace", dest="full", action="store_false", help="简洁静态调用链（终端默认）"
    )
    parser.add_argument(
        "--context", type=int, choices=range(11), metavar="N", help="定义周围行数 0–10"
    )
    parser.add_argument(
        "--snippet-lines",
        type=int,
        choices=range(11),
        metavar="N",
        help="调用点周围行数 0–10",
    )
    parser.add_argument(
        "--kind", choices=("class", "function", "method"), help="按声明类型消歧"
    )
    parser.add_argument(
        "--name",
        "--symbol",
        dest="symbol",
        metavar="NAME",
        help="函数、方法、类名或符号 ID",
    )
    parser.add_argument("--to", metavar="NAME", help="定向调用路径的另一端符号或 ID")
    parser.add_argument("--to-file", metavar="PATH", help="限定 --to 的仓库相对文件")
    parser.add_argument(
        "--graph-stats", action="store_true", help="报告调用图连通性和关系类型统计"
    )
    parser.add_argument(
        "--file", metavar="PATH", help="限定到项目内文件；可与 --symbol 同用"
    )
    parser.add_argument(
        "--line", type=int, metavar="N", help="可选行号，用于进一步消歧"
    )
    parser.add_argument(
        "--variable", metavar="NAME", help="查询原生变量绑定、读点与实际调用来源"
    )
    parser.add_argument(
        "--direction",
        choices=("callers", "callees", "both"),
        default="both",
        help="调用方向（默认 both）",
    )
    parser.add_argument("--depth", type=int, default=5, help="每侧追踪深度（默认 5）")
    parser.add_argument(
        "--max-edges", type=int, default=40, help="每个方向的关系预算（默认 40）"
    )


def _validate_arguments(
    parsed: argparse.Namespace, parser: argparse.ArgumentParser
) -> argparse.Namespace:
    """Reject inconsistent graph/rule query arguments before doing I/O.

    Args:
        parsed: Namespace returned by the shared evidence parser.
        parser: ArgumentParser providing bounded validation errors.

    Returns:
        Validated query parameters without inferred defaults.
    """
    if parsed.references and (
        parsed.to
        or parsed.contract_evidence
        or parsed.variable
        or not (parsed.symbol or parsed.file)
    ):
        parser.error("--references 需要唯一源码目标，不能与路径、契约或变量查询混用")
    graph_query = (
        parsed.symbol is not None or parsed.file is not None or parsed.graph_stats
    )
    if parsed.contract_evidence and (
        not (
            parsed.symbol is not None
            or (parsed.file is not None and parsed.line is not None)
        )
        or parsed.rule
        or parsed.api is not None
        or parsed.graph_stats
        or parsed.to is not None
        or parsed.variable is not None
        or parsed.direction != "both"
    ):
        parser.error("--contract-evidence 需要唯一源码目标，不与其他查询混用")
    if not parsed.rule and not parsed.api and not graph_query:
        parser.error("提供 --symbol、--file --line、--graph-stats、--rule 或 --api")
    if parsed.file is not None and parsed.symbol is None and parsed.line is None:
        parser.error("仅指定 --file 无法确定目标；请提供 --symbol，或补充 --line")
    if parsed.line is not None and parsed.file is None:
        parser.error("--line 需要 --file 作为定位范围")
    if parsed.variable and not (
        parsed.symbol is not None
        or (parsed.file is not None and parsed.line is not None)
    ):
        parser.error("--variable 需要 --symbol，或 --file 与 --line")
    if parsed.repo is not None and not (parsed.api is not None or graph_query):
        parser.error("--repo 仅用于源码图或 API 查询")
    if parsed.to_file is not None and parsed.to is None:
        parser.error("--to-file 需要 --to")
    if parsed.to is not None and (
        parsed.direction == "both"
        or not (parsed.symbol is not None or parsed.file is not None)
        or parsed.variable is not None
        or parsed.graph_stats
        or parsed.rule
        or parsed.api is not None
    ):
        parser.error(
            "--to 需要唯一源码起点与 --direction callers 或 callees，不与其他查询混用"
        )
    if parsed.line is not None and parsed.line < 1:
        parser.error("--line 必须 >= 1")
    if not 1 <= parsed.depth <= 5:
        parser.error("--depth 必须在 1..5 范围内")
    if not 1 <= parsed.max_edges <= 80:
        parser.error("--max-edges 必须在 1..80 范围内")
    return parsed


def _source_snapshot(repo: Path):
    """读取权威工作树源码；不运行受审代码和测试。"""
    from runtime.src.analysis_snapshot import (
        directory_analysis_snapshot,
        worktree_analysis_snapshot,
    )
    from runtime.src.config import GuardConfig

    if not repo.is_dir():
        raise ValueError(f"不存在仓库目录: {repo}")
    if (repo / ".git").exists():
        return worktree_analysis_snapshot(repo, GuardConfig())
    return directory_analysis_snapshot(repo, GuardConfig())


def _render_api(
    repo: Path, query: str, limit: int, directory=None, machine=False
) -> str:
    """复用官方 API Catalog/BM25 和强摘要保鲜，不额外建立检索实现。"""
    _ensure_source_imports()
    from runtime.src.api_catalog import (
        search_api_catalog,
        api_catalog_context,
        search_output,
        apply_search_strategy,
    )
    from runtime.src.audit_target import resolve_target, build_parser
    from contextlib import redirect_stdout

    if not repo.is_dir():
        raise ValueError(f"不存在仓库目录: {repo}")
    with redirect_stdout(sys.stderr):
        target = resolve_target(build_parser().parse_args([str(repo)]))
        config, profile = api_catalog_context(target, None)
    root = target.root
    hits, metrics = search_api_catalog(
        root,
        search_output(root, directory),
        config,
        query,
        limit=limit,
    )
    hits = apply_search_strategy(profile, query, hits, root, limit)
    if machine:
        from dataclasses import asdict

        return (
            json.dumps(
                dict(metrics=metrics, hits=[asdict(h) for h in hits]),
                ensure_ascii=False,
            )
            + "\n"
        )
    output = [
        "# API Catalog 文档查询",
        "",
        f"能力描述：{query}；来源：现有 RQG API Catalog（BM25 Core）",
        f"source_digest=`{metrics['source_digest']}`；refresh=`{metrics['refresh_mode']}`",
        "此入口直接复用官方 doc-search 的索引和强内容摘要保鲜；默认使用项目外索引。",
        "BM25 候选只用于定位符号，不代表唯一 owner、真实调用链或业务正确性；未召回不等于不存在。",
        "",
    ]
    for rank, hit in enumerate(hits, 1):
        record = hit.record
        output.extend(
            [
                f"{rank}. `{record.symbol}` · `{record.path}:{record.line}` · "
                f"score={hit.score:.3f} · {record.language}/{record.visibility} · "
                f"provider={record.provider}@{record.provider_version or 'n/a'} · "
                f"binding={record.binding} · toolchain={record.toolchain_id or 'n/a'}",
                f"   - 签名：`{record.signature}`",
                f"   - 文档：{record.docstring.splitlines()[0] if record.docstring else '(无 docstring)'}",
            ]
        )
    if not hits:
        output.append("没有候选；继续检查源码与外部调用入口，不得推断能力不存在。")
    return "\n".join(output).rstrip() + "\n"


def _repository_file(repository: Path, file: str | None) -> str | None:
    """Resolve an optional source selector without permitting repository escape."""
    if file is None:
        return None
    requested = Path(file)
    resolved = (repository / requested).resolve()
    if (
        requested.is_absolute()
        or not resolved.is_relative_to(repository)
        or resolved == repository
    ):
        raise ValueError("--file 必须位于指定仓库内")
    if not resolved.is_file():
        raise ValueError(f"源码文件不存在: {file}")
    return resolved.relative_to(repository).as_posix()


def _select_native_declaration(
    declarations: tuple[dict[str, object], ...],
    symbol: str | None,
    file: str | None,
    line: int | None,
    *,
    allow_missing: bool = False,
) -> dict[str, object] | None:
    """Resolve one callable/class from native declarations and an optional location."""
    allowed = {"function", "method", "class"}
    candidates = [row for row in declarations if row["kind"] in allowed]
    if symbol is not None:
        matches = [row for row in candidates if row["declaration_id"] == symbol]
        if not matches:
            matches = [
                row
                for row in candidates
                if row["qualified_name"] == symbol
                or str(row["qualified_name"]).rsplit(".", 1)[-1] == symbol
            ]
    else:
        matches = candidates
    if file is not None:
        matches = [row for row in matches if row["source_path"] == file]
    if line is not None:
        matches = [
            row
            for row in matches
            if isinstance(row["source_range"], dict)
            and row["source_range"]["start_line"]
            <= line
            <= row["source_range"]["end_line"]
        ]
    if symbol is None and line is not None and matches:
        spans = [
            row["source_range"]["end_line"] - row["source_range"]["start_line"]
            for row in matches
        ]
        smallest = min(spans)
        matches = [
            row
            for row in matches
            if row["source_range"]["end_line"] - row["source_range"]["start_line"]
            == smallest
        ]
    if not matches and allow_missing:
        return None
    if len(matches) != 1:
        candidate_text = "\n".join(
            "  - `{}` @ `{}:{}`".format(
                row["qualified_name"],
                row["source_path"],
                row["source_range"]["start_line"],
            )
            for row in matches[:12]
        )
        hint = (
            "请使用 --file 限定文件；若同一文件仍有多个候选，再补充 --line。"
            if len(matches) > 1
            else "请检查符号拼写，或确认目标语言 Provider 已覆盖该文件。"
        )
        raise ValueError(
            f"目标必须唯一，匹配 {len(matches)} 个: {symbol or file}"
            + (f"\n候选：\n{candidate_text}" if candidate_text else "")
            + f"\n{hint}"
        )
    return matches[0]


def source_excerpt(
    repository: Path,
    relative_path: str,
    line: int,
    *,
    expected_sha256: str | None = None,
    radius: int = 2,
    show_definition: bool = False,
    source_range: dict[str, object] | None = None,
) -> tuple[list[str], bool]:
    """Read a bounded source excerpt and verify its native per-file digest when supplied.

    Args:
        repository: 源码仓库。
        relative_path: 相对仓库的文件名。
        line: 目标行号。
        expected_sha256: 可选的原生文件摘要。
        radius: 目标上下文半径。
        show_definition: 是否展开声明。
        source_range: 可选的原生声明范围。

    Returns:
        带行号的片段及其可用性。
    """
    source = (repository / relative_path).resolve()
    if not source.is_relative_to(repository) or not source.is_file():
        return ["    [源码文件当前不可读取]"], False
    try:
        content = source.read_bytes()
        digest = hashlib.sha256(content).hexdigest()
        if expected_sha256 is not None and digest != expected_sha256:
            return ["    [源码在 Graph 查询后发生变化；拒绝绑定当前文本]"], False
        lines = content.decode("utf-8-sig").splitlines()
    except (OSError, UnicodeError):
        return ["    [源码片段不可解码或不可读取]"], False
    if line < 1 or line > len(lines):
        return ["    [Graph 源码范围超出当前文件行数]"], False
    if source_range is not None:
        start = source_range["start_byte"]
        end = source_range["end_byte"]
        last_line = source_range["end_line"]
        if not (
            isinstance(start, int)
            and isinstance(end, int)
            and isinstance(last_line, int)
            and 0 <= start < end <= len(content)
            and line <= last_line <= len(lines)
            and content.count(b"\n", 0, start) + 1 == line
            and content.count(b"\n", 0, end - 1) + 1 == last_line
        ):
            return ["    [Graph 源码字节或行范围不合法]"], False
    if show_definition:
        from .evidence_summary import definition

        return definition(lines, line, relative_path, radius), True
    return [
        f"{' >' if number == line else '  '} {number:5}: {lines[number - 1]}"
        for number in range(max(1, line - radius), min(len(lines), line + radius) + 1)
    ], True


_TRACE_CACHE = contextvars.ContextVar("trace_cache", default=None)
_VARIABLE_NATIVE_CACHE = contextvars.ContextVar("variable_native_cache", default=None)


@contextmanager
def _trace_session(root, *, variable=False):
    """Enable cross-process reuse exclusively for interactive native evidence."""
    from .config import trace_cache_enabled
    from .trace_cache import trace_identity
    from .trace_edges import TraceSessionCache

    def generation():
        """读取当前会话的快照并绑定解析配置。

        Returns:
            当前代次键，无法安全复用时返回 None。
        """
        try:
            reply = _read_graph_document(root, "snapshot-key", ["snapshot-key"], None)
        except RuntimeError as error:
            if variable and "unknown command: snapshot-key" in str(error):
                return None
            raise
        if reply.get("schema") != "rqg.graph.snapshot_key.v1" or not reply.get(
            "sha256"
        ):
            raise ValueError("Graph 快照身份无效")
        if not reply["reusable"]:
            return None
        try:
            configuration = reply["configuration"]
            if variable:
                configuration += ":variable-eager"
            return reply["sha256"], trace_identity(root, "", configuration)
        except (OSError, RuntimeError):
            return None

    with graph_session(root, trace_only=not variable):
        if (
            _ACTIVE_GRAPH_SESSION.get() is None
            or CURRENT_IMAGE.get() is not None
            or not trace_cache_enabled()
        ):
            yield
            return
        identity = generation()
        cache = TraceSessionCache(root, identity) if identity else None
        token = _TRACE_CACHE.set(cache)
        variable_token = _VARIABLE_NATIVE_CACHE.set(
            (cache, identity[0]) if variable and cache is not None else None
        )
        try:
            yield
            if identity and identity != generation():
                raise RuntimeError("Graph 查询期间输入身份变化，请重试")
        finally:
            _VARIABLE_NATIVE_CACHE.reset(variable_token)
            _TRACE_CACHE.reset(token)
    if cache is not None:
        cache.commit()


def _trace_declarations(root, location=None):
    """获取当前快照的声明集，缓存未命中时查询原生进程。

    Args:
        location: 按文件定位调用图入口时需要投影的相对路径。
        root: 查询根目录。

    Returns:
        解码后的声明和覆盖信息。
    """
    cache = _TRACE_CACHE.get()
    if cache is None:
        return query_graph(root, "declarations")
    session = _ACTIVE_GRAPH_SESSION.get()
    filtered = location and session and session[-1].get("trace_roots")
    key = ["trace-roots", location] if filtered else "declarations"
    doc = cache.load(key)
    if doc is None:
        doc = _read_graph_document(
            root, "declarations", key if filtered else [key], None
        )
        result = _decode_graph(doc, "declarations")
        _stage_trace(cache, key, doc, result)
    else:
        result = _decode_graph(doc, "declarations")
    if filtered and result.coverage["workspace"].get("declaration_filter") not in (
        None,
        location,
    ):
        raise RuntimeError("Graph 声明投影范围不符")
    cache.declarations = doc
    return result


def _stage_trace(cache, selector, doc, result, *, reusable_edge=True):
    """只暂存有完整来源身份且独立于语义模型的成功响应。

    Args:
        cache: 可选的会话缓存。
        selector: 规范化查询键。
        doc: 原始响应文档。
        result: 解码后的状态和来源。
        reusable_edge: 此选择器是否可用于跨快照的静态调用边投影。

    Returns:
        无返回值。
    """
    if (
        cache is not None
        and not result.query_failed
        and not doc.get("provider_panics")
        and result.provider_run.get("sha256")
        and not result.provider_run.get("semantic_model_sha256")
        and result.snapshot.get("sha256")
        and result.status in {"COMPLETE", "PARTIAL"}
    ):
        cache.stage(selector, doc)
        if reusable_edge and result.operation == "calls":
            cache.stage_edge(*selector, doc)


def _prefetch_trace_hint(root, target, parsed, snapshot):
    """按历史访问顺序提交当前快照的任务，仅由实际遍历决定使用哪些结果。

    Args:
        root: 当前仓库根目录。
        target: 由当前快照解析的入口声明。
        parsed: 查询方向及预算。
        snapshot: 原生源码快照标识。

    Returns:
        按方向和声明定位的当前结果。无法预取时返回空字典。
    """
    cache = _TRACE_CACHE.get()
    session = _ACTIVE_GRAPH_SESSION.get()
    if cache is None or session is None or not session[-1].get("trace_plan"):
        return {}
    start = {"file": target["source_path"], "target_id": target["declaration_id"]}
    schedule = []
    for side, direction in (("callers", "incoming"), ("callees", "outgoing")):
        if parsed.direction not in ("both", side):
            continue
        hints = cache.traversal_hint(
            start, direction, parsed.depth, parsed.max_edges, snapshot
        )
        schedule.extend((direction, item) for item in hints)
    if not 2 <= len(schedule) <= 128:
        return {}
    try:
        reply = _read_graph_document(
            root, "calls-batch", ["calls-batch", "planned", json.dumps(schedule)], None
        )
    except GraphSessionUnusableError:
        raise
    except RuntimeError as error:
        # A historical target may no longer be reachable. A successful
        # fallback must independently recheck the current snapshot and graph.
        if "provider panic in trace schedule" not in str(error):
            raise
        sys.stderr.write(f"[QG evidence] 放弃历史调度，重新查询调用关系。{error}\n")
        return {}
    if (
        reply.get("schema") != "rqg.graph.calls_batch.v1"
        or reply.get("sha256") != snapshot
    ):
        raise RuntimeError("Graph 调用计划快照或协议不符")
    if reply.get("deferred"):
        return {}
    documents = {}
    for index, ((direction, selector), row) in enumerate(
        zip(schedule, reply["items"], strict=True)
    ):
        if row["index"] != index or any(row.get(k) != v for k, v in selector.items()):
            raise RuntimeError("Graph 调用计划目标不符")
        if "error" not in row:
            item = row["result"]
            item.pop("rqg_interactive_read_receipt", None)
            documents.setdefault(direction, {})[
                (selector["file"], selector["target_id"])
            ] = item
    return documents


def _call_frontier(root, nodes, direction, snapshot, prefetched=None):
    """Batch only misses and restore original BFS order before consuming the budget."""
    if _ACTIVE_GRAPH_SESSION.get() is None:
        return (
            query_graph(
                root,
                "calls",
                target_id=node["declaration_id"],
                file=node["source_path"],
                direction=direction,
            )
            for node in nodes
        )
    cache = _TRACE_CACHE.get()
    selectors = [
        {"file": n["source_path"], "target_id": n["declaration_id"]} for n in nodes
    ]
    # A prefetched prefix can exhaust the budget before the next miss.
    # Submit the tail only when the original BFS actually requests it.
    if prefetched:
        split = next(
            (
                i
                for i, item in enumerate(selectors)
                if (item["file"], item["target_id"]) not in prefetched
            ),
            len(nodes),
        )
        if 0 < split < len(nodes):
            return itertools.chain.from_iterable(
                _call_frontier(root, group, direction, snapshot, prefetched)
                for group in (nodes[:split], nodes[split:])
            )
    documents = []
    prefetched_slots = []
    for i, selector in enumerate(selectors):
        key = (selector["file"], selector["target_id"])
        if prefetched and key in prefetched:
            documents.append(prefetched.pop(key))
            prefetched_slots.append(i)
        else:
            documents.append(cache.edge(direction, selector) if cache else None)
    slots = [i for i, d in enumerate(documents) if d is None]
    if slots:
        missing = [selectors[i] for i in slots]
        reply = _read_graph_document(
            root, "calls-batch", ["calls-batch", direction, json.dumps(missing)], None
        )
        if (
            reply.get("schema") != "rqg.graph.calls_batch.v1"
            or reply.get("sha256") != snapshot
        ):
            raise RuntimeError("Graph 调用批次快照或协议不符")
        for index, (slot, row) in enumerate(zip(slots, reply["items"], strict=True)):
            if row.get("index") != index or any(
                row.get(k) != v for k, v in selectors[slot].items()
            ):
                raise RuntimeError("Graph 调用批次返回顺序或目标不符")
            documents[slot] = (
                RuntimeError(row["error"]) if "error" in row else row["result"]
            )
    results = []
    for selector, doc in zip(selectors, documents, strict=True):
        if isinstance(doc, RuntimeError):
            results.append(doc)
            continue
        result = _decode_graph(doc, "calls")
        if (
            result.snapshot.get("sha256") != snapshot
            or doc["direction"] != direction
            or len(doc["targets"]) != 1
            or doc["targets"][0]["declaration_id"] != selector["target_id"]
            or doc["targets"][0]["source_path"] != selector["file"]
        ):
            raise RuntimeError("Graph 调用项与声明不匹配")
        results.append(result)
    for slot in slots + prefetched_slots:
        if not isinstance(results[slot], RuntimeError):
            _stage_trace(
                cache, [direction, selectors[slot]], documents[slot], results[slot]
            )
    return iter(results)


def native_call_edges(
    repository: Path,
    target: dict[str, object],
    direction: str,
    depth: int,
    budget: int,
    snapshot_sha256: str,
    *,
    prefetched=None,
) -> tuple[
    list[dict[str, object]],
    list[dict[str, object]],
    list[dict[str, object]],
    bool,
]:
    """Collect bounded native call facts and the ProviderRun for every query.

    Args:
        repository: 源码仓库。
        target: 起始声明。
        direction: 调用方或被调用方。
        depth: 最多遍历的层数。
        budget: 可展示的边数上限。
        snapshot_sha256: 本轮快照摘要。
        prefetched: 按方向与声明定位的当前快照预取结果。

    Returns:
        调用边、诊断、原生运行凭证和截断标志。
    """
    initial_name = str(target["qualified_name"])
    pending = [(target, (initial_name,), 0)]
    visited = {str(target["declaration_id"])}
    selected: list[dict[str, object]] = []
    diagnostics: list[dict[str, object]] = []
    provider_runs: list[dict[str, object]] = []
    seen_edges: set[tuple[object, ...]] = set()
    cursor = 0
    truncated = False
    native_direction = "incoming" if direction == "callers" else "outgoing"

    cache = _TRACE_CACHE.get()
    hint_target = {"file": target["source_path"], "target_id": target["declaration_id"]}
    plan = None if prefetched is None else prefetched.get(native_direction)
    visited_selectors = []
    frontier_end = 0
    while cursor < len(pending) and len(selected) < budget:
        current, chain, level = pending[cursor]
        cursor += 1
        if level >= depth:
            continue
        if cursor > frontier_end:
            frontier_end = len(pending)
            frontier = _call_frontier(
                repository,
                [item[0] for item in pending[cursor - 1 : frontier_end]],
                native_direction,
                snapshot_sha256,
                plan,
            )
        visited_selectors.append(
            {"file": current["source_path"], "target_id": current["declaration_id"]}
        )
        result = next(frontier)
        if isinstance(result, RuntimeError):
            raise result
        if result.snapshot.get("sha256") != snapshot_sha256:
            raise RuntimeError("Graph 查询之间的 SourceSnapshot 身份发生变化")
        provider_runs.append(
            {
                "operation": "calls",
                "direction": direction,
                "target": str(current["qualified_name"]),
                "sha256": result.provider_run.get("sha256"),
                "bifrost_version": result.provider_run.get("bifrost_version"),
                "status": result.status,
                "target_coverage": tuple(
                    row
                    for row in result.coverage.get("target_coverage", ())
                    if row["target_id"] == current["declaration_id"]
                ),
                "entry_coverage": tuple(
                    row
                    for row in result.coverage.get("entry_coverage", ())
                    if row["declaration_id"] == current["declaration_id"]
                ),
            }
        )
        if result.query_failed:
            raise RuntimeError(f"Graph calls 查询失败: {current['qualified_name']}")
        query_coverage = result.coverage.get("query", {})
        completion = (
            query_coverage.get("completion")
            if isinstance(query_coverage, dict)
            else None
        )
        if result.call_limit_reached or completion == "budget_exhausted":
            truncated = True
        elif completion != "complete":
            diagnostics.append(
                {
                    "operation": "calls",
                    "direction": direction,
                    "status": "PARTIAL",
                    "reason": "native_call_query_completion_missing_or_unknown",
                }
            )
        diagnostics.extend(
            {"operation": "calls", "direction": direction, **item}
            for item in result.diagnostics
        )
        for omission in result.coverage["omissions"]:
            diagnostics.append(
                {"operation": "calls", "direction": direction, "omission": omission}
            )
        for record_index, record in enumerate(result.records):
            caller = record["caller"]
            callee = record["callee"]
            if not isinstance(caller, dict) or not isinstance(callee, dict):
                diagnostics.append(
                    {
                        "operation": "calls",
                        "reason": "native_call_record_missing_endpoint",
                    }
                )
                continue
            call_range = record["call_range"]
            if not isinstance(call_range, dict):
                diagnostics.append(
                    {
                        "operation": "calls",
                        "reason": "native_call_record_missing_source_range",
                    }
                )
                continue
            key = (
                caller["declaration_id"],
                callee["declaration_id"],
                record["source_path"],
                call_range["start_byte"],
                call_range["end_byte"],
            )
            if key in seen_edges:
                continue
            seen_edges.add(key)
            other = caller if direction == "callers" else callee
            other_name = str(other["qualified_name"])
            next_chain = (
                (other_name,) + chain
                if direction == "callers"
                else chain + (other_name,)
            )
            selected.append(
                {"record": record, "chain": next_chain, "direction": direction}
            )
            if record["proof"] == "proven" and level + 1 < depth:
                declaration_id = other["declaration_id"]
                if isinstance(declaration_id, str) and declaration_id not in visited:
                    visited.add(declaration_id)
                    pending.append((other, next_chain, level + 1))
            if len(selected) >= budget:
                truncated = truncated or record_index + 1 < len(result.records)
                break
        if result.status in ("PARTIAL", "UNSUPPORTED", "ERROR"):
            diagnostics.append(
                {
                    "operation": "calls",
                    "direction": direction,
                    "status": result.status,
                    "target": current["qualified_name"],
                }
            )
    truncated = truncated or cursor < len(pending)
    if cache is not None and prefetched is not None:
        cache.stage_traversal_hint(
            hint_target,
            native_direction,
            depth,
            budget,
            snapshot_sha256,
            visited_selectors,
        )
    return selected, diagnostics, provider_runs, truncated


_CALL_SEMANTIC_DIAGNOSTIC_CODES = frozenset(
    {
        "defaulted_formal_witness",
        "missing_required_argument",
        "argument_binding_incomplete",
        "argument_binding_unavailable",
        "return_source_witness",
        "return_source_unavailable",
    }
)


def confirm_graph_snapshot(repository, declarations):
    """Revalidate the session source and models, keeping the actual receipt.
    Args:
        repository: 本次查询的仓库根目录。
        declarations: 需要复核快照身份的原生声明结果。

    Returns:
        快照一致时正常返回，否则抛出异常。
    """
    snapshot = declarations.snapshot["sha256"]
    if (
        _ACTIVE_GRAPH_SESSION.get() is not None
        and declarations.coverage.get("workspace", {}).get("session_snapshot_check")
        is True
    ):
        receipt = _read_graph_document(
            repository, "verify-snapshot", ["verify-snapshot"], None
        )
        provider = receipt.get("provider_run", {})
        if (
            receipt.get("schema") != "rqg.graph.snapshot_check.v1"
            or receipt.get("sha256") != snapshot
            or not provider.get("sha256")
            or provider.get("termination", {}).get("status") != "complete"
            or provider.get("semantic_model_sha256")
            != declarations.provider_run.get("semantic_model_sha256")
        ):
            raise RuntimeError("Graph 会话快照或模型核验失败")
        return "verify-snapshot", provider, declarations.status
    final = query_graph(repository, "declarations")
    if final.query_failed or final.snapshot["sha256"] != snapshot:
        raise RuntimeError("Evidence 渲染期间源码快照发生变化，拒绝返回混合版本证据")
    return "declarations", final.provider_run, final.status


def _query_relation_path(
    repository: Path,
    source: dict[str, object],
    target: dict[str, object],
    declarations: GraphQueryResult,
    depth: int,
    budget: int,
) -> dict[str, object]:
    """Search one directed static CALLS path using native, source-bound facts.

    Args:
        repository: Repository root shared by all Graph requests.
        source: Uniquely selected caller declaration from ``declarations``.
        target: Uniquely selected destination declaration from the same snapshot.
        declarations: Initial Graph declaration result and snapshot identity.
        depth: Maximum number of call edges in a path.
        budget: Maximum returned call sites examined across the search.

    Returns:
        A bounded relation result with MUST/MAY witness, or NOT_REACHABLE only
        after a closed search; otherwise INCONCLUSIVE with UNKNOWN frontiers.
        MUST denotes a statically proven chain of unique call targets, not
        guaranteed runtime execution. Raw provider provenance is retained.
    """
    if depth < 1 or budget < 1:
        raise ValueError("关系路径深度和边预算必须为正整数")
    if source["kind"] not in ("function", "method") or target["kind"] not in (
        "function",
        "method",
    ):
        raise ValueError("CALLS 路径需要函数或方法作为两端")
    root = repository.resolve(strict=True)
    snapshot = declarations.snapshot["sha256"]
    initial_coverage = declarations.snapshot["coverage"]
    if source not in declarations.records or target not in declarations.records:
        raise ValueError("关系路径两端必须来自同一声明查询")
    frontiers: list[dict[str, object]] = []
    initial_declaration_coverage_closed = (
        declarations.status == "COMPLETE"
        and initial_coverage["listing_complete"] is True
        and initial_coverage["scope"]["kind"] == "whole_workspace"
        and initial_coverage["omitted_files"] == 0
        and not initial_coverage["omissions"]
        and declarations.provider_run["termination"]["status"] == "complete"
    )
    if not initial_declaration_coverage_closed:
        frontiers.append({"reason": "declaration_coverage_open"})
    source_id = str(source["declaration_id"])
    target_id = str(target["declaration_id"])
    pending = [(source, (), "MUST")]
    seen = {(source_id, "MUST")}
    # Only reuse call results within this bounded search, never maintain a second index.
    observed: dict[str, list[tuple[dict[str, object], dict[str, object]]]] = {}
    provider_runs = [declarations.provider_run]
    queries = []
    remaining = budget
    witness: tuple[dict[str, object], ...] | None = None
    certainty = "UNKNOWN"
    cursor = 0
    while cursor < len(pending) and certainty != "MUST":
        current, steps, path_certainty = pending[cursor]
        cursor += 1
        current_id = str(current["declaration_id"])
        # A MAY prefix can never improve an existing witness to MUST.
        if witness is not None and path_certainty == "MAY":
            continue
        if len(steps) >= depth:
            frontiers.append({"reason": "depth_budget", "declaration_id": current_id})
            continue
        if current_id not in observed:
            if remaining == 0:
                frontiers.append(
                    {"reason": "edge_budget", "declaration_id": current_id}
                )
                continue
            result = query_graph(
                root,
                "calls",
                target_id=current_id,
                file=str(current["source_path"]),
                direction="outgoing",
                # The provider bounds native sites independently. A function
                # may have many unresolved sites but only a few graph edges.
            )
            if result.snapshot["sha256"] != snapshot:
                raise RuntimeError("关系路径查询期间 SourceSnapshot 发生变化")
            if not result.provider_run.get("sha256"):
                raise RuntimeError("关系路径查询缺少有效 ProviderRun")
            if result.query_failed:
                termination = result.provider_run.get("termination", {})
                status = termination.get("status", result.status)
                reason = termination.get("reason", "unknown")
                if status != "budget_exhausted" or result.coverage.get(
                    "provider_panics"
                ):
                    raise RuntimeError(
                        f"关系路径查询中止 {current['source_path']} {status} {reason}"
                    )
                provider_runs.append(result.provider_run)
                frontiers.append(
                    {
                        "reason": reason,
                        "termination": status,
                        "declaration_id": current_id,
                        "file": current["source_path"],
                        "remaining": remaining,
                        "provider_run": result.provider_run["sha256"],
                    }
                )
                break
            provider_runs.append(result.provider_run)
            coverage = result.coverage
            workspace_coverage = coverage["workspace"]
            query_coverage = coverage["query"]
            relation_diagnostics = tuple(
                item
                for item in result.diagnostics
                if item.get("code") not in _CALL_SEMANTIC_DIAGNOSTIC_CODES
            )
            query_closed = (
                result.status == "COMPLETE"
                and coverage.get("proof_authority") == ["native"]
                and workspace_coverage["has_coverage_gaps"] is False
                and workspace_coverage["files_omitted"] == 0
                and workspace_coverage["files_unsupported"] == 0
                and workspace_coverage["provider_panics"] == 0
                and query_coverage["completion"] == "complete"
                and query_coverage["targets_partial"] == 0
                and query_coverage["targets_truncated"] == 0
                and query_coverage["targets_cancelled"] == 0
                and query_coverage["targets_complete"]
                == query_coverage["targets_queried"]
                and result.provider_run["termination"]["status"] == "complete"
                and not coverage["omissions"]
                and not relation_diagnostics
            )
            queries.append(
                {
                    "declaration_id": current_id,
                    "provider_run": result.provider_run["sha256"],
                    "status": result.status,
                    "query_complete": query_closed,
                    "coverage": coverage,
                    "diagnostics": result.diagnostics,
                }
            )
            workspace_calls = coverage.get("workspace_calls", {})
            if (
                not query_closed
                or workspace_calls.get("external_terminal_sites", 1) != 0
                or workspace_calls.get("unproven", 1) != 0
            ):
                frontiers.append(
                    {
                        "reason": "open_call_frontier",
                        "declaration_id": current_id,
                        "provider_run": result.provider_run["sha256"],
                        "coverage": coverage,
                        "diagnostics": result.diagnostics,
                    }
                )
            selected = result.records[:remaining]
            if len(selected) < len(result.records):
                frontiers.append(
                    {"reason": "edge_budget", "declaration_id": current_id}
                )
            remaining -= len(selected)
            candidates: dict[tuple[object, ...], set[str]] = {}
            for record in result.records:
                site = record["call_range"]
                key = (record["source_path"], site["start_byte"], site["end_byte"])
                if key not in candidates:
                    candidates[key] = set()
                candidates[key].add(str(record["callee"]["declaration_id"]))
            edges = []
            for record in selected:
                caller, callee, site = (
                    record["caller"],
                    record["callee"],
                    record["call_range"],
                )
                path, digest = str(record["source_path"]), record["source_sha256"]
                key = (path, site["start_byte"], site["end_byte"])
                if caller["declaration_id"] != current_id or not isinstance(
                    digest, str
                ):
                    frontiers.append(
                        {"reason": "invalid_call_anchor", "record": record}
                    )
                    continue
                _, verified = source_excerpt(
                    root,
                    path,
                    int(site["start_line"]),
                    expected_sha256=digest,
                    radius=0,
                    source_range=site,
                )
                if not verified:
                    frontiers.append(
                        {"reason": "invalid_call_anchor", "record": record}
                    )
                    continue
                edge_certainty = (
                    "MUST"
                    if query_closed
                    and record["proof"] == "proven"
                    and len(candidates[key]) == 1
                    else "MAY"
                )
                if edge_certainty == "MAY":
                    frontiers.append(
                        {"reason": "non_must_call", "declaration_id": current_id}
                    )
                edges.append(
                    (
                        callee,
                        {
                            "relation": "CALLS",
                            "source_id": current_id,
                            "target_id": callee["declaration_id"],
                            "source_symbol": caller["qualified_name"],
                            "target_symbol": callee["qualified_name"],
                            "certainty": edge_certainty,
                            "proof": record["proof"],
                            "source_path": path,
                            "source_sha256": digest,
                            "source_range": site,
                            "provider_run": result.provider_run["sha256"],
                            "query_scope": result.provider_run["query_scope"],
                            "call_context": record,
                        },
                    )
                )
            observed[current_id] = edges
        for callee, step in observed[current_id]:
            next_certainty = (
                "MUST" if path_certainty == step["certainty"] == "MUST" else "MAY"
            )
            identity = (str(callee["declaration_id"]), next_certainty)
            if identity[0] == target_id:
                if witness is None or next_certainty == "MUST":
                    witness, certainty = (*steps, step), next_certainty
                if certainty == "MUST":
                    break
                continue
            if identity not in seen:
                seen.add(identity)
                pending.append((callee, (*steps, step), next_certainty))
    # Positive paths need source continuity. A negative proof additionally
    # requires a fresh complete declaration inventory at the end of the search.
    declaration_runs = [str(declarations.provider_run["sha256"])]
    if witness is not None:
        operation, final_run, status = confirm_graph_snapshot(root, declarations)
        if operation == "declarations":
            declaration_runs.append(str(final_run["sha256"]))
        final_declaration_coverage_closed = (
            initial_declaration_coverage_closed and status == "COMPLETE"
        )
    else:
        final = query_graph(root, "declarations")
        if final.query_failed or final.snapshot["sha256"] != snapshot:
            raise RuntimeError("关系路径渲染期间源码快照发生变化")
        final_run = final.provider_run
        declaration_runs.append(str(final_run["sha256"]))
        final_coverage = final.snapshot["coverage"]
        final_declaration_coverage_closed = (
            final.status == "COMPLETE"
            and final_coverage["listing_complete"] is True
            and final_coverage["scope"]["kind"] == "whole_workspace"
            and final_coverage["omitted_files"] == 0
            and not final_coverage["omissions"]
            and final_run["termination"]["status"] == "complete"
        )
    provider_runs.append(final_run)
    if not final_declaration_coverage_closed:
        frontiers.append({"reason": "final_declaration_coverage_open"})

    search_exhausted = (
        cursor >= len(pending)
        and witness is None
        and not any(item.get("termination") == "budget_exhausted" for item in frontiers)
    )
    provider_runs_terminated = all(
        item["termination"]["status"] == "complete" for item in provider_runs
    )
    all_call_queries_closed = bool(queries) and all(
        item["query_complete"] for item in queries
    )
    closure_complete = (
        witness is None
        and search_exhausted
        and not frontiers
        and initial_declaration_coverage_closed
        and final_declaration_coverage_closed
        and provider_runs_terminated
        and all_call_queries_closed
    )
    if witness is not None:
        status = certainty
    else:
        status = "NOT_REACHABLE" if closure_complete else "INCONCLUSIVE"
    closure = {
        "status": (
            "CLOSED"
            if closure_complete
            else (
                "OPEN_WITH_POSITIVE_WITNESS"
                if witness is not None and frontiers
                else (
                    "NOT_REQUIRED_FOR_POSITIVE_WITNESS"
                    if witness is not None
                    else "OPEN"
                )
            )
        ),
        "complete": closure_complete,
        "source_snapshot": snapshot,
        "fixpoint_reached": search_exhausted,
        "provider_runs_terminated": provider_runs_terminated,
        "declaration_coverage_complete": (
            initial_declaration_coverage_closed and final_declaration_coverage_closed
        ),
        "all_call_queries_closed": all_call_queries_closed,
        "query_count": len(queries),
        "declaration_provider_runs": declaration_runs,
        "snapshot_confirmation": str(final_run["sha256"]),
        "queried_declarations": sorted(
            {str(item["declaration_id"]) for item in queries}
        ),
        "call_provider_runs": [str(item["provider_run"]) for item in queries],
        "unexpanded_declarations": sorted(
            {str(item[0]["declaration_id"]) for item in pending[cursor:]}
        ),
        "frontier_count": len(frontiers),
    }
    return {
        "relation_family": "CALLS",
        "source_id": source_id,
        "target_id": target_id,
        "source_symbol": source["qualified_name"],
        "target_symbol": target["qualified_name"],
        "source_snapshot": snapshot,
        "status": status,
        "certainty": certainty,
        "scope": {
            "max_depth": depth,
            "max_edges": budget,
            "examined_edges": budget - remaining,
        },
        "witness": witness if witness is not None else (),
        "frontiers": frontiers,
        "closure": closure,
        "provider_runs": provider_runs,
        "declaration_coverage": initial_coverage,
        "queries": queries,
    }


def _render_native_calls(
    repository: Path,
    target: dict[str, object],
    parsed: argparse.Namespace,
    snapshot_sha256: str,
    initial_status: str,
) -> tuple[list[str], list[dict[str, object]], list[dict[str, object]], str, bool]:
    """Render bounded proven callers/callees and preserve query provenance."""
    output: list[str] = []
    diagnostics: list[dict[str, object]] = []
    provider_runs: list[dict[str, object]] = []
    status = initial_status
    truncated = False
    directions = (
        ("callers", "callees") if parsed.direction == "both" else (parsed.direction,)
    )
    prefetched = _prefetch_trace_hint(repository, target, parsed, snapshot_sha256)
    for direction in directions:
        remaining = parsed.max_edges
        edges, found_diagnostics, found_provider_runs, was_truncated = (
            native_call_edges(
                repository,
                target,
                direction,
                parsed.depth,
                remaining,
                snapshot_sha256,
                prefetched=prefetched,
            )
        )
        diagnostics.extend(found_diagnostics)
        provider_runs.extend(found_provider_runs)
        truncated = truncated or was_truncated
        if any(
            item.get("status") in ("PARTIAL", "UNSUPPORTED")
            for item in found_diagnostics
        ):
            status = "PARTIAL"
        output.extend(
            [f"## {direction}: Rust Graph 静态调用（深度 {parsed.depth}）", ""]
        )
        if not edges:
            output.append(
                "- 当前 Graph 查询未返回该方向的 call site；动态调用、回调、反射及未覆盖范围仍为 UNKNOWN。"
            )
        for item in edges:
            record = item["record"]
            proof = record["proof"]
            relation = (
                "DIRECT_CALL, resolved"
                if proof == "proven"
                else "UNKNOWN, unproven call candidate"
            )
            output.append("- `" + "` → `".join(item["chain"]) + f"` [{relation}]")
            call_line = int(record["call_range"]["start_line"])
            call_path = str(record["source_path"])
            output.append(
                f"  - CALL SITE `{call_path}:{call_line}` · "
                f"kind={record.get('call_kind', 'unknown')} · proof={proof} · "
                f"proof_authority={record.get('proof_authority', 'unknown')}"
            )
            source_sha = record.get("source_sha256")
            if isinstance(source_sha, str):
                output.append(f"  - source_sha256=`{source_sha}`")
                call_excerpt, verified = source_excerpt(
                    repository,
                    call_path,
                    call_line,
                    expected_sha256=source_sha,
                    radius=parsed.snippet_lines
                    if parsed.snippet_lines is not None
                    else (2 if parsed.full else 0),
                )
                output.extend(call_excerpt)
                if not verified:
                    status = "PARTIAL"
            else:
                output.append(
                    "  - [UNKNOWN] Graph 未提供该调用文件的 SHA256，省略源码片段。"
                )
    return output, diagnostics, provider_runs, status, truncated


def _native_json_edges(repository, target, parsed, snapshot_sha256):
    """Collect directed call edges and preserve all coverage notes for JSON output."""
    prefetched = _prefetch_trace_hint(repository, target, parsed, snapshot_sha256)
    edges_by_side = {}
    diagnostics = []
    provider_runs = []
    truncated = False
    for side in ("callers", "callees"):
        if parsed.direction not in ("both", side):
            continue
        edges, notes, runs, cut = native_call_edges(
            repository,
            target,
            side,
            parsed.depth,
            parsed.max_edges,
            snapshot_sha256,
            prefetched=prefetched,
        )
        edges_by_side[side] = edges
        diagnostics.extend(notes)
        provider_runs.extend(runs)
        truncated |= cut
    return edges_by_side, diagnostics, provider_runs, truncated


def _render_native_evidence(
    parsed: argparse.Namespace, repository: Path
) -> tuple[str, int]:
    """保留原生 Evidence；未导出的 Python 局部参数使用独立源码证据领域。"""
    relative_file = _repository_file(repository, parsed.file)
    variable = parsed.variable is not None
    trace = parsed.to is None and not parsed.references and not parsed.contract_evidence
    session = (
        _trace_session(repository, variable=variable)
        if trace
        else graph_session(repository)
    )
    with session:
        location = (
            relative_file if trace and not variable and parsed.symbol is None else None
        )
        declarations = _trace_declarations(repository, location)
        if declarations.query_failed:
            raise RuntimeError("Graph declarations 查询失败")
        snapshot_sha256 = declarations.snapshot.get("sha256")
        provider_sha256 = declarations.provider_run.get("sha256")
        if not isinstance(snapshot_sha256, str) or not isinstance(provider_sha256, str):
            raise RuntimeError(
                "Graph declarations 缺少 SourceSnapshot / ProviderRun 身份"
            )
        candidates = tuple(
            row
            for row in declarations.records
            if not parsed.kind or row["kind"] == parsed.kind
        )
        target = _select_native_declaration(
            candidates,
            parsed.symbol,
            relative_file,
            parsed.line,
            allow_missing=True,
        )
        if parsed.variable is not None:
            from .evidence_variables import render_variable_context

            return render_variable_context(
                parsed,
                repository,
                declarations,
                target,
                relative_file or (target["source_path"] if target else None),
            )
        if (
            target is None
            and parsed.to is None
            and not parsed.kind
            and not parsed.references
        ):
            from .evidence_parameters import (
                source_parameter_document,
                render_source_parameters,
            )

            source_contract = source_parameter_document(
                repository,
                declarations,
                symbol=parsed.symbol,
                file=relative_file,
                line=parsed.line,
                max_calls=parsed.max_edges,
                nested_only=True,
            )
            if source_contract is not None:
                rendered = (
                    json.dumps(source_contract, ensure_ascii=False, indent=2) + "\n"
                    if parsed.contract_evidence or parsed.json
                    else render_source_parameters(source_contract)
                )
                return rendered, 0
        if target is None:
            target = _select_native_declaration(
                candidates,
                parsed.symbol,
                relative_file,
                parsed.line,
            )
        if parsed.contract_evidence:
            if target["kind"] not in {"function", "method"}:
                raise ValueError("契约证据目标必须是函数或方法")
            contract_input = build_contract_evidence_input(
                repository, declarations, target
            )
            result = query_graph(
                repository,
                "contract-evidence",
                target_id=str(target["declaration_id"]),
                file=str(target["source_path"]),
                contract_input=contract_input,
            )
            if result.snapshot.get("sha256") != snapshot_sha256:
                raise RuntimeError("契约证据与声明查询的源码快照不一致")
            if result.native_document is None:
                raise RuntimeError("Graph 未返回原生契约证据")
            document = result.native_document
            if str(target["source_path"]).endswith(".py"):
                from .evidence_parameters import source_parameter_document

                source_contract = source_parameter_document(
                    repository,
                    declarations,
                    symbol=str(target["qualified_name"]),
                    file=str(target["source_path"]),
                    line=None,
                    max_calls=parsed.max_edges,
                )
                if source_contract is not None:
                    document = {
                        **document,
                        "source_parameter_contract": source_contract,
                    }
            return (
                json.dumps(document, ensure_ascii=False, indent=2) + "\n",
                2 if result.query_failed else 0,
            )
        if parsed.to is not None:
            destination = _select_native_declaration(
                declarations.records,
                parsed.to,
                _repository_file(repository, parsed.to_file),
                None,
            )
            source, destination = (
                (destination, target)
                if parsed.direction == "callers"
                else (target, destination)
            )
            result = _query_relation_path(
                repository,
                source,
                destination,
                declarations,
                parsed.depth,
                parsed.max_edges,
            )
            interrupted = any(
                item.get("termination") == "budget_exhausted"
                for item in result["frontiers"]
            )
            code = 2 if interrupted else 0
            if not parsed.full and not parsed.json:
                from .evidence_summary import path_summary

                return path_summary(result), code
            return json.dumps(result, ensure_ascii=False, indent=2) + "\n", code
        source_range = target["source_range"]
        target_line = int(source_range["start_line"])
        target_name = str(target["qualified_name"])
        output = [
            "# 仓库证据 Trace（静态，非运行时 Traceback；Rust Graph 原生事实）",
            "",
            f"来源：`{repository}` · SourceSnapshot=`{snapshot_sha256}`",
            f"Declaration ProviderRun=`{provider_sha256}` · "
            f"Bifrost `{declarations.provider_run.get('bifrost_version', 'unknown')}`",
            f"目标：`{target_name}` @ `{target['source_path']}:{target_line}` · `{target['kind']}`",
            "",
            "**OPEN_WORLD**：Graph 返回的 proven call site 是源码静态绑定，不证明该路径在运行时执行；unproven、partial、unsupported、遗漏及动态调用均保留 UNKNOWN。旧 Python Graph 不再补充跨语言精确调用边。",
            "",
            "## 定义及所在代码",
            "",
        ]
        excerpt, target_source_verified = source_excerpt(
            repository,
            str(target["source_path"]),
            target_line,
            radius=parsed.context
            if parsed.context is not None
            else (2 if parsed.full else 0),
            show_definition=not parsed.full,
        )
        if not parsed.full:
            output = [
                f"{target_name}  {target['source_path']}:{target_line}  [{target['kind']}]"
            ]
        output.extend(excerpt)
        diagnostics = [
            {"operation": "declarations", **item} for item in declarations.diagnostics
        ]
        provider_runs = [
            {
                "operation": "declarations",
                "direction": "workspace",
                "target": "workspace",
                "sha256": provider_sha256,
                "bifrost_version": declarations.provider_run.get("bifrost_version"),
                "status": declarations.status,
            }
        ]
        overall_status = declarations.status
        if not target_source_verified:
            overall_status = "PARTIAL"
        truncated = False
        payload = {}
        match (parsed.references, target["kind"], parsed.json, parsed.full):
            case (True, _, _, _):
                from .evidence_summary import reference_summary

                refs = query_graph(
                    repository,
                    "references",
                    target_id=target["declaration_id"],
                    file=target["source_path"],
                )
                if refs.query_failed or refs.snapshot.get("sha256") != snapshot_sha256:
                    raise RuntimeError("引用查询失败或源码快照不一致")
                payload["references"] = refs.native_document
                output.extend(reference_summary(refs, parsed.max_edges))
                if parsed.full:
                    output.append(
                        json.dumps(refs.native_document, ensure_ascii=False, indent=2)
                    )
                diagnostics.extend(refs.diagnostics)
                if refs.status != "COMPLETE":
                    overall_status = "PARTIAL"
            case (_, "class", _, _):
                from .evidence_hierarchy import hierarchy_stack

                current = [
                    f"{target_name}  {target['source_path']}:{target_line}",
                    *excerpt,
                ]
                stack, notes, runs, truncated = hierarchy_stack(
                    repository, target, parsed, snapshot_sha256, current
                )
                payload["hierarchy"] = stack
                if parsed.full:
                    output.extend(stack)
                else:
                    output = stack
                diagnostics.extend(notes)
                provider_runs.extend(runs)
                if notes or truncated:
                    overall_status = "PARTIAL"
            case (_, _, True, _):
                payload["edges"], notes, runs, truncated = _native_json_edges(
                    repository, target, parsed, snapshot_sha256
                )
                diagnostics.extend(notes)
                provider_runs.extend(runs)
                overall_status = "PARTIAL" if notes or truncated else overall_status
            case (_, _, _, False):
                from .evidence_summary import call_stack

                output, notes, degrees, overall_status, truncated = call_stack(
                    repository, target, parsed, snapshot_sha256, overall_status, output
                )
                diagnostics.extend(notes)
                output.insert(0, f"调用 Trace · {target_name}  {degrees}")
            case _:
                section, found_diagnostics, found_provider_runs, status, truncated = (
                    _render_native_calls(
                        repository, target, parsed, snapshot_sha256, overall_status
                    )
                )
                output.extend(section)
                diagnostics.extend(found_diagnostics)
                provider_runs.extend(found_provider_runs)
                overall_status = status
        operation, receipt, status = confirm_graph_snapshot(repository, declarations)
        provider_runs.append(
            {
                "operation": operation,
                "direction": "final-snapshot-check",
                "target": "workspace",
                "sha256": receipt.get("sha256"),
                "bifrost_version": receipt.get("bifrost_version"),
                "status": status,
            }
        )
        if status != "COMPLETE" and overall_status == "COMPLETE":
            overall_status = "PARTIAL"
        if parsed.json:
            return json.dumps(
                dict(
                    target=target,
                    definition=excerpt,
                    source_snapshot=snapshot_sha256,
                    status=overall_status,
                    open_world=True,
                    truncated=truncated,
                    provider_runs=provider_runs,
                    diagnostics=diagnostics,
                    **payload,
                ),
                ensure_ascii=False,
            ) + "\n", 0
        if truncated:
            output.extend(
                [
                    "",
                    "- **TRUNCATED**：已达到 `--max-edges` 预算；未查询的 frontier 保持 UNKNOWN。",
                ]
            )
        if not parsed.full:
            from .evidence_summary import compact

            output.insert(
                1,
                f"静态 · {overall_status} · OPEN_WORLD · 诊断 {len(diagnostics)} · --full 展开",
            )
            return compact(output), 0
        output.extend(["", "## Graph ProviderRun 记录", ""])
        for run in provider_runs:
            run_sha = run["sha256"]
            identity = f"`{run_sha}`" if isinstance(run_sha, str) else "[UNKNOWN]"
            version = run["bifrost_version"] or "unknown"
            output.append(
                f"- `{run['operation']}/{run['direction']}` "
                f"target=`{run['target']}` · ProviderRun={identity} · "
                f"Bifrost `{version}` · status={run['status']}"
            )
            for coverage in run.get("target_coverage", ()):
                termination = coverage["termination"]
                output.append(
                    f"  - 调用覆盖：proof_authority={coverage['proof_authority']} · "
                    f"caller_inventory={coverage['caller_inventory']} · "
                    f"termination={termination['status']} · "
                    f"truncated={str(coverage['truncated']).lower()} · "
                    f"cancelled={str(coverage['cancelled']).lower()}"
                )
                if "reason" in termination:
                    output.append(f"  - 结束原因：`{termination['reason']}`")
            for coverage in run.get("entry_coverage", ()):
                output.append(
                    f"  - 入口覆盖：entry_inventory={coverage['entry_inventory']} · "
                    f"written_caller_inventory={coverage['written_caller_inventory']}"
                )
                if coverage["open_reasons"]:
                    output.append(
                        "  - 开放原因："
                        + "; ".join(
                            f"`{reason}`" for reason in coverage["open_reasons"]
                        )
                    )
        output.extend(["", f"**Graph 状态**：{overall_status}"])
        if overall_status != "COMPLETE":
            output.extend(
                [
                    "",
                    f"**覆盖结论**：{overall_status}；当前结果不能用于证明未观察到的关系不存在。",
                ]
            )
        if diagnostics:
            output.extend(["", "## Graph 诊断与未覆盖范围", ""])
            for item in diagnostics[:20]:
                message = str(item.get("message") or item)
                output.append(
                    f"- `{item.get('code', item.get('status', 'diagnostic'))}` {message[:600]}"
                )
            if len(diagnostics) > 20:
                output.append(f"- 另有 {len(diagnostics) - 20} 条诊断未展开。")
        output.extend(
            [
                "",
                "结论边界：静态调用事实不等于运行时执行；未知不得判定 CODE_BUG 或 RULE_BUG。",
            ]
        )
    return "\n".join(output).rstrip() + "\n", 0


def execute_query(parsed: argparse.Namespace) -> int:
    """Execute an evidence query using the official workflow parser.

    Args:
        parsed: Parsed, source-bound evidence query options.

    Returns:
        Process return code: zero on success, nonzero on query failure.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    _validate_arguments(parsed, parser)
    return _execute_query(parsed)


def _execute_query(parsed: argparse.Namespace) -> int:
    """Render rule, API, call graph and trace evidence for validated arguments.

    Args:
        parsed: Explicit, validated query parameters.

    Returns:
        Zero on rendered evidence; two for execution errors.
    """
    try:
        parts = []
        return_code = 0
        if parsed.json and (
            parsed.rule
            or sum(
                (
                    parsed.api is not None,
                    parsed.graph_stats,
                    parsed.symbol is not None or parsed.file is not None,
                )
            )
            != 1
        ):
            raise ValueError("--json 只接受一类查询，规则使用 rqg rule --json")
        if parsed.graph_action and (
            parsed.api
            or parsed.rule
            or (parsed.graph_stats and parsed.graph_action != "stats")
        ):
            raise ValueError("请勿混合不同查询")
        if parsed.rule:
            _ensure_source_imports()
            from runtime.src.rule_lookup import (
                RULES_PATH,
                render_rule_cards,
                requested_codes,
            )

            requested = requested_codes(parsed.rule)
            parts.append(
                render_rule_cards(requested, RULES_PATH.read_text(encoding="utf-8"))
            )
        repo = (parsed.repo or Path.cwd()).resolve()
        if parsed.api is not None:
            parts.append(_render_api(repo, parsed.api, 5, parsed.output, parsed.json))
        if parsed.graph_stats:
            _ensure_source_imports()
            from runtime.src.evidence_graph import (
                load_graph,
            )

            snapshot = _source_snapshot(repo)
            from runtime.src.evidence_statistics import graph_statistics

            graph, _, _ = load_graph(snapshot, ROOT, None, statistics_only=True)
            parts.append(graph_statistics(graph, machine=parsed.json))
        if parsed.symbol is not None or parsed.file is not None:
            evidence, return_code = _render_native_evidence(parsed, repo)
            parts.append(evidence)
    except (OSError, ValueError, RuntimeError) as error:
        sys.stderr.write(f"[QG evidence] {error}\n")
        return 2
    sys.stdout.write("\n".join(parts))
    return return_code
