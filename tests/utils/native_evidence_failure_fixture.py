"""残留正证伴随失败状态的固定输入，验证生产消费者不会继续签发结论。"""

from __future__ import annotations

import ast
from contextlib import ExitStack, contextmanager, nullcontext
import hashlib
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

from runtime.src.analysis_snapshot import PythonUnit, RepositoryAnalysisSnapshot
from runtime.src.config import GuardConfig
from runtime.src.evidence_lookup import GraphQueryResult
from runtime.src.scanner import RepositoryScanner


def failure_result(
    mode: str, schema: str, records: tuple[dict, ...], coverage: dict
) -> GraphQueryResult:
    """声明固定的原生执行状态，不从待测失败判定函数生成预期。

    Args:
        mode: 独立固定的执行状态。
        schema: 原生职责对应的协议名称。
        records: 状态切换时保持原样的已有事实。
        coverage: 同一查询覆盖及来源信息。

    Returns:
        固定传输 DTO，仅用于消费者失败隔离，不代替原生能力验收。
    """
    termination = (
        mode
        if mode in {"failed", "cancelled", "budget_exhausted"}
        else "partial"
        if mode == "partial"
        else "complete"
    )
    return GraphQueryResult(
        operation="flow-state" if schema == "flow_state" else "declarations",
        native_schema=f"rqg.graph.{schema}.v1",
        snapshot={"sha256": "a" * 64, "files": 1},
        provider_run={"sha256": "b" * 64, "termination": {"status": termination}},
        records=records,
        coverage={
            **coverage,
            "provider_panics": ["fixed provider failure"] if mode == "panic" else [],
            "query_stopped": mode == "query_stopped",
        },
        diagnostics=({"code": "FIXED_TRANSPORT_STATE", "message": mode},),
        status="ERROR"
        if mode == "failed"
        else "PARTIAL"
        if mode != "complete"
        else "COMPLETE",
    )


@contextmanager
def native_failure_scan_input(mode: str):
    """给真实 Scanner 保留同源完整回执，单独改变执行终止状态。

    Args:
        mode: 完整、正常 PARTIAL，或五种失败/中断情况。

    Yields:
        已有 Scanner 实例；测试执行器负责调用 scan。
    """
    source = (
        "import builtins as native\n\n"
        "def eval(value):\n    return value\n\n"
        "def run():\n    return eval(1)\n\n"
        "def coerce(value):\n    return native.bool(value)\n"
    )
    with TemporaryDirectory(prefix="rqg-native-failure-scan-") as directory:
        root = Path(directory)
        (root / "sample.py").write_text(source, encoding="utf-8")
        digest = hashlib.sha256(source.encode()).hexdigest()
        tree = ast.parse(source)
        offsets = [0]
        for line in source.splitlines(keepends=True):
            offsets.append(offsets[-1] + len(line.encode()))

        def location(node: ast.AST) -> dict:
            """固定源码坐标只用于关联输入，不证明语言语义。"""
            return {
                "source_path": "sample.py",
                "source_range": {
                    "start_byte": offsets[node.lineno - 1] + node.col_offset,
                    "end_byte": offsets[node.end_lineno - 1] + node.end_col_offset,
                    "start_line": node.lineno,
                },
            }

        definitions = {
            node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)
        }
        identities = {
            name: {
                "procedure_wire_id": f"sample:{name}",
                "snapshot_match": True,
                "source_sha256": digest,
                "source": location(node),
            }
            for name, node in definitions.items()
        }
        calls = {
            name: next(
                node
                for node in ast.walk(definitions[name])
                if isinstance(node, ast.Call)
            )
            for name in ("run", "coerce")
        }
        procedures = [
            {
                "identity": identities["eval"],
                "calls": [],
                "callee_body_completion": {
                    "callee_body_normal_completion": "PROVEN",
                    "scope": "CALLEE_BODY_AFTER_ENTRY_ONLY",
                },
            },
            {
                "identity": identities["run"],
                "calls": [
                    {
                        "call_site_id": 0,
                        "source": location(calls["run"]),
                        "arguments": [],
                        "dispatch": {
                            "outcome": "complete",
                            "coverage": "exhaustive",
                            "boundaries": [],
                            "candidates": [
                                {
                                    "proof": "proven",
                                    "completeness": "complete",
                                    "target": identities["eval"],
                                    "call_bindings": {
                                        "outcome": "complete",
                                        "coverage": "exhaustive",
                                    },
                                }
                            ],
                        },
                    }
                ],
            },
            {
                "identity": identities["coerce"],
                "calls": [
                    {
                        "call_site_id": 1,
                        "source": location(calls["coerce"]),
                        "arguments": [
                            {"value_id": 5, "keyword": None, "expansion": "direct"}
                        ],
                        "dispatch": {
                            "outcome": "complete",
                            "coverage": "exhaustive",
                            "candidates": [],
                            "boundaries": [
                                {
                                    "kind": "external",
                                    "proof": "proven",
                                    "target": None,
                                    "external_identity": {
                                        "owner_fqn": "builtins",
                                        "member": "bool",
                                    },
                                }
                            ],
                        },
                    }
                ],
            },
        ]
        result = failure_result(
            mode,
            "flow_state",
            (
                {
                    "procedure_wire_id": "sample:coerce",
                    "binding_events": [],
                    "incoming_parameters": [
                        {"name": "value", "exact_read_values": [5]}
                    ],
                },
            ),
            {
                "native_semantics": {
                    "outcome": "complete",
                    "source_sha256": digest,
                    "procedures": procedures,
                }
            },
        )
        snapshot = RepositoryAnalysisSnapshot(
            root,
            "DIRECTORY",
            {
                "sample.py": PythonUnit("sample.py", source, tree),
            },
        )
        scanner = RepositoryScanner(root, GuardConfig(), snapshot)
        with ExitStack() as stack:
            for module in ("native_inert_calls", "native_boolean_calls"):
                stack.enter_context(
                    patch(
                        f"runtime.src.{module}.get_graph_cli_executable",
                        return_value=sys.executable,
                    )
                )
                stack.enter_context(
                    patch(
                        f"runtime.src.{module}.graph_session",
                        return_value=nullcontext(),
                    )
                )
                stack.enter_context(
                    patch(f"runtime.src.{module}.query_graph", return_value=result)
                )
            yield scanner


@contextmanager
def source_confirmation_input(mode: str):
    """读取真实源码但固定 Graph 状态，校验 Schema 源身份确认边界。

    Args:
        mode: 初始查询或确认查询的失败场景。

    Yields:
        真实源码目录、初始声明结果与读取范围；不调用待测读取函数。
    """
    with TemporaryDirectory(prefix="rqg-native-source-confirm-") as directory:
        root = Path(directory)
        (root / "sample.py").write_bytes(b"value = 1\n")
        coverage = {"files": [{"path": "sample.py"}]}
        initial = failure_result(
            "failed" if mode == "initial_failed" else "complete",
            "declarations",
            (),
            coverage,
        )
        confirmation = failure_result(
            "complete" if mode == "initial_failed" else mode,
            "declarations",
            (),
            coverage,
        )
        with patch(
            "runtime.src.evidence_lookup.query_graph", return_value=confirmation
        ):
            yield root, initial, {"sample.py"}
