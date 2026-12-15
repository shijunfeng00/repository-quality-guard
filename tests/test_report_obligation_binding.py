"""完整报告当前机器证据与裁决绑定；不把人工文本伪装为业务证明。"""

from rqgtest import CaseConfig, TestCase
from test_support.report_obligation_inputs import check_review_obligation


class ReviewObligationBindingCase(TestCase):
    """正确引用保留，错误引用被拒，变更证据后旧答卷失效。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return check_review_obligation

    def get_input_data(self):
        for scenario in ("correct", "wrong", "stale"):
            yield ((scenario,), {})

    def get_output_data(self):
        yield False, False, True
        yield True, False, True
        yield True, True, True

    def equals(self, expected, actual):
        return expected == actual
