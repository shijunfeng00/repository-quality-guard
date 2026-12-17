"""Immutable, complete per-invocation result ledger."""

from dataclasses import dataclass, asdict
from typing import Any


@dataclass(frozen=True, slots=True)
class SampleResult:
    """One observable invocation, including failed and invalid observations.
    Attributes:
        name: Case and sample identity used in the report.
        status: PASS, FAIL, or INVALID according to invocation and oracle checks.
        detail: Human-readable explanation for a non-passing observation.
    """

    name: str
    status: str
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Return the sample fields as a JSON-compatible mapping.
        Returns:
            The name, status, and detail fields.
        """
        return asdict(self)


@dataclass(frozen=True, slots=True)
class BatchResult:
    """Execution evidence for a batch, retaining every observed sample.
    Attributes:
        samples: Invocation results in execution order.
        invalid: Optional batch-level validation error.
    """

    samples: tuple[SampleResult, ...]
    invalid: str | None = None

    @property
    def passed(self) -> int:
        """Count samples whose status is PASS.
        Returns:
            Number of passing invocation results.
        """
        return sum(sample.status == "PASS" for sample in self.samples)

    @property
    def succeeded(self) -> bool:
        """Report whether the nonempty batch contains only passing samples.
        Returns:
            True when every sample passed and no batch-level invalidity exists.
        """
        return (
            bool(self.samples) and not self.invalid and self.passed == len(self.samples)
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialize batch counts and the complete sample ledger.
        Returns:
            A mapping suitable for JSON encoding.
        """
        return {
            "passed": self.passed,
            "total": len(self.samples),
            "succeeded": self.succeeded,
            "invalid": self.invalid,
            "results": [sample.to_dict() for sample in self.samples],
        }


class TestRunFailure(AssertionError):
    """A failed batch retains the full structured report.
    Attributes:
        report: The batch whose samples did not all pass.
    """

    def __init__(self, report: BatchResult) -> None:
        """Create an assertion error linked to its original batch report.
        Args:
            report: Complete result ledger for the failed or invalid batch.

        Returns:
            None. The instance stores the supplied constructor arguments.
        """
        self.report = report
        super().__init__(f"TestUnit: {report.passed}/{len(report.samples)} PASS")
