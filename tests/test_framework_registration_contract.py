"""真实注册身份和未注册、遮蔽及依赖缺失的质量对照。"""

from rqgtest import CaseConfig, TestCase
from runtime.src.scanner import RepositoryScanner
from test_support.framework_registration_inputs import MODEL_SOURCE, SQL_SOURCE
from tests.utils.framework_registration_inputs import (
    prepare_framework_registration,
    registration_observation,
)


class FrameworkRegistrationContractCase(TestCase):
    """同一 helper 仅在真实注册的静态合同成立时保留协议边。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return RepositoryScanner.scan

    def get_input_data(self):
        def inputs():
            yield ((MODEL_SOURCE, True, False),)
            yield ((MODEL_SOURCE.replace("    @validate('value')\n", ""), True, False),)
            yield (
                (
                    MODEL_SOURCE.replace("class Route(BaseModel):", "class Route:"),
                    True,
                    False,
                ),
            )
            yield ((MODEL_SOURCE, False, False),)
            yield ((MODEL_SOURCE, True, True),)
            yield (
                (
                    MODEL_SOURCE.replace(
                        "class Route(BaseModel):",
                        "validate = lambda name: lambda f: f\nclass Route(BaseModel):",
                    ),
                    True,
                    False,
                ),
            )
            yield ((SQL_SOURCE, True, False),)
            yield (
                (
                    SQL_SOURCE.replace(
                        "    @events.listens_for(engine.sync_engine, 'connect')\n", ""
                    ),
                    True,
                    False,
                ),
            )
            yield (
                (
                    SQL_SOURCE.replace(
                        "    @events.listens_for(engine.sync_engine, 'connect')",
                        "    @events.listens_for(engine.sync_engine, url)",
                    ),
                    True,
                    False,
                ),
            )

            yield (
                (
                    MODEL_SOURCE.replace("@validate('value')", "@validate('not_declared')"),
                    True,
                    False,
                ),
            )
            yield ((SQL_SOURCE.replace("'connect'", "'unrecognized'"), True, False),)
            yield (
                (
                    "class Route:\n    @property\n    def hook(self):\n        return 1\n",
                    True,
                    False,
                ),
            )

        for args, in inputs():
            with prepare_framework_registration(*args) as scanner:
                yield ((scanner,),)

    def get_output_data(self):
        yield False, ["external:pydantic.functional_validators.field_validator"]
        for found in (True, False, False, True, True):
            yield found, []
        yield False, ["external:sqlalchemy.event.api.listens_for"]
        yield True, []
        yield False, []
        yield False, []
        yield False, []
        yield False, []

    def equals(self, expected, actual):
        return expected == registration_observation(actual)
