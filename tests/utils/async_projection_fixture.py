"""原生协议投影的固定输入；不代替真实 Task 模型或 native dispatch 验收。"""

from __future__ import annotations

import ast
from contextlib import contextmanager, nullcontext
from dataclasses import replace
import hashlib
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

from runtime.src.analysis_snapshot import PythonUnit, RepositoryAnalysisSnapshot
from runtime.src.evidence_lookup import GraphQueryResult
from runtime.src.topology_facts import (
    DeferredAsyncCallFact,
    DeferredTaskSchedulingFact,
    OwnerKind,
    RepositoryTopology,
    SymbolFact,
    Visibility,
)


def projection_symbol(path: str, name: str, line: int) -> SymbolFact:
    """构造已存在的公共符号 DTO，不提供任何 Python 调用图边。"""
    return SymbolFact(
        symbol_id=f"{Path(path).stem}.{name}",
        language="python",
        kind="function",
        owner_id=f"module:{path}",
        owner_kind=OwnerKind.MODULE,
        visibility=Visibility.INTERNAL,
        path=Path(path),
        line=line,
        end_line=line + 5,
        lines=6,
        name=name,
    )


def task_projection_fact(site: int) -> DeferredTaskSchedulingFact:
    """两个 site 代表两个正常返回的 scheduler 调用；不声称 body 会执行。"""
    return DeferredTaskSchedulingFact(
        scheduler_call_site_id=site,
        payload_value_id=20,
        argument_position=0,
        formal_ordinal=0,
        alias_event_ids=(0, 1),
        model_id="reviewed.fixture#spawn",
        model_contract_version=1,
        model_content_sha256="a" * 64,
        model_manifest_sha256="b" * 64,
        model_configuration_sha256="c" * 64,
        provider_model_sha256="d" * 64,
        toolchain_name="cpython",
        toolchain_version="3.12.16",
        stdlib_module_path=".runtime/asyncio/tasks.py",
        source_scope=".",
        model_preconditions=("ACTIVATED_REVIEWED_DEFAULT_EVENT_LOOP",),
    )


def task_site_topology(sites: tuple[int, ...]) -> tuple[SymbolFact, RepositoryTopology]:
    """同一协程构造可有多个 scheduler；重复 witness 不增加调用位置数。"""
    leaf = projection_symbol("producer.py", "_leaf", 1)
    call = DeferredAsyncCallFact(
        caller_symbol_id="scheduler.factory",
        target_symbol_id=leaf.symbol_id,
        path=Path("scheduler.py"),
        line=4,
        column=15,
        caller_procedure_id="scheduler:factory",
        call_site_id=0,
        value_id=10,
        source_sha256="e" * 64,
        target_source_sha256="f" * 64,
        task_scheduling=tuple(task_projection_fact(site) for site in sites),
    )
    return leaf, RepositoryTopology(
        symbols=(leaf,),
        owners=(),
        edges=(),
        deferred_async_calls=(call,),
    )


def _native_projection(mode: str, sources: dict[str, str]) -> GraphQueryResult:
    """固定 native wire 对象只测试消费者；原生目标和 alias 的真实性另验。"""
    digests = {
        path: hashlib.sha256(source.encode()).hexdigest()
        for path, source in sources.items()
    }
    identities = {}
    for path, name, line in (
        ("producer.py", "_leaf", 1),
        ("scheduler.py", "factory", 3),
    ):
        identities[path] = {
            "procedure_wire_id": f"{path}:{name}",
            "snapshot_match": True,
            "source_sha256": digests[path],
            "source": {
                "source_path": path,
                "source_range": {"start_line": line},
                "declaration_segments": [path, name],
            },
        }
    source = sources["scheduler.py"]
    start = source.index("_leaf(value)")
    call_source = {
        "source_path": "scheduler.py",
        "source_range": {
            "start_byte": start,
            "end_byte": start + len("_leaf(value)"),
            "start_line": 4,
        },
    }
    construction = {
        "procedure": identities["scheduler.py"],
        "call_site_id": 0,
        "source": call_source,
    }
    calls = [
        {
            "call_site_id": 0,
            "source": call_source,
            "normal_results": [10],
            "dispatch": {
                "outcome": "complete",
                "coverage": "exhaustive",
                "boundaries": [],
                "candidates": [
                    {
                        "proof": "proven",
                        "completeness": "complete",
                        "target": identities["producer.py"],
                    }
                ],
            },
        }
    ]
    uses, receipts = [], []
    for site in (1, 2) if mode == "two_schedulers" else (1,):
        scheduler_source = {
            "source_path": "scheduler.py",
            "source_range": {"start_line": 6 + site},
        }
        calls.append(
            {
                "call_site_id": site,
                "source": scheduler_source,
                "arguments": [{"value_id": 20}],
            }
        )
        uses.append(
            {
                "kind": "call_argument",
                "point_id": site,
                "source_mapping_id": site,
                "evidence_id": site,
                "call_site_id": site,
                "argument_position": 0,
            }
        )
        receipts.append(
            {
                "proof": "PROVEN",
                "scope": "IF_EXACT_SCHEDULER_CALL_RETURNS_NORMALLY",
                "model_preconditions": ["ACTIVATED_REVIEWED_DEFAULT_EVENT_LOOP"],
                "origin_value_id": 10,
                "payload_value_id": 20,
                "construction": construction,
                "scheduler": {
                    "procedure": identities["scheduler.py"],
                    "call_site_id": site,
                    "source": scheduler_source,
                },
                "target": identities["producer.py"],
                "argument_position": 0,
                "formal_ordinal": 0,
                "alias_event_ids": [0, 1, 2, 3] if mode == "alias" else [0, 1],
                "model": {
                    "model_id": "reviewed.fixture#spawn",
                    "content_sha256": "a" * 64,
                    "manifest_sha256": "b" * 64,
                    "configuration_sha256": "c" * 64,
                    "contract_version": 1,
                },
                "authority": {
                    "kind": "checked_python_stdlib",
                    "source_path": "scheduler.py",
                    "source_scope": ".",
                    "module_path": ".runtime/asyncio/tasks.py",
                    "toolchain": {"name": "cpython", "version": "3.12.16"},
                },
                "body_entry": "UNKNOWN",
                "body_completion": "UNKNOWN",
                "cancellation": "UNKNOWN",
            }
        )
    if mode == "duplicate_receipt":
        receipts.append(receipts[0].copy())
    procedure = {
        "identity": identities["scheduler.py"],
        "calls": calls,
        "deferred_async_result_uses": [
            {
                "scope": "exact_local_value_id",
                "origin_call_site_id": 0,
                "value_id": 10,
                "uses": uses,
            }
        ],
        "deferred_task_activations": {
            "scope": "witnessed_instances_only",
            "receipts": receipts,
            "open_reasons": ["QueryStopped"] if mode == "budget" else [],
        },
    }
    return GraphQueryResult(
        operation="async-usage",
        native_schema="rqg.graph.async-usage.v1",
        snapshot={"sha256": "e" * 64},
        provider_run={
            "semantic_model_sha256": "d" * 64,
            "termination": {
                "status": "cancelled" if mode == "cancelled" else "complete"
            },
        },
        records=(procedure,),
        coverage={
            "native_semantics": {
                "projection": "async_usage",
                "coverage_scope": "selected_file_async_usage",
                "source_sha256": digests["scheduler.py"],
                "outcome": "complete",
                "query_stopped": False,
                "flow_analysis": "whole_file",
                "open_calls": [],
                "procedures": [procedure],
            }
        },
        diagnostics=(),
        status="PARTIAL" if mode == "cancelled" else "COMPLETE",
    )


