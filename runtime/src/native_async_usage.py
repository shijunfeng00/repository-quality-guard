"""消费 Bifrost 的协程结果交付事实，保持构造、await 与独立调度的边界。"""

from __future__ import annotations

import ast
import hashlib
import os
import queue
import shutil
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .analysis_snapshot import RepositoryAnalysisSnapshot
from .config import get_graph_cli_executable
from .evidence_lookup import GraphQueryResult, graph_session, query_graph
from .native_audit import (
    CURRENT_IMAGE,
    AnalysisIncomplete,
    auxiliary_image,
    native_query_root,
)
from .topology_facts import (
    AsyncResultUseFact,
    AsyncUsageOpenBoundary,
    AsyncUsageQueryFact,
    DeferredAsyncCallFact,
    DeferredTaskSchedulingFact,
    RepositoryTopology,
    SymbolFact,
)


def _source_symbol(
    identity: dict,
    digests: dict[str, str],
    declarations: dict[tuple[str, int, str], list[SymbolFact]],
) -> SymbolFact | None:
    """以原生声明坐标和源码摘要关联既有符号，重复声明保持未知。"""
    source = identity.get("source")
    if not isinstance(source, dict) or identity.get("snapshot_match") is not True:
        return None
    path = source.get("source_path")
    if (
        not isinstance(path, str)
        or path not in digests
        or identity.get("source_sha256") != digests[path]
    ):
        return None
    location = source.get("source_range")
    segments = source.get("declaration_segments")
    if (
        not isinstance(location, dict)
        or type(location.get("start_line")) is not int
        or not isinstance(segments, list)
        or not segments
        or not isinstance(segments[-1], str)
    ):
        return None
    matches = declarations.get((path, location["start_line"], segments[-1]), ())
    return matches[0] if len(matches) == 1 else None


def _result_uses(raw: list) -> tuple[AsyncResultUseFact, ...] | None:
    """原样接收原生证明的使用点，不在 Python 中重算别名或参数绑定。"""
    uses = []
    for use in raw:
        if not isinstance(use, dict) or use.get("kind") not in (
            "await_operand",
            "call_argument",
            "procedure_return",
        ):
            return None
        names = ["point_id", "source_mapping_id", "evidence_id"]
        if use["kind"] == "call_argument":
            names += ["call_site_id", "argument_position"]
        if any(type(use.get(name)) is not int or use[name] < 0 for name in names):
            return None
        uses.append(
            AsyncResultUseFact(
                kind=use["kind"],
                point_id=use["point_id"],
                source_mapping_id=use["source_mapping_id"],
                evidence_id=use["evidence_id"],
                consumer_call_site_id=use.get("call_site_id", -1),
                argument_position=use.get("argument_position", -1),
            )
        )
    return tuple(uses)


