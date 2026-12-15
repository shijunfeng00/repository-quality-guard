"""真实会话按文件交付完整覆盖，并拒绝不同模型身份混入同一拓扑。"""

from rqgtest import CaseConfig, StatefulTestCase

from runtime.src.relation_graph import normalized_topology
from test_support.async_usage_demand_fixture import async_context_topology_input


class NativeAsyncContextCase(StatefulTestCase):
    """以公开拓扑和失败结果保护稳定排序、完整文件覆盖及模型上下文一致性。"""

    def __init__(self):
        """输入对端配置在主进程保持到官方 TestUnit 调用结束。"""
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """直接执行真实拓扑入口，不绕过传输、源码或模型身份校验。"""
        return normalized_topology

    def get_input_data(self):
        """两份源码相同，第二输入只改变一份文件的有效模型摘要。"""
        for mode in ("same_context", "different_context"):
            with async_context_topology_input(mode) as graph:
                yield None, (graph,), {}

    def get_output_data(self):
        """同模型完整交付两文件；不同模型必须显式拒收。"""
        yield ("a.py", "b.py")
        yield RuntimeError

    def equals(self, expected, actual):
        """只比较公开覆盖和模型混入错误，不约束工作线程数量。"""
        if expected is RuntimeError:
            return isinstance(actual, RuntimeError) and "模型上下文改变" in str(actual)
        return (
            tuple(row.path.as_posix() for row in actual.async_usage_queries) == expected
            and not actual.deferred_async_calls
            and all(
                row.status == "COMPLETE"
                and row.source_snapshot_sha256 == "e" * 64
                and row.semantic_model_sha256 == "a" * 64
                for row in actual.async_usage_queries
            )
        )
