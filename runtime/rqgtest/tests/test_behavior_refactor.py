"""Real four-method Cases distinguish behavior changes and equivalent refactors."""

from rqgtest import TestCase, TestUnit
from tests.fixtures.arithmetic import public_add, public_add_broken, public_add_refactored


class CorrectAdd(TestCase):
    """Exercise the original public behavior."""

    def get_enterpoint(self):
        """Return the public production callable."""
        return public_add

    def get_input_data(self):
        """Provide actual input."""
        return ((3, -5), {})

    def get_output_data(self):
        """Return the independent expected value."""
        return -2

    def equals(self, expected, actual):
        """Compare only the observable result."""
        return expected == actual


class BrokenAdd(TestCase):
    """Exercise an intentionally incorrect public result."""

    def get_enterpoint(self):
        """Return the incorrect production callable."""
        return public_add_broken

    def get_input_data(self):
        """Provide actual input."""
        return ((3, -5), {})

    def get_output_data(self):
        """Return the independent expected value."""
        return -2

    def equals(self, expected, actual):
        """Compare only the observable result."""
        return expected == actual


class RefactoredAdd(TestCase):
    """Exercise a behavior-preserving public implementation."""

    def get_enterpoint(self):
        """Return the refactored production callable."""
        return public_add_refactored

    def get_input_data(self):
        """Provide actual input."""
        return ((3, -5), {})

    def get_output_data(self):
        """Return the independent expected value."""
        return -2

    def equals(self, expected, actual):
        """Compare only the observable result."""
        return expected == actual


def test_behavior_regression_and_equivalent_refactor():
    """Reject a changed public outcome and accept an equivalent implementation."""
    for case, expected_status in (
        (CorrectAdd(), "PASS"),
        (BrokenAdd(), "FAIL"),
        (RefactoredAdd(), "PASS"),
    ):
        results = TestUnit.run(case, type(case).__name__)
        assert [item.status for item in results] == [expected_status]
