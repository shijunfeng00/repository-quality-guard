"""验证注册来源、模式和未知包装器保留明确边界。"""

from rqgtest import CaseConfig, TestCase
from runtime.src.scanner import RepositoryScanner
from test_support.framework_registration_inputs import MODEL_SOURCE, SQL_SOURCE
from tests.utils.framework_registration_inputs import (
    prepare_framework_registration,
    registration_observation,
)


class FrameworkRegistrationBoundaryCase(TestCase):
    """独立核对真实框架 API 与同名、未知注册形态。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return RepositoryScanner.scan

    def get_input_data(self):
        def inputs():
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

        for args, in inputs():
            with prepare_framework_registration(*args) as scanner:
                yield ((scanner,),)

    def get_output_data(self):
        yield False, ["external:pydantic.functional_validators.model_validator"]
        yield False, []
        yield False, ["external:pydantic.functional_validators.field_validator"]
        for found in (False, False, False, True, False):
            yield found, []

    def equals(self, expected, actual):
        return expected == registration_observation(actual)
