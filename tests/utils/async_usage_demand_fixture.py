"""准备 QG 需求与固定传输输入；不执行生产扫描或替代规则判定。"""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from runtime.src.analysis_snapshot import directory_analysis_snapshot
from runtime.src.audit_target import build_parser
from runtime.src.config import GuardConfig
from runtime.src.relation_graph import RepositoryRelationGraph


_SYNC_HELPERS = """def _leaf(value):
    return value + 1

def _middle(value):
    return _leaf(value)

def _root(value):
    return _middle(value)

def _aux_0(value):
    return value + 2

def _aux_1(value):
    return value + 3

def entry(value):
    return _root(value) + _aux_0(value) + _aux_1(value)
"""


_GRAPH_PEER = r"""
import json
from pathlib import Path
import sys

responses = json.loads(Path(__file__).with_suffix(".json").read_text(encoding="utf-8"))
for line in sys.stdin:
    request = json.loads(line)
    response = {"schema": "rqg.graph.session.v1", "id": request["id"]}
    key = " ".join(request["argv"])
    with Path(__file__).with_suffix(".requests.jsonl").open("a", encoding="utf-8") as log:
        log.write(json.dumps(key) + "\n")
    if key in responses:
        response["result"] = responses[key]
    else:
        response["error"] = "固定输入未要求该原生查询：" + key
    print(json.dumps(response), flush=True)
"""


@contextmanager
def graph_peer_input(
    temporary: Path,
    responses: dict,
    *,
    expected_requests: tuple[str, ...] | None = None,
):
    """为异步证据测试共享真实 JSONL 传输，提供固定回执。

    Args:
        temporary: 与被审计 project 并列的临时传输文件目录。
        responses: 按公开命令及选择参数索引的固定协议输入。
        expected_requests: 给定时核对真实命令集合；空元组要求没有任何查询。

    Yields:
        None。生产入口通过正式 RQG_GRAPH_CLI 配置启动此对端。
    """
    peer = temporary / "graph-peer.py"
    peer.write_text(f"#!{sys.executable}\n{_GRAPH_PEER}", encoding="utf-8")
    peer.chmod(0o755)
    peer.with_suffix(".json").write_text(
        json.dumps(responses, ensure_ascii=False), encoding="utf-8"
    )
    previous = os.environ.get("RQG_GRAPH_CLI")
    os.environ["RQG_GRAPH_CLI"] = str(peer)
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("RQG_GRAPH_CLI", None)
        else:
            os.environ["RQG_GRAPH_CLI"] = previous
    if expected_requests is not None:
        log = peer.with_suffix(".requests.jsonl")
        observed = (
            tuple(json.loads(line) for line in log.read_text().splitlines())
            if log.exists()
            else ()
        )
        if sorted(observed) != sorted(expected_requests):
            raise AssertionError(f"unexpected native requests: {observed}")


def _async_usage_responses(snapshot, models: dict, open_calls: list):
    """为固定文件准备异步协议输入，只绑定源码摘要和给定模型身份。

    Args:
        snapshot: 输入制备阶段捕获的两份固定源码。
        models: 每份固定文件的模型摘要；None 表示此输入没有模型。
        open_calls: 固定开放边界，不从源码推导业务事实。

    Returns:
        供独立 JSONL 对端逐字发送的命令回执。
    """
    return {
        f"async-usage --language python --file {path}": {
            "schema": "rqg.graph.async-usage.v1",
            "status": "partial" if open_calls else "complete",
            "source_snapshot": {"sha256": "e" * 64},
            "provider_run": {
                "sha256": "f" * 64,
                "semantic_model_sha256": model,
                "query_scope": f"async-usage:file:{path}:language:python",
                "termination": {"status": "complete"},
            },
            "native_semantics": {
                "projection": "async_usage",
                "coverage_scope": "selected_file_async_usage",
                "source_sha256": hashlib.sha256(
                    snapshot.units[path].source.encode()
                ).hexdigest(),
                "outcome": "complete",
                "procedures": [],
                "flow_analysis": "not_requested",
                "open_calls": open_calls,
            },
            "omissions": [],
            "diagnostics": [],
        }
        for path, model in models.items()
    }


