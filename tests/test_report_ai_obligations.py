"""真实新增接口的完整答卷与正式 Audit/Verify 正反行为。"""

from rqgtest import CaseConfig, TestCase
from test_support.report_ai_inputs import check_report_ai_case


class ReportAIObligationCase(TestCase):
    """普通新增闭环；失效、重复及错误证据拒绝，人工审批及兼容性保持。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return check_report_ai_case

    def get_input_data(self):
        for scenario in (
            "valid",
            "missing",
            "duplicate",
            "wrong-symbol",
            "wrong-binding",
            "blocking",
            "stale",
            "duplicate-auto",
            "wrong-static",
            "compatibility",
            "profile-review",
            "profile-blocker",
        ):
            yield ((scenario,), {})

    def get_output_data(self):
        for verify_code in (0, 3, 3, 3, 3, 3, 3, 3, 3, 5, 5, 1):
            yield 3, verify_code, True, True, True

    def equals(self, expected, actual):
        return expected == actual