def _procedure_deliveries(
    procedure: dict,
    path: str,
    snapshot: RepositoryAnalysisSnapshot,
    digests: dict[str, str],
    declarations: dict[tuple[str, int, str], list[SymbolFact]],
    provider_model_sha256: object,
) -> list[DeferredAsyncCallFact]:
    """把同一原生 procedure 的构造记录关联到唯一调用和已证明目标。"""
    identity = procedure.get("identity", {})
    if not isinstance(identity, dict):
        return []
    caller = _source_symbol(identity, digests, declarations)
    calls = procedure.get("calls")
    results = procedure.get("deferred_async_result_uses")
    if (
        caller is None
        or caller.path.as_posix() != path
        or not isinstance(calls, list)
        or not isinstance(results, list)
    ):
        return []
    wire_id = identity.get("procedure_wire_id")
    if not isinstance(wire_id, str) or not wire_id:
        return []
    indexed = {
        call["call_site_id"]: call
        for call in calls
        if isinstance(call, dict) and type(call.get("call_site_id")) is int
    }
    if len(indexed) != len(calls):
        return []
    facts = []
    seen = set()
    data = snapshot.units[path].source.encode()
    for result in results:
        if (
            not isinstance(result, dict)
            or result.get("scope") != "exact_local_value_id"
        ):
            continue
        site, value = result.get("origin_call_site_id"), result.get("value_id")
        if type(site) is not int or type(value) is not int or min(site, value) < 0:
            continue
        if site in seen:
            return []
        seen.add(site)
        call = indexed.get(site)
        if (
            call is None
            or not isinstance(result.get("uses"), list)
            or not isinstance(call.get("normal_results"), list)
            or value not in call["normal_results"]
        ):
            continue
        uses = _result_uses(result["uses"])
        dispatch, source = call.get("dispatch"), call.get("source")
        if (
            uses is None
            or not isinstance(dispatch, dict)
            or not isinstance(source, dict)
        ):
            continue
        candidates = dispatch.get("candidates")
        if (
            dispatch.get("outcome") != "complete"
            or dispatch.get("coverage") != "exhaustive"
            or dispatch.get("boundaries") != []
            or not isinstance(candidates, list)
            or len(candidates) != 1
        ):
            continue
        candidate = candidates[0]
        if not isinstance(candidate, dict) or not isinstance(
            candidate.get("target"), dict
        ):
            continue
        if (
            candidate.get("proof") != "proven"
            or candidate.get("completeness") != "complete"
        ):
            continue
        target = _source_symbol(candidate["target"], digests, declarations)
        location = source.get("source_range")
        if (
            target is None
            or source.get("source_path") != path
            or not isinstance(location, dict)
        ):
            continue
        start, end, line = (
            location.get(key) for key in ("start_byte", "end_byte", "start_line")
        )
        if (
            any(type(item) is not int for item in (start, end, line))
            or not 0 <= start < end <= len(data)
            or line != data[:start].count(b"\n") + 1
        ):
            continue
        facts.append(
            DeferredAsyncCallFact(
                caller_symbol_id=caller.symbol_id,
                target_symbol_id=target.symbol_id,
                path=caller.path,
                line=line,
                column=start - data.rfind(b"\n", 0, start),
                caller_procedure_id=wire_id,
                call_site_id=site,
                value_id=value,
                source_sha256=digests[path],
                target_source_sha256=digests[target.path.as_posix()],
                uses=uses,
                task_scheduling=_task_scheduling(
                    procedure,
                    indexed,
                    caller,
                    target,
                    site,
                    value,
                    uses,
                    digests,
                    declarations,
                    provider_model_sha256,
                ),
            )
        )
    return facts


def _sha256(value: object) -> bool:
    """仅验证原生摘要的传输格式，摘要值仍由原生 owner 计算。"""
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(char in "0123456789abcdef" for char in value)
    )


