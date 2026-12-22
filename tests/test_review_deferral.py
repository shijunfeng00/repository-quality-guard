"""Verify-only semantic deferrals stay bound to their approval and eligibility."""

from rqgtest import CaseConfig, TestCase
from test_support.review_deferral_cases import (
    check_review_deferral_identity,
    check_review_deferral_scope,
)


class ReviewDeferralIdentityCase(TestCase):
    """Accept the approved snapshot and reject stale, duplicate or local inputs."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return check_review_deferral_identity

    def get_input_data(self):
        for scenario in (
            "matched",
            "wrong-commit",
            "wrong-report",
            "dirty-source",
            "inside-source",
            "duplicate-items",
        ):
            yield (scenario,), {}

    def get_output_data(self):
        yield True
        for _ in range(5):
            yield False

    def equals(self, expected, actual):
        return expected == actual


class ReviewDeferralScopeCase(TestCase):
    """Only a pending low-confidence advisory item can be deferred."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return check_review_deferral_scope

    def get_input_data(self):
        for scenario in (
            "low-info",
            "no-approval",
            "medium",
            "warning",
            "absolute",
            "already-blocked",
            "unknown-id",
        ):
            yield (scenario,), {}

    def get_output_data(self):
        yield True, "REVIEW_REQUIRED"
        for _ in range(4):
            yield False, "PASS"
        yield False, "REJECT"
        yield False, "PASS"

    def equals(self, expected, actual):
        return expected == actual
