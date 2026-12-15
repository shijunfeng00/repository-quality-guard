"""异步覆盖的固定传输输入；实际扫描规则保持运行，不代替 native 验收。"""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory

from runtime.src.analysis_snapshot import directory_analysis_snapshot
from runtime.src.audit_target import build_parser
from runtime.src.config import GuardConfig
from runtime.src.relation_graph import RepositoryRelationGraph
from test_support.async_helper_fixture import async_helper_source
from test_support.async_usage_demand_fixture import graph_peer_input


@contextmanager
def async_helper_coverage_input(mode: str, *, explicit_graph: bool = False):
    """准备原 helper 源码；Audit 拒绝 Task 请求，显式 Graph 读取固定回执。

    Args:
        mode: OPEN、已认证回执伴随无关 OPEN、或候选开放而无构造正证。
        explicit_graph: 为显式图查询保留原回执，否则不允许任何 Task 查询。

    Yields:
        扫描参数或真实关系图；传输使用 JSONL 对端，不替换生产函数。
    """
    with TemporaryDirectory(prefix="rqg-async-helper-coverage-") as directory:
        temporary = Path(directory)
        root = temporary / "project"
        root.mkdir()
        source = async_helper_source("unactivated_task")
        (root / "sample.py").write_text(source, encoding="utf-8")
        digest = hashlib.sha256(source.encode()).hexdigest()

        def identity(name: str) -> dict:
            """给固定声明提供真实源码坐标；不解析或证明运行行为。"""
            start = source.index(f"async def {name}")
            return {
                "procedure_wire_id": f"sample.py:{name}",
                "snapshot_match": True,
                "source_sha256": digest,
                "source": {
                    "source_path": "sample.py",
                    "source_range": {"start_line": source[:start].count("\n") + 1},
                    "declaration_segments": ["sample", name],
                },
            }

        def location(text: str) -> dict:
            """固定调用文本在已知函数体中的 UTF-8 字节位置。"""
            start = source.index(text, source.index("async def _middle"))
            return {
                "source_path": "sample.py",
                "source_range": {
                    "start_byte": start,
                    "end_byte": start + len(text),
                    "start_line": source[:start].count("\n") + 1,
                },
            }

        caller, target = identity("_middle"), identity("_leaf")
        origin_source = location("_leaf(value)")
        scheduler_source = location("asyncio.create_task(_leaf(value))")
        receipt = {
            "proof": "PROVEN",
            "scope": "IF_EXACT_SCHEDULER_CALL_RETURNS_NORMALLY",
            "model_preconditions": ["ACTIVATED_REVIEWED_DEFAULT_EVENT_LOOP"],
            "origin_value_id": 10,
            "payload_value_id": 10,
            "construction": {
                "procedure": caller,
                "call_site_id": 0,
                "source": origin_source,
            },
            "scheduler": {
                "procedure": caller,
                "call_site_id": 1,
                "source": scheduler_source,
            },
            "target": target,
            "argument_position": 0,
            "formal_ordinal": 0,
            "alias_event_ids": [],
            "model": {
                "model_id": "reviewed.transport#spawn",
                "contract_version": 1,
                "content_sha256": "a" * 64,
                "manifest_sha256": "b" * 64,
                "configuration_sha256": "c" * 64,
            },
            "authority": {
                "kind": "checked_python_stdlib",
                "source_path": "sample.py",
                "source_scope": ".",
                "module_path": ".runtime/asyncio/tasks.py",
                "toolchain": {"name": "cpython", "version": "3.12.16"},
            },
        }
        task_boundaries = [
            {
                "scope": "task_activation",
                "reason": "DispatchUnavailable",
                "call_site_id": 99,
            }
        ]
        if mode != "certified":
            task_boundaries.append(
                {
                    "scope": "task_activation",
                    "reason": "ConstructionBindingOpen",
                    "call_site_id": 1,
                }
            )
        procedure = {
            "identity": caller,
            "calls": [
                {
                    "call_site_id": 0,
                    "source": origin_source,
                    "normal_results": [10],
                    "dispatch": {
                        "outcome": "unknown" if mode == "dispatch_open" else "complete",
                        "coverage": "exhaustive",
                        "boundaries": [],
                        "candidates": [
                            {
                                "proof": "proven",
                                "completeness": "complete",
                                "target": target,
                            }
                        ],
                    },
                },
                {
                    "call_site_id": 1,
                    "source": scheduler_source,
                    "arguments": [{"value_id": 10}],
                },
            ],
            "deferred_async_result_uses": []
            if mode == "dispatch_open"
            else [
                {
                    "scope": "exact_local_value_id",
                    "origin_call_site_id": 0,
                    "value_id": 10,
                    "uses": [
                        {
                            "kind": "call_argument",
                            "point_id": 1,
                            "source_mapping_id": 1,
                            "evidence_id": 1,
                            "call_site_id": 1,
                            "argument_position": 0,
                        }
                    ],
                }
            ],
            "deferred_task_activations": {
                "outcome": "complete",
                "query_stopped": False,
                "scope": "witnessed_instances_only",
                "receipts": [receipt] if mode == "certified" else [],
                "open_reasons": [row["reason"] for row in task_boundaries],
                "open_boundaries": task_boundaries,
            },
        }
        open_calls = [
            {
                "scope": "call_dispatch",
                "outcome": "unknown",
                "reason": "dispatch_domain_open",
                "procedure_wire_id": caller["procedure_wire_id"],
                "call_site_id": 0 if mode == "dispatch_open" else 99,
            }
        ]
        result = {
            "schema": "rqg.graph.async-usage.v1",
            "query": {"language": "python"},
            "source_snapshot": {"sha256": "e" * 64},
            "provider_run": {
                "sha256": "f" * 64,
                "semantic_model_sha256": "d" * 64,
                "query_scope": "async-usage:file:sample.py:language:python",
                "termination": {"status": "partial"},
            },
            "native_semantics": {
                "projection": "async_usage",
                "coverage_scope": "selected_file_async_usage",
                "source_sha256": digest,
                "outcome": "complete",
                "query_stopped": False,
                "flow_analysis": "not_required_without_witnessed_origins"
                if mode == "dispatch_open"
                else "whole_file",
                "open_calls": open_calls,
                "procedures": [procedure],
            },
            "omissions": [],
            "diagnostics": [],
            "status": "partial",
        }
        key = "async-usage --language python --file sample.py"
        with graph_peer_input(
            temporary,
            {key: result} if explicit_graph else {},
            expected_requests=(key,) if explicit_graph else (),
        ):
            if explicit_graph:
                snapshot = directory_analysis_snapshot(root, GuardConfig.load(root))
                yield RepositoryRelationGraph(snapshot)
            else:
                yield build_parser().parse_args([str(root), "--mode", "ignore-diff"])