def _task_scheduling(
    procedure: dict,
    indexed: dict[int, dict],
    caller: SymbolFact,
    target: SymbolFact,
    origin_site: int,
    origin_value: int,
    uses: tuple[AsyncResultUseFact, ...],
    digests: dict[str, str],
    declarations: dict[tuple[str, int, str], list[SymbolFact]],
    provider_model_sha256: object,
) -> tuple[DeferredTaskSchedulingFact, ...]:
    """只接已认证 Task receipt；源码坐标、实际端口和模型身份必须同请求。"""
    inventory = procedure.get("deferred_task_activations")
    if (
        not _sha256(provider_model_sha256)
        or not isinstance(inventory, dict)
        or inventory.get("scope") != "witnessed_instances_only"
        or not isinstance(inventory.get("receipts"), list)
    ):
        return ()
    facts = []
    for receipt in inventory["receipts"]:
        if (
            not isinstance(receipt, dict)
            or receipt.get("proof") != "PROVEN"
            or receipt.get("scope") != "IF_EXACT_SCHEDULER_CALL_RETURNS_NORMALLY"
            or receipt.get("model_preconditions")
            != ["ACTIVATED_REVIEWED_DEFAULT_EVENT_LOOP"]
            or type(receipt.get("origin_value_id")) is not int
            or receipt["origin_value_id"] != origin_value
        ):
            continue
        construction, scheduler, target_identity, model, authority = (
            receipt.get(key)
            for key in ("construction", "scheduler", "target", "model", "authority")
        )
        if not all(
            isinstance(value, dict)
            for value in (construction, scheduler, target_identity, model, authority)
        ):
            continue
        if (
            construction.get("call_site_id") != origin_site
            or construction.get("procedure") != procedure["identity"]
            or scheduler.get("procedure") != procedure["identity"]
            or _source_symbol(target_identity, digests, declarations) != target
            or authority.get("kind") != "checked_python_stdlib"
            or authority.get("source_path") != caller.path.as_posix()
        ):
            continue
        scheduler_site = scheduler.get("call_site_id")
        position = receipt.get("argument_position")
        payload = receipt.get("payload_value_id")
        formal = receipt.get("formal_ordinal")
        events = receipt.get("alias_event_ids")
        if (
            any(
                type(value) is not int or value < 0
                for value in (scheduler_site, position, payload, formal)
            )
            or not isinstance(events, list)
            or any(type(event) is not int or event < 0 for event in events)
            or (payload != origin_value and not events)
        ):
            continue
        call = indexed.get(scheduler_site)
        if call is None:
            continue
        # 调度声明和调用记录必须同时提供同一文件的来源，双缺失不构成匹配。
        match call:
            case {
                "source": {"source_path": path, "source_range": {"start_line": line}}
            }:
                if path != caller.path.as_posix() or type(line) is not int or line < 1:
                    continue
            case _:
                continue
        if (
            call["source"] != scheduler.get("source")
            or indexed[origin_site]["source"] != construction.get("source")
            or not isinstance(call.get("arguments"), list)
            or position >= len(call["arguments"])
            or not isinstance(call["arguments"][position], dict)
            or call["arguments"][position].get("value_id") != payload
            or not any(
                use.kind == "call_argument"
                and use.consumer_call_site_id == scheduler_site
                and use.argument_position == position
                for use in uses
            )
            or not isinstance(model.get("model_id"), str)
            or not model["model_id"]
            or any(
                not _sha256(model.get(key))
                for key in ("content_sha256", "manifest_sha256", "configuration_sha256")
            )
            or type(model.get("contract_version")) is not int
            or model["contract_version"] <= 0
        ):
            continue
        toolchain = authority.get("toolchain")
        if (
            not isinstance(toolchain, dict)
            or toolchain.get("name") != "cpython"
            or not isinstance(toolchain.get("version"), str)
            or not toolchain["version"]
            or not isinstance(authority.get("module_path"), str)
            or not isinstance(authority.get("source_scope"), str)
        ):
            continue
        facts.append(
            DeferredTaskSchedulingFact(
                scheduler_call_site_id=scheduler_site,
                payload_value_id=payload,
                argument_position=position,
                formal_ordinal=formal,
                alias_event_ids=tuple(events),
                model_id=model["model_id"],
                model_contract_version=model["contract_version"],
                model_content_sha256=model["content_sha256"],
                model_manifest_sha256=model["manifest_sha256"],
                model_configuration_sha256=model["configuration_sha256"],
                provider_model_sha256=provider_model_sha256,
                toolchain_name=toolchain["name"],
                toolchain_version=toolchain["version"],
                stdlib_module_path=authority["module_path"],
                source_scope=authority["source_scope"],
                model_preconditions=tuple(receipt["model_preconditions"]),
            )
        )
    return tuple(dict.fromkeys(facts))


