"""未安装的外部装饰器消费函数对象，不伪造协议注册。"""

from rqgtest import CaseConfig, TestCase
from test_support.framework_registration_inputs import observe_framework_registration


class DecoratorConsumptionCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return observe_framework_registration

    def get_input_data(self):
        for prefix in (
            "from foreign_api import accept as consume\n@consume\n",
            "import foreign_api as api\n@api.bind('ready')\n",
            "from foreign_api import accept as consume\nconsume = lambda f: f\n@consume\n",
            "",
        ):
            yield ((prefix + "def _hook(value):\n    return value + 1\n", False, False),)

    def get_output_data(self):
        for found in (False, False, True, True):
            yield found, []

    def equals(self, expected, actual):
        return expected == actual
