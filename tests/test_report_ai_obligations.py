"""真实新增接口的完整答卷与正式 Audit/Verify 正反行为。"""

import subprocess

from rqgtest import CaseConfig, TestCase
from tests.utils.report_ai_inputs import (
    prepare_report_ai_cases, record_verify_observation, report_context,
)


class ReportAIObligationCase(TestCase):
    """普通新增闭环；失效、重复及错误证据拒绝，人工审批及兼容性保持。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        yield from prepare_report_ai_cases()

    def get_output_data(self):
        for verify_code in (0, 3, 3, 3, 3, 3, 3, 3, 3, 5, 5, 1):
            yield (3, verify_code, True, True, True), report_context()

    def equals(self, expected, actual):
        record_verify_observation(actual)
        oracle, (audit_code, business_ok, impact_ok, path, filled) = expected
        return oracle == (
            audit_code, actual.returncode, business_ok, impact_ok,
            path.read_text(encoding="utf-8") == filled,
        )
