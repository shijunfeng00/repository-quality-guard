"""完整报告当前机器证据与裁决绑定；不把人工文本伪装为业务证明。"""

from rqgtest import CaseConfig, TestCase
from runtime.src.compact_report import validate_compact_report
from tests.utils.report_obligation_inputs import prepare_review_obligations, review_context


class ReviewObligationBindingCase(TestCase):
    """正确引用保留，错误引用被拒，变更证据后旧答卷失效。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return validate_compact_report

    def get_input_data(self):
        yield from prepare_review_obligations()

    def get_output_data(self):
        for expected in ((False, False, True), (True, False, True), (True, True, True)):
            yield expected, review_context()

    def equals(self, expected, actual):
        oracle, (item, refreshed, text) = expected
        observed = (
            any(item in issue and "证据绑定" in issue for issue in actual.issues),
            f"| {item} | PENDING |" in refreshed,
            "核实实际字段合同" in text and "调用方是否允许省略" in text,
        )
        return oracle == observed
