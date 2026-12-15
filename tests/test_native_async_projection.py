"""消费者协议回归；不把合成 transport 输入计作原生 Task 模型验收。"""

from rqgtest import CaseConfig, StatefulTestCase, TestCase

from runtime.src.native_async_usage import deferred_async_call_facts
from runtime.src.topology_policy import symbol_usage_evidence
from test_support.async_projection_fixture import (
    async_projection_input,
    task_site_topology,
)


class NativeAsyncProjectionCase(StatefulTestCase):
    """没有旧调用边的同步跨文件 caller 仍交给 Graph；失败不能静默清空。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """由正式 TestUnit 执行生产消费者。"""
        return deferred_async_call_facts

    def get_input_data(self):
        """固定目标身份、alias 与实际 scheduler site；同时核授权范围与中断。"""
        for mode in (
            "direct",
            "alias",
            "two_schedulers",
            "duplicate_receipt",
            "scope_excluded",
            "cancelled",
            "budget",
            "session_changed",
            "unknown_candidates",
            "candidate_budget",
            "candidate_sha",
            "snapshot_changed",
            "model_changed",
            "unknown",
            "unsupported",
            "cancelled_empty",
            "exceeded_budget",
        ):
            with async_projection_input(mode) as arguments:
                yield None, arguments, {}

    def get_output_data(self):
        """重复 receipt 仍一个 site；中断拒绝，开放子域不抹除完整响应正证。"""
        yield (1, 2)
        yield (1, 4)
        yield (2, 2)
        yield (1, 2)
        yield ()
        yield RuntimeError
        yield RuntimeError
        yield RuntimeError
        yield (1, 2)
        yield RuntimeError
        yield RuntimeError
        yield RuntimeError
        yield RuntimeError
        yield ()
        yield ()
        yield RuntimeError
        yield RuntimeError

    def equals(self, expected, actual):
        """检查跨文件身份、原生 alias 与未知执行结果，不检查实现结构。"""
        if expected is RuntimeError:
            return isinstance(actual, RuntimeError) and "原生异步交付" in str(actual)
        if expected == ():
            return actual == ()
        if not isinstance(actual, tuple) or len(actual) != 1:
            return False
        call = actual[0]
        return (
            call.caller_symbol_id == "scheduler.factory"
            and call.target_symbol_id == "producer._leaf"
            and call.path.as_posix() == "scheduler.py"
            and len(call.task_scheduling) == expected[0]
            and all(
                len(task.alias_event_ids) == expected[1]
                for task in call.task_scheduling
            )
        )


class TaskSchedulerSiteCountCase(TestCase):
    """共享 policy 统计实际 scheduler 位置，而不是构造点或 receipt 数量。"""

    def get_enterpoint(self):
        """调用三条规则共享的公共 usage DTO 生产入口。"""
        return symbol_usage_evidence

    def get_input_data(self):
        """同一构造的两个 site 与相同 site 的重复 receipt。"""
        yield (task_site_topology((1, 2)),)
        yield (task_site_topology((1, 1)),)

    def get_output_data(self):
        """位置的独立数量是 2 和 1，不以当前实现反推期望。"""
        yield 2
        yield 1

    def equals(self, expected, actual):
        """报告保留 UNKNOWN 的完成与取消边界。"""
        usage = actual.as_dict()["async_usage"]
        return (
            actual.independent_task_sites == expected
            and usage["independent_scheduling"] == "PROVEN"
            and usage["body_completion"] == "UNKNOWN"
            and usage["cancellation"] == "UNKNOWN"
        )