def _checked_async_projection(result: GraphQueryResult, path: str, digest: str) -> dict:
    """保留原生未证明域，拒绝中断、协议缺失或不是本次源码的投影。"""
    termination = result.provider_run.get("termination")
    termination_status = (
        termination.get("status") if isinstance(termination, dict) else None
    )
    provider_failed = (
        bool(result.coverage.get("provider_panics"))
        or result.status in {"ERROR", "FAILED"}
        or termination_status == "failed"
    )
    provider_stopped = termination_status in {"budget_exhausted", "cancelled"}
    native = result.coverage.get("native_semantics")
    if not isinstance(native, dict):
        if provider_stopped and not provider_failed:
            raise AnalysisIncomplete(f"原生异步交付查询未完成：{path}: {termination}")
        raise RuntimeError(f"原生异步交付投影缺失：{path}")
    matched_provider = result.coverage.get("provider") == "bifrost-native-async-usage"
    if (
        native.get("projection") != "async_usage"
        or native.get("coverage_scope") != "selected_file_async_usage"
        or not isinstance(native.get("procedures"), list)
    ):
        raise RuntimeError("Graph CLI 缺少完整的原生异步交付投影；需要当前同源 CLI")
    open_calls = native.get("open_calls", None if matched_provider else [])
    if not isinstance(open_calls, list) or any(
        not isinstance(row, dict) for row in open_calls
    ):
        raise RuntimeError(f"原生异步覆盖缺少结构化边界：{path}")
    if matched_provider and (
        not isinstance(native.get("outcome"), str)
        or type(native.get("query_stopped")) is not bool
    ):
        raise RuntimeError(f"原生异步覆盖缺少查询状态：{path}")
    # 每个子查询都有独立 outcome；文件物化成功不覆盖后续子查询的错误。
    queries = [native, *open_calls]
    task_stopped = False
    for procedure in native["procedures"]:
        if not isinstance(procedure, dict):
            raise RuntimeError(f"原生异步覆盖缺少 procedure：{path}")
        inventory = procedure.get("deferred_task_activations")
        calls = procedure.get("calls", None if matched_provider else [])
        if matched_provider and (
            not isinstance(inventory, dict)
            or not isinstance(inventory.get("outcome"), str)
            or type(inventory.get("query_stopped")) is not bool
            or not isinstance(calls, list)
        ):
            raise RuntimeError(f"原生异步覆盖缺少调用或 Task 状态：{path}")
        if isinstance(inventory, dict):
            task_stopped |= "QueryStopped" in (inventory.get("open_reasons") or ())
            queries.append(inventory)
        for call in calls:
            dispatch = call.get("dispatch") if isinstance(call, dict) else None
            if matched_provider and (
                not isinstance(dispatch, dict)
                or not isinstance(dispatch.get("outcome"), str)
                or not isinstance(dispatch.get("candidates"), list)
            ):
                raise RuntimeError(f"原生异步覆盖缺少调用分派状态：{path}")
            if not isinstance(dispatch, dict):
                continue
            queries.append(dispatch)
            queries.extend(
                candidate["call_bindings"]
                for candidate in dispatch.get("candidates", [])
                if isinstance(candidate, dict)
                and isinstance(candidate.get("call_bindings"), dict)
            )
    failed = next(
        (
            query
            for query in queries
            if query.get("outcome") in {"error", "failed", "source_snapshot_mismatch"}
        ),
        None,
    )
    stopped = next(
        (
            query
            for query in queries
            if query.get("outcome")
            in {
                "site_budget_exceeded",
                "cancelled",
                "query_stopped",
                "exceeded_budget",
                "budget_exhausted",
            }
            or query.get("query_stopped") is True
        ),
        None,
    )
    if provider_failed or failed is not None:
        problem = failed or native
        detail = problem.get("diagnostic") or problem.get("outcome")
        raise RuntimeError(f"原生异步交付查询未完成：{path}: {detail}")
    if provider_stopped or task_stopped or stopped is not None:
        problem = stopped or native
        detail = problem.get("diagnostic") or problem.get("outcome")
        raise AnalysisIncomplete(f"原生异步交付查询未完成：{path}: {detail}")
    if result.query_failed:
        raise RuntimeError(f"原生异步交付查询未完成：{path}: provider failed")
    if native.get("source_sha256") != digest:
        raise RuntimeError(f"原生异步交付源码身份不一致：{path}")
    return native


