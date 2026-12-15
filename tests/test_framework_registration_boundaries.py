"""验证注册来源、模式和未知包装器保留明确边界。"""

from rqgtest import CaseConfig, TestCase
from test_support.framework_registration_inputs import (
    MODEL_SOURCE,
    SQL_SOURCE,
    observe_framework_registration,
)


class FrameworkRegistrationBoundaryCase(TestCase):
    """独立核对真实框架 API 与同名、未知注册形态。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return observe_framework_registration

    def get_input_data(self):
        model = MODEL_SOURCE.replace(
            "field_validator as validate", "model_validator as validate"
        )
        yield (
            (
                model.replace("@validate('value')", "@validate(mode='before')"),
                True,
                False,
            ),
        )
        yield (
            (
                model.replace("@validate('value')", "@validate(mode='unknown')"),
                True,
                False,
            ),
        )
        yield (
            (
                MODEL_SOURCE.replace(
                    "@validate('value')", "@validate('value', mode='wrap')"
                ),
                True,
                False,
            ),
        )
        yield (
            (
                MODEL_SOURCE.replace(
                    "@validate('value')", "@validate('value', mode='unknown')"
                ),
                True,
                False,
            ),
        )
        yield (
            (
                MODEL_SOURCE.replace(
                    "    @classmethod", "    @unknown\n    @classmethod"
                ),
                True,
                False,
            ),
        )
        yield ((SQL_SOURCE, False, False),)
        yield (
            (
                SQL_SOURCE.replace("def setup(url):", "events = None\ndef setup(url):"),
                True,
                False,
            ),
        )
        yield (
            (
                SQL_SOURCE.replace("    def _hook", "    @unknown\n    def _hook"),
                True,
                False,
            ),
        )

    def get_output_data(self):
        yield False, ["external:pydantic.functional_validators.model_validator"]
        yield False, []
        yield False, ["external:pydantic.functional_validators.field_validator"]
        for found in (False, False, False, True, False):
            yield found, []

    def equals(self, expected, actual):
        return expected == actual
