"""固定 Graph 传输结果，验证公开 Evidence 退出状态；不认证原生证明算法。"""

from __future__ import annotations

import argparse
from contextlib import contextmanager, nullcontext, redirect_stderr, redirect_stdout
import hashlib
import io
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from runtime.src.evidence_lookup import add_arguments


@contextmanager
def evidence_termination_input(mode: str):
    """提供来源固定的查询响应，Case 由 TestUnit 独占调用生产入口。

    Args:
        mode: 独立声明的终止场景，正常 OPEN 与实际中断分别呈现。

    Yields:
        公开 evidence 命令的参数对象；标准输出保持可供比较器读取。
    """
    with TemporaryDirectory(prefix="rqg-evidence-termination-") as directory:
        root = Path(directory)
        source = "def consume(value):\n    return value\n"
        (root / "sample.py").write_text(source, encoding="utf-8")
        digest = hashlib.sha256(source.encode()).hexdigest()
        snapshot = {"sha256": "a" * 64, "files": 1}
        provider = {"sha256": "b" * 64, "termination": {"status": "complete"}}
        declaration = {
            "declaration_id": "sample:consume",
            "kind": "function",
            "language": "python",
            "name": "consume",
            "qualified_name": "sample.consume",
            "source_path": "sample.py",
            "source_range": {"start_line": 1, "end_line": 2},
        }
        status = (
            mode
            if mode in {"failed", "cancelled", "budget_exhausted", "unsupported"}
            else "partial"
        )
        termination = {"status": status if status != "unsupported" else "partial"}
        result = {
            "schema": "rqg.graph.contract_evidence.v1",
            "status": status,
            "source_snapshot": snapshot,
            "provider_run": {**provider, "termination": termination},
            "query_termination": termination,
            "query_stopped": mode in {"cancelled", "budget_exhausted", "query_stopped"},
            "witnesses": [
                {"boundary": {"kind": "CALL_ARGUMENT_OBSERVATION"}, "proof": "MAY"}
            ],
            "diagnostics": [{"code": "FIXED_TRANSPORT_TERMINATION", "message": mode}],
            "provider_panics": ["fixed native provider panic"]
            if mode == "panic"
            else [],
        }
        if mode == "query_termination":
            result["provider_run"] = provider
            result["query_termination"] = {
                "status": "failed",
                "detail": "fixed child failure",
            }

        def document(_root, operation, _arguments, _timeout):
            """只提供固定 wire，不运行待测 CLI 或从实现反推 Oracle。"""
            if operation == "declarations":
                return {
                    "schema": "rqg.graph.declarations.v1",
                    "status": "complete",
                    "source_snapshot": snapshot,
                    "provider_run": provider,
                    "declarations": [declaration],
                    "files": [
                        {"path": "sample.py", "language": "python", "sha256": digest}
                    ],
                }
            if operation == "contract-evidence":
                return result
            raise AssertionError(f"unexpected Graph operation: {operation}")

        parser = argparse.ArgumentParser()
        add_arguments(parser)
        arguments = parser.parse_args(
            [
                "--contract-evidence",
                "--repo",
                str(root),
                "--symbol",
                "sample.consume",
                "--file",
                "sample.py",
            ]
        )
        with (
            patch(
                "runtime.src.evidence_lookup.graph_session", return_value=nullcontext()
            ),
            patch(
                "runtime.src.evidence_lookup._read_graph_document", side_effect=document
            ),
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()),
        ):
            yield arguments


@contextmanager
def bounded_call_evidence_input(mode: str):
    """区分原生关系数量截断与语义求解中断，保留相同的公开查询参数。

    Args:
        mode: 显式 max_sites 截断、真实语义预算、取消、panic 或停止。

    Yields:
        有界 callers 查询参数和可观察输出上下文；不提供虚构调用正证。
    """
    with TemporaryDirectory(prefix="rqg-bounded-call-evidence-") as directory:
        root = Path(directory)
        (root / "sample.py").write_text(
            "def consume(value):\n    return missing_one(value) + missing_two(value)\n",
            encoding="utf-8",
        )
        snapshot = {"sha256": "a" * 64, "files": 1}
        provider = {"sha256": "b" * 64, "termination": {"status": "complete"}}
        declaration = {
            "declaration_id": "sample:consume",
            "kind": "function",
            "language": "python",
            "name": "consume",
            "qualified_name": "sample.consume",
            "source_path": "sample.py",
            "source_range": {"start_line": 1, "end_line": 2},
        }
        bounded = mode in {"bounded", "panic", "query_stopped"}
        termination = {
            "status": "cancelled" if mode == "cancelled" else "budget_exhausted",
            "reason": "call_relation_limit"
            if bounded
            else "native_semantic_query_stopped",
        }

        def document(_root, operation, _arguments, _timeout):
            """固定 schema 与 ProviderRun；数量限制不冒充底层求解失败。"""
            if operation == "declarations":
                return {
                    "schema": "rqg.graph.declarations.v1",
                    "status": "complete",
                    "source_snapshot": snapshot,
                    "provider_run": provider,
                    "declarations": [declaration],
                }
            if operation == "calls":
                return {
                    "schema": "rqg.graph.calls.v1",
                    "status": "partial",
                    "source_snapshot": snapshot,
                    "provider_run": {**provider, "termination": termination},
                    "calls": [],
                    "omissions": [],
                    "query": {
                        "completion": "partial",
                        "targets_truncated": int(bounded),
                    },
                    "query_stopped": mode == "query_stopped",
                    "provider_panics": ["fixed native panic"]
                    if mode == "panic"
                    else [],
                }
            raise AssertionError(f"unexpected Graph operation: {operation}")

        parser = argparse.ArgumentParser()
        add_arguments(parser)
        arguments = parser.parse_args(
            [
                "--repo",
                str(root),
                "--symbol",
                "sample.consume",
                "--file",
                "sample.py",
                "--direction",
                "callees",
                "--depth",
                "1",
                "--max-edges",
                "1",
            ]
        )
        with (
            patch(
                "runtime.src.evidence_lookup.graph_session", return_value=nullcontext()
            ),
            patch(
                "runtime.src.evidence_lookup._read_graph_document", side_effect=document
            ),
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()),
        ):
            yield arguments
