"""查询失败的固定传输输入；不构造原生 dispatch、绑定或 Task 证明。"""

from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from unittest.mock import patch

from runtime.src import native_async_usage
from test_support.async_projection_fixture import async_projection_input


@contextmanager
def async_projection_failure_input(stage: str, outcome: str):
    """复用原协议输入，只改变一个查询状态，正式入口由 TestUnit 调用。

    Args:
        stage: 候选、dispatch、binding、provider 或 materialization 传输位置。
        outcome: 该位置的固定原生协议状态，不由待测实现推导。

    Yields:
        公开消费者的快照、Topology 与范围参数；不直接执行待测入口。
    """
    with async_projection_input("direct") as arguments:
        transport = native_async_usage.query_graph

        def query(root, operation, **options):
            """保持其他来源身份，显式呈现候选、dispatch 或 binder 的失败。"""
            result = transport(root, operation, **options)
            if operation != "async-usage":
                raise AssertionError(
                    "the complete async projection is one native request"
                )
            coverage = deepcopy(result.coverage)
            native = coverage["native_semantics"]
            if stage.endswith("panic"):
                coverage["provider_panics"] = ["fixed transport provider failure"]
            elif stage == "candidate":
                native["open_calls"] = [{"call_site_id": 0, "outcome": outcome}]
            elif stage == "materialization":
                native["outcome"] = outcome
                native["procedures"] = []
            elif stage == "missing_source":
                native.pop("source_sha256")
            elif stage == "binding":
                inventory = native["procedures"][0]["deferred_task_activations"]
                inventory["receipts"] = []
                if outcome in {"cancelled", "exceeded_budget"}:
                    inventory["outcome"] = "query_stopped"
                    inventory["query_stopped"] = True
                    inventory["open_reasons"] = ["QueryStopped"]
                elif outcome == "error":
                    inventory["outcome"] = "error"
                else:
                    inventory["outcome"] = "complete"
                    inventory["open_reasons"] = ["ConstructionBindingOpen"]
            else:
                dispatch = native["procedures"][0]["calls"][0]["dispatch"]
                dispatch["outcome"] = outcome
            return replace(
                result, records=tuple(native["procedures"]), coverage=coverage
            )

        with patch.object(native_async_usage, "query_graph", side_effect=query):
            yield arguments