@contextmanager
def async_projection_input(mode: str):
    """隔离两个源码文件与 Graph 传输；Session 失败也必须成为可观察错误。"""
    sources = {
        "producer.py": "async def _leaf(value):\n    return value + 1\n",
        "scheduler.py": (
            "from producer import _leaf\n\n"
            "def factory(value):\n    pending = _leaf(value)\n"
            "    alias = pending\n    first = spawn(alias)\n    return spawn(pending)\n"
        ),
        "no_calls.py": "label = 'not executable'\n",
    }
    with TemporaryDirectory(prefix="rqg-async-projection-") as directory:
        root = Path(directory)
        for path, source in sources.items():
            (root / path).write_text(source, encoding="utf-8")
        snapshot = RepositoryAnalysisSnapshot(
            root=root,
            label="WORKTREE",
            units={
                path: PythonUnit(path, source, ast.parse(source))
                for path, source in sources.items()
            },
        )
        topology = RepositoryTopology(
            symbols=(
                projection_symbol("producer.py", "_leaf", 1),
                projection_symbol("scheduler.py", "factory", 3),
            ),
            owners=(),
            edges=(),
        )
        result = _native_projection(mode, sources)
        native = result.coverage["native_semantics"]
        native["query_stopped"] = mode == "candidate_budget"
        if mode == "unknown_candidates":
            # 一个子查询保持开放，不能抹掉同一次完整响应已有的独立正证。
            native["open_calls"] = [{"scope": "candidate_scan", "outcome": "unknown"}]
        if mode == "candidate_sha":
            native["source_sha256"] = "0" * 64
        if mode in {"unknown", "unsupported", "cancelled_empty", "exceeded_budget"}:
            native["outcome"] = "cancelled" if mode == "cancelled_empty" else mode
            native["procedures"] = []
            native["open_calls"] = [
                {"scope": "file_materialization", "outcome": native["outcome"]}
            ]
        result = replace(result, records=tuple(native["procedures"]))
        requests = []

        def transport(_root, operation, **options):
            """每文件只接一个完整请求；来源变更由原生 Session 明确拒绝。"""
            if operation != "async-usage" or requests:
                raise AssertionError(
                    "one async-usage request must provide every required fact"
                )
            requests.append(operation)
            if options.get("file") != "scheduler.py":
                raise AssertionError(
                    "only the authorized caller with a Call may be queried"
                )
            if mode in {"session_changed", "snapshot_changed"}:
                raise RuntimeError("source snapshot changed: restart the Graph session")
            if mode == "model_changed":
                raise RuntimeError(
                    "semantic model context changed: restart the Graph session"
                )
            return result

        with (
            patch(
                "runtime.src.native_async_usage.get_graph_cli_executable",
                return_value=sys.executable,
            ),
            patch(
                "runtime.src.native_async_usage.graph_session",
                return_value=nullcontext(),
            ),
            patch(
                "runtime.src.native_async_usage.query_graph",
                side_effect=transport,
            ),
        ):
            selected = frozenset({"producer.py"}) if mode == "scope_excluded" else None
            yield snapshot, topology, selected
        if len(requests) != (0 if mode == "scope_excluded" else 1):
            raise AssertionError("each selected caller must be queried exactly once")
