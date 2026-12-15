"""通过公开查询验证真实 JSONL 子进程超时退休和请求级错误恢复。"""

from rqgtest import CaseConfig, StatefulTestCase

from runtime.src.evidence_lookup import (
    GraphQueryResult,
    GraphSessionUnusableError,
    query_graph,
)
from test_support.graph_session_lifecycle_fixture import (
    graph_session_lifecycle_inputs,
    session_process_retired,
)


class NativeSessionTimeoutCase(StatefulTestCase):
    """超时后拒绝后续写入、保留已交付结果并允许新会话。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return query_graph

    def get_input_data(self):
        yield from graph_session_lifecycle_inputs("timeout")

    def get_output_data(self):
        observations = []
        yield "initial", observations
        yield GraphSessionUnusableError
        yield GraphSessionUnusableError
        yield "fresh_session", observations

    def equals(self, expected, actual):
        if expected is GraphSessionUnusableError:
            return isinstance(actual, GraphSessionUnusableError) and str(actual) in {
                "Graph Session 查询超时",
                "Graph Session 已不可用",
            }
        if not isinstance(actual, GraphQueryResult):
            return False
        phase, observations = expected
        if (
            actual.snapshot.get("sha256") != "snapshot"
            or actual.provider_run.get("sha256") != "provider"
        ):
            return False
        if phase == "initial":
            observations.append(actual)
            return True
        return (
            len(observations) == 1
            and observations[0].snapshot == actual.snapshot
            and observations[0].provider_run == actual.provider_run
            and session_process_retired("timeout")
        )


class NativeSessionRecoverableErrorCase(StatefulTestCase):
    """匹配当前请求的普通错误不破坏后续查询，正常退出必须回收子进程。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return query_graph

    def get_input_data(self):
        yield from graph_session_lifecycle_inputs("recoverable")

    def get_output_data(self):
        observations = []
        yield RuntimeError
        yield "recovered", observations
        yield "fresh_session", observations

    def equals(self, expected, actual):
        if expected is RuntimeError:
            return (
                isinstance(actual, RuntimeError)
                and not isinstance(actual, GraphSessionUnusableError)
                and "unsupported" in str(actual)
            )
        if (
            not isinstance(actual, GraphQueryResult)
            or actual.snapshot.get("sha256") != "snapshot"
        ):
            return False
        phase, observations = expected
        if phase == "recovered":
            observations.append(actual)
            return True
        return (
            len(observations) == 1
            and observations[0].snapshot == actual.snapshot
            and observations[0].provider_run == actual.provider_run
            and session_process_retired("recoverable")
        )
