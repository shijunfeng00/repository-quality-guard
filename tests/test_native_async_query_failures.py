"""原生查询错误不能变成空 Evidence；这里只验共享消费者的传输合同。"""

from rqgtest import CaseConfig, StatefulTestCase

from runtime.src.native_async_usage import deferred_async_call_facts
from test_support.async_projection_failure_fixture import async_projection_failure_input


class NativeAsyncQueryFailureCase(StatefulTestCase):
    """单响应中的候选扫描、完整投影与 provider panic 使用同一失败边界。"""

    def __init__(self):
        """在主进程保持传输上下文，使 TestUnit 独立调用正式入口。"""
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """执行正式共享 Evidence 入口，不在测试中重做查询判断。"""
        return deferred_async_call_facts

    def get_input_data(self):
        """单个查询的失败不能被外层 complete 掩盖；未知域仍允许开放。"""
        for stage in ("candidate", "dispatch", "binding"):
            for outcome in ("error", "cancelled", "exceeded_budget"):
                with async_projection_failure_input(stage, outcome) as arguments:
                    yield None, arguments, {}
        for stage in ("candidate_panic", "flow_panic"):
            with async_projection_failure_input(stage, "error") as arguments:
                yield None, arguments, {}
        for stage in ("candidate", "dispatch", "binding"):
            with async_projection_failure_input(stage, "unknown") as arguments:
                yield None, arguments, {}
        with async_projection_failure_input(
            "binding", "source_snapshot_mismatch"
        ) as arguments:
            yield None, arguments, {}
        for outcome in ("unknown", "unsupported"):
            with async_projection_failure_input(
                "materialization", outcome
            ) as arguments:
                yield None, arguments, {}
        with async_projection_failure_input("missing_source", "unknown") as arguments:
            yield None, arguments, {}

    def get_output_data(self):
        """失败拒绝；开放扫描保留完整正证，未知 dispatch 不能冒充精确构造。"""
        yield from (RuntimeError,) * 11
        yield from (1, 0, 1, 1, 0, 0)
        yield RuntimeError

    def equals(self, expected, actual):
        """比较公开结果或错误，不读取生产实现结构。"""
        if expected is RuntimeError:
            return isinstance(actual, RuntimeError) and "原生异步交付" in str(actual)
        return isinstance(actual, tuple) and len(actual) == expected