@contextmanager
def settled_async_audit_input(mode):
    """已由普通复用门槛定案的异步定义不得阻塞不相关的 QG 结果。"""
    async_sources = {
        "public": "async def background(value):\n    return value\n",
        "long": (
            "async def _background(value):\n"
            + "".join(f"    value += {number}\n" for number in range(11))
            + "    return value\n"
        ),
        "reused": (
            "async def _background(value):\n    return value\n\n"
            "def first(value):\n    return _background(value)\n\n"
            "def second(value):\n    return _background(value)\n"
        ),
    }
    with TemporaryDirectory(prefix="rqg-async-demand-") as directory:
        temporary = Path(directory)
        root = temporary / "project"
        root.mkdir()
        (root / "sample.py").write_text(
            _SYNC_HELPERS + "\n" + async_sources[mode], encoding="utf-8"
        )
        arguments = build_parser().parse_args([str(root), "--mode", "ignore-diff"])
        # 没有任何 async-usage 回执：多余请求将由真实查询边界传播为失败。
        with graph_peer_input(temporary, {}, expected_requests=()):
            yield arguments


@contextmanager
def async_demand_topology_input(mode, *, explicit_graph: bool = False):
    """保留原跨文件源码：Audit 拒绝 Task 请求，显式 Graph 提供原回执。"""
    with TemporaryDirectory(prefix="rqg-async-demand-coverage-") as directory:
        temporary = Path(directory)
        root = temporary / "project"
        root.mkdir()
        public = mode == "explicit_graph"
        target = "background" if public else "_background"
        source = (
            f"async def {target}(value):\n    return value\n\n"
            f"def factory(value):\n    return {target}(value)\n"
        )
        consumer = "from sample import factory\n\ndef consume(value):\n    return factory(value)\n"
        if mode == "fake_task":
            consumer = (
                "from sample import factory\n\ndef create_task(value):\n    return 0\n\n"
                "def consume(value):\n    return create_task(factory(value))\n"
            )
        for name, text in (("sample.py", source), ("consumer.py", consumer)):
            (root / name).write_text(text, encoding="utf-8")
        config = GuardConfig.load(root)
        snapshot = directory_analysis_snapshot(root, config)
        graph = RepositoryRelationGraph(snapshot)
        model = "a" * 64 if mode in {"candidate", "fake_task"} else None
        open_calls = (
            []
            if model is not None or mode == "missing_signal"
            else [
                {
                    "scope": "task_models",
                    "outcome": "unknown",
                    "reason": "NoActiveModels",
                }
            ]
        )
        if mode == "local_only":
            open_calls[0]["procedure_wire_id"] = "fixed:consumer:consume"
        responses = _async_usage_responses(
            snapshot,
            {"sample.py": model, "consumer.py": model},
            open_calls,
        )
        if mode == "omitted_model_field":
            # 原生 Option::None 按 serde 合同省略此字段；全局缺席回执仍在。
            for response in responses.values():
                response["provider_run"].pop("semantic_model_sha256")
        if mode == "missing_provider_identity":
            for response in responses.values():
                response["provider_run"].pop("sha256")
        elif mode == "failed_probe":
            for response in responses.values():
                response["status"] = "failed"
                response["provider_run"]["termination"]["status"] = "failed"
                response["native_semantics"]["outcome"] = "error"
        elif mode == "stopped_probe":
            for response in responses.values():
                response["native_semantics"]["query_stopped"] = True
        elif mode == "source_mismatch":
            for response in responses.values():
                response["native_semantics"]["source_sha256"] = "0" * 64
        graph_requested = explicit_graph or public
        with graph_peer_input(
            temporary,
            responses if graph_requested else {},
            expected_requests=None if graph_requested else (),
        ):
            yield graph, {"quality_config": None if graph_requested else config}


@contextmanager
def async_context_topology_input(mode: str):
    """准备两个真实文件的同模型或混入模型回执，不固定消费者工作线程数。

    Args:
        mode: same_context 保持模型身份，different_context 只改变 b.py 的摘要。

    Yields:
        真实 normalized_topology 的输入图；对端位于审计 project 之外。
    """
    with TemporaryDirectory(prefix="rqg-async-context-") as directory:
        temporary = Path(directory)
        root = temporary / "project"
        root.mkdir()
        for name, source in (
            ("b.py", "async def b():\n    f()\n"),
            ("a.py", "def a():\n    f()\n"),
        ):
            (root / name).write_text(source, encoding="utf-8")
        snapshot = directory_analysis_snapshot(root, GuardConfig.load(root))
        graph = RepositoryRelationGraph(snapshot)
        responses = _async_usage_responses(
            snapshot,
            {
                "b.py": "b" * 64 if mode == "different_context" else "a" * 64,
                "a.py": "a" * 64,
            },
            [],
        )
        with graph_peer_input(temporary, responses):
            yield graph
