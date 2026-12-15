"""真实 CLI 单请求返回协程构造与交付；需要当前同源 native CLI。"""

import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase

from runtime.src.evidence_lookup import query_graph


class NativeAsyncUsageCase(TestCase):
    """同步 caller 的精确原生目标必须进入候选，shadow/普通函数不能冒充。"""

    def __init__(self):
        """在主进程让正式 TestUnit 调用当前同源的原生查询。"""
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """正式 TestUnit 直接调用生产 Graph 公开入口。"""
        return query_graph

    def get_input_data(self):
        """保持真实跨文件 import/local alias 与动态 formal 的独立源码输入。"""
        samples = (
            "async def work(value):\n    return value\n\ndef factory(value):\n    return work(value)\n",
            "from producer import work as make\n\ndef factory(value):\n    return make(value)\n",
            "from producer import work as make\n\ndef factory(value):\n    callback = make\n    return callback(value)\n",
            "from producer import work as make\n\ndef factory(make, value):\n    return make(value)\n",
            "def work(value):\n    return value\n\ndef factory(value):\n    return work(value)\n",
        )
        for source in samples:
            with TemporaryDirectory(prefix="rqg-native-async-usage-") as directory:
                root = Path(directory)
                (root / "producer.py").write_text(
                    "async def work(value):\n    return value\n", encoding="utf-8"
                )
                (root / "factory.py").write_text(source, encoding="utf-8")
                yield (
                    (root, "async-usage"),
                    {
                        "file": "factory.py",
                        "language": "python",
                    },
                )

    def get_output_data(self):
        """前三项构造并返回 coroutine；formal shadow 开放；普通调用不是构造。"""
        yield "factory.py"
        yield "producer.py"
        yield "producer.py"
        yield "open"
        yield "none"

    def equals(self, expected, actual):
        """只检验真实 source-bound 原生证据和协议，不靠名字推定调度或完成。"""
        native = actual.coverage.get("native_semantics", {})
        procedures = native.get("procedures")
        metadata_fields = {
            "identity",
            "kind",
            "lexical_parent_id",
            "properties",
            "source_range_holes",
            "captures",
        }
        if (
            native.get("projection") != "async_usage"
            or native.get("coverage_scope") != "selected_file_async_usage"
            or native.get("query_stopped") is not False
            or "diagnostic_ir" in native
            or not isinstance(procedures, list)
            or not procedures
            or actual.records != tuple(procedures)
            or any(
                not isinstance(procedure, dict)
                or not metadata_fields.issubset(procedure)
                or procedure["identity"].get("source", {}).get("source_path")
                != "factory.py"
                or procedure["identity"].get("snapshot_match") is not True
                or procedure["identity"].get("source_sha256")
                != native.get("source_sha256")
                or not isinstance(procedure.get("calls"), list)
                or not isinstance(procedure.get("deferred_async_result_uses"), list)
                or not isinstance(procedure.get("deferred_task_activations"), dict)
                or procedure["deferred_task_activations"].get("scope")
                != "witnessed_instances_only"
                or procedure["deferred_task_activations"].get("receipts") != []
                for procedure in procedures
            )
        ):
            return False
        origins = [
            (procedure, origin)
            for procedure in procedures
            for origin in procedure["deferred_async_result_uses"]
        ]
        if expected in {"open", "none"}:
            return not origins and (
                expected != "open" or bool(native.get("open_calls"))
            )
        if len(origins) != 1:
            return False
        procedure, origin = origins[0]
        calls = [
            call
            for call in procedure["calls"]
            if call.get("call_site_id") == origin.get("origin_call_site_id")
        ]
        if len(calls) != 1:
            return False
        call = calls[0]
        dispatch = call.get("dispatch", {})
        candidates = dispatch.get("candidates", [])
        if len(candidates) != 1:
            return False
        candidate = candidates[0]
        caller = procedure["identity"]
        target = candidate.get("target", {})
        return (
            origin.get("scope") == "exact_local_value_id"
            and type(origin.get("value_id")) is int
            and origin["value_id"] in call.get("normal_results", [])
            and type(origin.get("origin_call_site_id")) is int
            and any(
                use.get("kind") == "procedure_return" for use in origin.get("uses", [])
            )
            and dispatch.get("outcome") == "complete"
            and dispatch.get("coverage") == "exhaustive"
            and dispatch.get("boundaries") == []
            and candidate.get("proof") == "proven"
            and candidate.get("completeness") == "complete"
            and caller.get("snapshot_match") is True
            and caller.get("source_sha256") == native.get("source_sha256")
            and target.get("snapshot_match") is True
            and target.get("source", {}).get("source_path") == expected
            and target.get("source", {}).get("declaration_segments", [])[-1:]
            == ["work"]
            and caller.get("source", {}).get("declaration_segments", [])[-1:]
            == ["factory"]
            and len(target.get("source_sha256", "")) == hashlib.sha256().digest_size * 2
        )
