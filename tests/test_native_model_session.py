"""所有原生 Graph 入口在 Session 中重新校验同源码的模型配置。"""

from rqgtest import CaseConfig, StatefulTestCase

from runtime.src.evidence_lookup import GraphQueryResult, query_graph
from test_support.model_session_fixture import model_configuration_session_inputs


class NativeModelSessionConfigurationCase(StatefulTestCase):
    """公开查询不能复用已失效的配置，并能恢复同字节配置。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """让 TestUnit 直接执行公开 Graph 查询。"""
        return query_graph

    def get_input_data(self):
        """保留原两种操作，每种依次查询有效、损坏和恢复配置。"""
        for operation in ("declarations", "flow-state"):
            for arguments, keywords in model_configuration_session_inputs(operation):
                yield None, arguments, keywords

    def get_output_data(self):
        """每种操作必须先成功、拒绝错误版本，再恢复相同身份。"""
        for _operation in ("declarations", "flow-state"):
            observations = []
            yield "initial", observations
            yield RuntimeError
            yield "restored", observations

    def equals(self, expected, actual):
        """独立检查配置拒绝诊断及恢复前后的三个原生身份字段。"""
        if expected is RuntimeError:
            return isinstance(actual, RuntimeError) and "schema_version" in str(actual)
        if not isinstance(actual, GraphQueryResult):
            return False
        phase, observations = expected
        if phase == "initial":
            observations.append(actual)
            return True
        return (
            len(observations) == 1
            and observations[0].snapshot == actual.snapshot
            and observations[0].provider_run == actual.provider_run
            and observations[0].records == actual.records
        )
