"""冻结配置选择与实时安装目录归属的公开查询合同。"""

from rqgtest import CaseConfig, TestCase
from test_support.frozen_model_configuration import frozen_model_observation


class FrozenModelConfigurationCase(TestCase):
    """历史和暂存输入分别使用自身配置，并拒绝损坏配置。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return frozen_model_observation

    def get_input_data(self):
        for mode in ("base", "index"):
            for valid in (True, False):
                yield (mode, valid), {}

    def get_output_data(self):
        for expected in ("a", "b"):
            yield expected
            yield "REJECTED_CONFIG"

    def equals(self, expected, actual):
        return expected == actual


class FrozenCatalogOwnerCase(TestCase):
    """冻结配置的 catalog 相对路径在原始仓库解析。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        from test_support.frozen_model_configuration import frozen_catalog_observation

        return frozen_catalog_observation

    def get_input_data(self):
        yield (), {}

    def get_output_data(self):
        yield False, True

    def equals(self, expected, actual):
        return expected == actual
