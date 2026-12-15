"""默认 Audit 不请求 Task，显式 Graph 保留完整身份、范围与失败合同。"""

from rqgtest import CaseConfig, StatefulTestCase, TestCase

from runtime.src.cli import scan_target
from runtime.src.relation_graph import normalized_topology
from test_support.async_usage_demand_fixture import (
    async_demand_topology_input,
    settled_async_audit_input,
)


class SettledAsyncAuditCase(TestCase):
    """公开、长函数和已有复用的异步函数不阻塞普通 helper 审计。"""

    def __init__(self):
        """固定传输上下文在主进程保持到真实扫描结束。"""
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """生产入口自行构造拓扑并执行三条 helper 规则。"""
        return scan_target

    def get_input_data(self):
        """只准备不同需求边界，不主动调用待测入口。"""
        for mode in ("public", "long", "reused"):
            with settled_async_audit_input(mode) as arguments:
                yield ((arguments,), {})

    def get_output_data(self):
        """五个普通 helper、一个过度拆分 owner 和一条调用链的预期保持。"""
        expected = {
            ("QG001", "sample._leaf"),
            ("QG001", "sample._middle"),
            ("QG001", "sample._root"),
            ("QG001", "sample._aux_0"),
            ("QG001", "sample._aux_1"),
            ("QG013", "module:sample.py"),
            ("QG168", "sample._root"),
        }
        for _ in range(3):
            yield expected

    def equals(self, expected, actual):
        """检查真实 Finding；多余异步请求由传输边界直接拒绝。"""
        _target, report, _interfaces = actual
        return {
            (item.code, item.symbol)
            for item in report.findings
            if item.code in {"QG001", "QG013", "QG168"}
        } == expected


class AsyncDemandCoverageCase(TestCase):
    """活动模型或 Task 拼写不能触发 Audit 查询，显式 Graph 仍覆盖 caller。"""

    def __init__(self):
        """真实拓扑在固定原生传输上下文中构建。"""
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """直接返回生产拓扑入口。"""
        return normalized_topology

    def get_input_data(self):
        """保留原三份源码，只在显式 Graph 查询同步 factory 所在文件。"""
        for mode in ("candidate", "fake_task", "explicit_graph"):
            with async_demand_topology_input(mode) as (graph, options):
                yield ((graph,), options)

    def get_output_data(self):
        """Audit 无查询；显式图无模型也查询两份源码。"""
        yield False
        yield False
        yield True

    def equals(self, expected, actual):
        """审计不能制造未请求回执；图查询仍保留完整 caller 范围。"""
        if not expected:
            return not actual.async_usage_queries and not actual.deferred_async_calls
        return (
            tuple(row.path.as_posix() for row in actual.async_usage_queries)
            == ("consumer.py", "sample.py")
            and not actual.deferred_async_calls
            and all(
                row.semantic_model_sha256 is None
                and row.as_dict()["scope"] == "selected_file_async_usage"
                for row in actual.async_usage_queries
            )
        )


class AsyncAuditNoTaskQueryCase(TestCase):
    """默认 Audit 无需先探测模型；原八种协议输入另由显式 Graph 验证。"""

    def __init__(self):
        """保持真实 JSONL 对端直到官方 TestUnit 调用和比对结束。"""
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """执行带质量配置的真实拓扑入口。"""
        return normalized_topology

    def get_input_data(self):
        """原源码保留，传输对端不供应回执并拒绝任何额外查询。"""
        with async_demand_topology_input("no_models") as (graph, options):
            yield ((graph,), options)

    def get_output_data(self):
        """未请求不能被输出成模型缺席、零计数、失败或停止。"""
        yield None

    def equals(self, expected, actual):
        """只核对公开拓扑中没有虚构 Task 证据；零查询由真实对端核验。"""
        return not actual.deferred_async_calls and not actual.async_usage_queries


class ExplicitAsyncGraphContractCase(StatefulTestCase):
    """原模型、OPEN、来源和失败协议继续由显式 Graph 原样消费。"""

    def __init__(self):
        """固定 JSONL 对端持续到官方 TestUnit 调用与比较完成。"""
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """显式查询执行完整的生产拓扑入口。"""
        return normalized_topology

    def get_input_data(self):
        """活动、全局无模型、局部 OPEN 和失败均保持原源码及原协议输入。"""
        for mode in (
            "candidate",
            "fake_task",
            "no_models",
            "omitted_model_field",
            "missing_signal",
            "local_only",
            "missing_provider_identity",
            "failed_probe",
            "stopped_probe",
            "source_mismatch",
        ):
            with async_demand_topology_input(mode, explicit_graph=True) as (
                graph,
                options,
            ):
                yield None, (graph,), options

    def get_output_data(self):
        """图查询始终返回完整 caller 范围；真实失败仍不能伪装缺席。"""
        for mode in (
            "candidate",
            "fake_task",
            "no_models",
            "omitted_model_field",
            "missing_signal",
            "local_only",
        ):
            yield mode
        yield ValueError
        yield from (RuntimeError,) * 3

    def equals(self, expected, actual):
        """保留原身份/失败 Oracle，不用 Audit 的无需查询来掩盖 Graph 错误。"""
        if expected is ValueError:
            return isinstance(actual, ValueError) and "缺少来源身份" in str(actual)
        if expected is RuntimeError:
            return isinstance(actual, RuntimeError) and "原生异步交付" in str(actual)
        if isinstance(actual, Exception) or actual.deferred_async_calls:
            return False
        rows = [row.as_dict() for row in actual.async_usage_queries]
        if tuple(row["path"] for row in rows) != ("consumer.py", "sample.py"):
            return False
        model = "a" * 64 if expected in {"candidate", "fake_task"} else None
        if not all(
            row["scope"] == "selected_file_async_usage"
            and row["semantic_model_sha256"] == model
            and row["provider_run_sha256"] == "f" * 64
            and row["source_snapshot_sha256"] == "e" * 64
            for row in rows
        ):
            return False
        if expected in {"candidate", "fake_task", "missing_signal"}:
            return all(not row["open_boundaries"] for row in rows)
        caller = "fixed:consumer:consume" if expected == "local_only" else None
        return all(
            row["open_boundaries"]
            == [
                {
                    "scope": "task_models",
                    "outcome": "unknown",
                    "reason": "NoActiveModels",
                    "caller_procedure_id": caller,
                    "call_site_id": None,
                }
            ]
            for row in rows
        )