def _query_coverage(
    result: GraphQueryResult,
    native: dict,
    path: str,
    digests: dict[str, str],
    declarations: dict[tuple[str, int, str], list[SymbolFact]],
) -> AsyncUsageQueryFact:
    """将已有查询覆盖投影为不可变账本；目标关联只接受原生正证身份。"""
    boundaries = []
    targets = set()

    def boundary(row: dict, procedure_id: str = "") -> AsyncUsageOpenBoundary:
        """保留原生结构化调用范围，给共享规则呈现未闭合证据。

        Args:
            row: 原生开放调用或 Task 边界记录；其原因字段保留原始含义。
            procedure_id: 外层 procedure 的已认证身份，供未重复该字段的记录使用。

        Returns:
            原生范围和原因组成的不可变记录，不从诊断文本推断目标或调用编号。
        """
        site = row.get("call_site_id")
        if site is not None and (type(site) is not int or site < 0):
            raise RuntimeError(f"原生异步覆盖的调用身份无效：{path}")
        return AsyncUsageOpenBoundary(
            scope=str(row.get("scope") or "async_usage"),
            outcome=str(row.get("outcome") or "unknown"),
            reason=str(
                row.get("reason")
                or row.get("diagnostic")
                or row.get("outcome")
                or "UNKNOWN"
            ),
            caller_procedure_id=str(row.get("procedure_wire_id") or procedure_id),
            call_site_id=site,
        )

    for row in native.get("open_calls", []):
        if not isinstance(row, dict):
            raise RuntimeError(f"原生异步覆盖缺少结构化边界：{path}")
        boundaries.append(boundary(row))
    for reason in native.get("flow_open_reasons", []):
        boundaries.append(AsyncUsageOpenBoundary("flow_state", "unknown", str(reason)))
    for procedure in native["procedures"]:
        if not isinstance(procedure, dict):
            raise RuntimeError(f"原生异步覆盖缺少 procedure：{path}")
        identity = procedure.get("identity")
        procedure_id = (
            identity.get("procedure_wire_id") if isinstance(identity, dict) else None
        )
        if not isinstance(procedure_id, str):
            continue
        caller = _source_symbol(identity, digests, declarations)
        for call in procedure.get("calls", []):
            if not isinstance(call, dict):
                continue
            site, dispatch = call.get("call_site_id"), call.get("dispatch")
            if type(site) is not int or site < 0 or not isinstance(dispatch, dict):
                continue
            for candidate in dispatch.get("candidates", []):
                if (
                    not isinstance(candidate, dict)
                    or candidate.get("proof") != "proven"
                    or candidate.get("completeness") != "complete"
                    or not isinstance(candidate.get("target"), dict)
                ):
                    continue
                target = _source_symbol(candidate["target"], digests, declarations)
                if (
                    target is not None
                    and caller is not None
                    and caller.path.as_posix() == path
                ):
                    targets.add((procedure_id, site, target.symbol_id))
        inventory = procedure.get("deferred_task_activations")
        if not isinstance(inventory, dict):
            continue
        if "open_boundaries" in inventory:
            rows = inventory["open_boundaries"]
            if not isinstance(rows, list) or any(
                not isinstance(row, dict) for row in rows
            ):
                raise RuntimeError(f"原生 Task 覆盖结构无效：{path}")
            boundaries.extend(boundary(row, procedure_id) for row in rows)
        else:
            # 旧传输协议只有 Debug 原因。保留原文，不解析其中的 call 编号。
            boundaries.extend(
                AsyncUsageOpenBoundary(
                    "task_activation", "unknown", str(reason), procedure_id
                )
                for reason in inventory.get("open_reasons", [])
            )
    return AsyncUsageQueryFact(
        path=Path(path),
        source_sha256=digests[path],
        source_snapshot_sha256=str(result.snapshot["sha256"]),
        provider_run_sha256=result.provider_run.get("sha256"),
        semantic_model_sha256=result.provider_run.get("semantic_model_sha256"),
        status=result.status,
        outcome=str(native.get("outcome") or "unknown"),
        flow_analysis=str(native.get("flow_analysis") or "not_exposed"),
        call_targets=tuple(sorted(targets)),
        open_boundaries=tuple(dict.fromkeys(boundaries)),
    )


