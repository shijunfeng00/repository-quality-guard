"""Coverage reporting distinguishes absent evidence from an observed empty set."""

from pathlib import Path

from rqgtest import CaseConfig, TestCase

from runtime.src.compact_report import render_compact_report
from runtime.src.model import ScanReport


class GateCoverageAbsenceCase(TestCase):
    """Real report rendering preserves the different provider coverage states."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return render_compact_report

    def get_input_data(self):
        root = Path.cwd()
        absent = ScanReport(
            root=root, files_scanned=0, findings=[], definitions=0, git_repository=False
        )
        empty = ScanReport(
            root=root, files_scanned=0, findings=[], definitions=0, git_repository=False,
            multilang_summary={
                "files": {},
                "findings": 0,
                "language_coverage": [],
                "language_coverage_verdict": "REVIEW_REQUIRED",
            },
        )
        observed = ScanReport(
            root=root, files_scanned=1, findings=[], definitions=0, git_repository=False,
            multilang_summary={
                "files": {"python": 1},
                "findings": 0,
                "language_coverage": [{
                    "language": "python",
                    "production_files": 1,
                    "test_files": 0,
                    "provider": "python-ast",
                    "status": "AST_OBSERVED",
                }],
                "language_coverage_verdict": "OBSERVED",
            },
        )
        yield (absent,), {"revision": ""}
        yield (empty,), {"revision": ""}
        yield (observed,), {"revision": ""}

    def get_output_data(self):
        yield "| — | — | — | — | NOT_MEASURED |", "NO_SUPPORTED_SOURCE_OBSERVED"
        yield "| — | 0 | 0 | — | NO_SUPPORTED_SOURCE_OBSERVED |", "NOT_MEASURED |"
        yield "| `python` | 1 | 0 | `python-ast` | `AST_OBSERVED` |", "NO_SUPPORTED_SOURCE_OBSERVED"

    def equals(self, expected, actual):
        required, forbidden = expected
        return (
            required in actual
            and forbidden not in actual
            and "tool_status: ACCEPT" in actual
            and "final_status: PENDING_VERIFY" in actual
        )
