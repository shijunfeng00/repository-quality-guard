"""未安装的外部装饰器消费函数对象，不伪造协议注册。"""

from rqgtest import CaseConfig, TestCase
from runtime.src.scanner import RepositoryScanner
from tests.utils.framework_registration_inputs import (
    prepare_framework_registration,
    registration_observation,
)


class DecoratorConsumptionCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return RepositoryScanner.scan

    def get_input_data(self):
        def inputs():
            for prefix in (
                "from foreign_api import accept as consume\n@consume\n",
                "import foreign_api as api\n@api.bind('ready')\n",
                "from foreign_api import accept as consume\nconsume = lambda f: f\n@consume\n",
                "",
            ):
                yield ((prefix + "def _hook(value):\n    return value + 1\n", False, False),)

        for args, in inputs():
            with prepare_framework_registration(*args) as scanner:
                yield ((scanner,),)

    def get_output_data(self):
        for found in (False, False, True, True):
            yield found, []

    def equals(self, expected, actual):
        return expected == registration_observation(actual)
