"""冻结配置选择与实时安装目录归属的公开查询合同。"""

from rqgtest import CaseConfig, Outcome, TestCase
from runtime.src.evidence_lookup import native_model_catalog_present, query_graph
from tests.utils.frozen_model_configuration import (
    frozen_catalog_input,
    frozen_model_input,
)


class FrozenModelConfigurationCase(TestCase):
    """历史和暂存输入各查询自身配置，而不是后来写入的工作树配置。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return query_graph

    def get_input_data(self):
        for mode in ("base", "index"):
            yield from frozen_model_input(mode, valid=True)

    def get_output_data(self):
        yield "a"
        yield "b"

    def equals(self, expected, actual):
        if actual.query_failed or not actual.records:
            return False
        record = actual.records[0]
        return record["local_name"] == expected and record["resolution"][
            "target_files"
        ] == [f"{expected}.py"]


class FrozenModelConfigurationRejectionCase(TestCase):
    """无效的历史和暂存模型配置由原生查询实际拒绝。"""

    def __init__(self):
        super().__init__(type=Outcome.EXCEPTION, config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return query_graph

    def get_input_data(self):
        for mode in ("base", "index"):
            yield from frozen_model_input(mode, valid=False)

    def get_output_data(self):
        yield "schema_version"
        yield "schema_version"

    def equals(self, expected, actual):
        return isinstance(actual, RuntimeError) and expected in str(actual)


class FrozenCatalogOwnerCase(TestCase):
    """冻结配置的 catalog 相对路径在原始仓库解析。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return native_model_catalog_present

    def get_input_data(self):
        yield from frozen_catalog_input()

    def get_output_data(self):
        yield False
        yield True

    def equals(self, expected, actual):
        return expected == actual
