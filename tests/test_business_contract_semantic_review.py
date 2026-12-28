"""公开报告中的业务合同裁决、基线与当前快照证据绑定需求。"""

from dataclasses import replace
import re

from rqgtest import CaseConfig, TestCase

from runtime.src.compact_report import render_compact_report, validate_compact_report
from runtime.src.semantic_review import semantic_review_key
from tests.utils.business_contract_review_inputs import (
    SEM_PENDING,
    business_findings,
    rendering_inputs,
    validation_inputs,
)


class BusinessContractSemanticReviewCase(TestCase):
    """Verify requires a current answer and rejects a mismatched evidence token."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return validate_compact_report

    def get_input_data(self):
        yield from validation_inputs()

    def get_output_data(self):
        for _ in range(4):
            yield "pending"
            yield "filled"
            yield "wrong"

    def equals(self, expected, actual):
        issues = [
            issue
            for issue in actual.issues
            if re.search(r"SEM-[0-9a-f]{10}|SEM 裁决表", issue)
        ]
        if expected == "wrong":
            return any("证据绑定" in issue for issue in issues)
        return bool(issues) == (expected == "pending")


class BusinessContractBaselineReviewCase(TestCase):
    """Renderers require new business evidence even when a baseline exists."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return render_compact_report

    def get_input_data(self):
        yield from rendering_inputs()

    def get_output_data(self):
        for _ in range(4):
            yield False
            yield True

    def equals(self, expected, actual):
        return bool(re.search(SEM_PENDING, actual, re.M)) == expected


class BusinessContractPositionReviewCase(TestCase):
    """A semantic obligation's identity does not depend on line offsets."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return semantic_review_key

    def get_input_data(self):
        for finding, _ in business_findings():
            yield (finding,), {}
            yield (replace(finding, line=19),), {}

    def get_output_data(self):
        for _ in range(4):
            observed = []
            yield observed, False
            yield observed, True

    def equals(self, expected, actual):
        observed, moved = expected
        if moved:
            return observed == [actual]
        observed.append(actual)
        return bool(actual)