def _async_worker_count(tasks: int) -> int:
    try:
        affinity = os.sched_getaffinity(0)
    except (AttributeError, OSError):
        cpus = os.cpu_count() or 1
    else:
        try:
            cpu_root = Path("/sys/devices/system/cpu")
            siblings = {
                (cpu_root / f"cpu{cpu}" / "topology/thread_siblings_list")
                .read_text()
                .strip()
                for cpu in affinity
            }
            cpus = len(siblings) or len(affinity)
        except OSError:
            cpus = len(affinity)

    available = None
    try:
        meminfo = Path("/proc/meminfo").read_text().splitlines()
        available = next(
            int(line.split()[1]) * 1024
            for line in meminfo
            if line.startswith("MemAvailable:")
        )
    except (OSError, StopIteration, ValueError, IndexError):
        # An unmeasured host budget can still be bounded by the cgroup below.
        available = None

    try:
        relative = next(
            line.removeprefix("0::")
            for line in Path("/proc/self/cgroup").read_text().splitlines()
            if line.startswith("0::")
        )
    except FileNotFoundError:
        relative = None
    except OSError:
        return 1
    except StopIteration:
        relative = None
    if relative is not None:
        base = Path("/sys/fs/cgroup")
        group = base / relative.lstrip("/")
        for directory in (group, *group.parents):
            if directory != base and base not in directory.parents:
                break
            try:
                quota_text = (directory / "cpu.max").read_text()
            except FileNotFoundError:
                # A controller may be absent here and present in an ancestor.
                quota_text = None
            except OSError:
                return 1
            if quota_text is not None:
                try:
                    quota, period = quota_text.split()
                    interval = int(period)
                    capacity = None if quota == "max" else int(quota)
                except ValueError:
                    return 1
                if interval <= 0 or capacity is not None and capacity <= 0:
                    return 1
                if capacity is not None:
                    cpus = min(cpus, capacity // interval)
            try:
                limit = (directory / "memory.max").read_text().strip()
            except FileNotFoundError:
                continue
            except OSError:
                return 1
            if limit != "max":
                try:
                    capacity = int(limit)
                    used = int((directory / "memory.current").read_text())
                except (OSError, ValueError):
                    return 1
                if capacity < 0 or used < 0:
                    return 1
                remaining = max(0, capacity - used)
                available = (
                    remaining if available is None else min(available, remaining)
                )

    # The full diagnostic run used about 1.4 GiB at peak. Allow 2 GiB per
    # Graph Session for native work and the session's retained caches.
    memory_workers = 1 if available is None else available // (2 * 1024**3)
    return max(1, min(tasks, cpus, memory_workers))


def deferred_async_usage_facts(
    snapshot: RepositoryAnalysisSnapshot,
    topology: RepositoryTopology,
    selected_paths: set[str] | frozenset[str] | None = None,
) -> tuple[tuple[DeferredAsyncCallFact, ...], tuple[AsyncUsageQueryFact, ...]]:
    """为显式图查询读取完整原生异步交付与覆盖证据。

    Args:
        snapshot: 审计拥有的源码与 AST；AST 只用于缩小查询范围。
        topology: 已有符号及调用关系；不在这里另建解析器或调用图。
        selected_paths: 可选的已授权 caller 文件集合。

    Returns:
        原生精确目标、局部值身份及使用点，以及独立的查询覆盖账本。
        无记录不证明没有交付；
        await、参数交付和返回都不自动证明 Task 调度、完成或取消。
    """
    if shutil.which(get_graph_cli_executable()) is None:
        return (), ()
    declarations = defaultdict(list)
    for symbol in topology.symbols:
        if (
            symbol.language == "python"
            and not symbol.foreign
            and symbol.kind in {"function", "method"}
        ):
            declarations[(symbol.path.as_posix(), symbol.line, symbol.name)].append(
                symbol
            )
    # AST 只筛选可能拥有调用的合法输入文件。同步 factory 可以在另一文件
    # 构造/交付 coroutine；不能先要求旧 topology 已解析该边，才允许原生
    # owner 查询它。目标、参数及 alias 身份仍完全由下方 native 回执决定。
    has_async = False
    paths = set()
    for path, unit in snapshot.units.items():
        if unit.tree is None:
            continue
        for node in ast.walk(unit.tree):
            if isinstance(node, ast.AsyncFunctionDef):
                has_async = True
            if isinstance(node, ast.Call) and (
                selected_paths is None or path in selected_paths
            ):
                paths.add(path)
    if not has_async or not paths:
        return (), ()
    digests = {
        path: hashlib.sha256(unit.source.encode()).hexdigest()
        for path, unit in snapshot.units.items()
    }
    ordered_paths = sorted(paths & snapshot.units.keys())
    pending = queue.SimpleQueue()
    results = {}
    stopped = threading.Event()
    context_lock = threading.Lock()
    context = None

    def consume(path: str, result: GraphQueryResult, native: dict) -> None:
        """复用同一完整回应并绑定跨文件源码、模型上下文。"""
        nonlocal context
        current = (
            result.snapshot.get("sha256"),
            result.provider_run.get("semantic_model_sha256"),
        )
        with context_lock:
            if context is not None and current != context:
                raise RuntimeError(
                    f"原生异步交付 Session 的源码或模型上下文改变：{path}"
                )
            context = current
        coverage = _query_coverage(result, native, path, digests, declarations)
        facts = []
        for procedure in native["procedures"]:
            if isinstance(procedure, dict):
                facts.extend(
                    _procedure_deliveries(
                        procedure,
                        path,
                        snapshot,
                        digests,
                        declarations,
                        result.provider_run.get("semantic_model_sha256"),
                    )
                )
        results[path] = (facts, coverage)

    def worker(root: Path) -> None:
        try:
            with graph_session(root):
                while not stopped.is_set():
                    try:
                        path = pending.get_nowait()
                    except queue.Empty:
                        break
                    if stopped.is_set():
                        break
                    result = query_graph(
                        root,
                        "async-usage",
                        file=path,
                        language="python",
                    )
                    native = _checked_async_projection(result, path, digests[path])
                    # native 在同一请求中处理完整查询；OPEN 账本不抹除其已证明
                    # 的其他构造与交付，Python 不再以空候选决定是否补发 FlowState。
                    consume(path, result, native)
        except BaseException:
            stopped.set()
            raise

    def auxiliary(parent):
        """Run one queue consumer with a separate process bound to the same immutable image."""
        with auxiliary_image(parent):
            worker(parent.root)

    try:
        with native_query_root(snapshot) as root:
            remaining = [path for path in ordered_paths if path not in results]
            for path in remaining:
                pending.put(path)
            count = _async_worker_count(len(remaining)) if remaining else 0
            if count == 1:
                worker(root)
            elif count > 1:
                with ThreadPoolExecutor(max_workers=count) as executor:
                    parent = CURRENT_IMAGE.get()
                    futures = [
                        executor.submit(auxiliary, parent) for _ in range(count - 1)
                    ]
                    try:
                        worker(root)
                        for future in futures:
                            future.result()
                    except BaseException:
                        stopped.set()
                        raise
        facts = []
        queries = []
        for path in ordered_paths:
            file_facts, coverage = results[path]
            facts.extend(file_facts)
            queries.append(coverage)
    except AnalysisIncomplete as error:
        raise AnalysisIncomplete(f"无法取得原生异步交付证据：{error}") from error
    except (OSError, RuntimeError) as error:
        # Session/预算失败既不能制造豁免，也不能静默变成“没有独立调度”。
        raise RuntimeError(f"无法取得原生异步交付证据：{error}") from error
    return tuple(facts), tuple(queries)


def deferred_async_call_facts(
    snapshot: RepositoryAnalysisSnapshot,
    topology: RepositoryTopology,
    selected_paths: set[str] | frozenset[str] | None = None,
) -> tuple[DeferredAsyncCallFact, ...]:
    """返回共享原生查询的正证视图；完整 Topology 同时保存其覆盖账本。

    Args:
        snapshot: 同一次审计拥有的不可变源码。
        topology: 供原生精确声明关联的既有符号。
        selected_paths: 已授权的 caller 文件范围，省略时使用全部输入文件。

    Returns:
        已证明构造与交付，不把空数组解释为不存在调度或使用。
    """
    facts, _coverage = deferred_async_usage_facts(snapshot, topology, selected_paths)
    return facts
