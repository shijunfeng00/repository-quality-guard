"""Verify deferrals bind approval identity and semantic eligibility."""

from rqgtest import CaseConfig, Outcome, TestCase
from runtime.src.compact_report import validate_compact_report
from runtime.src.review_deferral import load_review_deferral
from tests.utils.review_deferral_inputs import (
    review_deferral_identity_input,
    review_deferral_scope_input,
)


class ReviewDeferralIdentityCase(TestCase):
    """The exact approved snapshot returns the fixed identifier."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return load_review_deferral

    def get_input_data(self):
        with review_deferral_identity_input("matched") as arguments:
            yield arguments

    def get_output_data(self):
        yield frozenset({"SEM-1234567890"})

    def equals(self, expected, actual):
        return expected == actual


class ReviewDeferralIdentityRejectionCase(TestCase):
    """Stale, dirty, local and duplicate approvals are rejected."""

    def __init__(self):
        super().__init__(type=Outcome.EXCEPTION, config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return load_review_deferral

    def get_input_data(self):
        for scenario in ("wrong-commit", "wrong-report", "dirty-source", "inside-source", "duplicate-items"):
            with review_deferral_identity_input(scenario) as arguments:
                yield arguments

    def get_output_data(self):
        for _ in range(5):
            yield ValueError

    def equals(self, expected, actual):
        return isinstance(actual, expected)


class ReviewDeferralScopeCase(TestCase):
    """Only a pending low-confidence advisory item can be deferred."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return validate_compact_report

    def get_input_data(self):
        for scenario in ("low-info", "no-approval", "medium", "warning", "absolute", "already-blocked", "unknown-id"):
            with review_deferral_scope_input(scenario) as arguments:
                yield arguments

    def get_output_data(self):
        yield True, "REVIEW_REQUIRED"
        for _ in range(4):
            yield False, "PASS"
        yield False, "REJECT"
        yield False, "PASS"

    def equals(self, expected, actual):
        semantic_start = next(end for name, end in actual.sections if name == "ADD")
        semantic_end = next(end for name, end in actual.sections if name == "SEM")
        return expected == (semantic_start == semantic_end, actual.semantic_status)
