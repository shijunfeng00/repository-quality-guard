"""Audit executable tests and production sources, while treating samples as data."""

import json
from pathlib import Path
from test_support.native_schema_support import audit_workspace, audit_workspace_root

from rqgtest import CaseConfig, TestCase
from scripts.quality_guard import main


class AuditInputBoundaryCase(TestCase):
    """The public audit must isolate inert input without disabling source checks."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """Run the installed command implementation."""
        return main

    def get_input_data(self):
        """Use the same unused import and version in samples and executable code."""
        with audit_workspace() as folder:
            root = Path(folder) / "project"
            report = Path(folder) / "audit.json"
            for path in (
                "fixtures/in.py",
                "pkg/fixture/in.py",
                "pkg/tests/cases/in.py",
                "tests/fixtures/sub/in.py",
                "tests/test_real.py",
                "src/cases/live.py",
                "src/fixture_handler.py",
                "src/live.py",
            ):
                file = root / path
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text("import sys\nTOKEN = 'v2.8-rc3'\n")
            (root / "tests/cases").mkdir()
            (root / "tests/cases/invalid.py").write_text("def invalid(:\n")
            (root / "requirements.txt").write_text("example==2.3.4\n")
            (root / "uv.lock").write_text('version = "2.3.4"\n')
            yield (
                (
                    [
                        "audit",
                        str(root),
                        "--mode",
                        "ignore-diff",
                        "--json-output",
                        str(report),
                    ],
                ),
                {},
            )

    def get_output_data(self):
        """Expect only ordinary source and executable test diagnostics."""
        yield {
            "tests/test_real.py",
            "src/cases/live.py",
            "src/fixture_handler.py",
            "src/live.py",
        }

    def equals(self, expected, actual):
        """Check both report partitions and keep non-fixture controls live."""
        if actual not in (0, 3):
            return False
        scan = json.loads((audit_workspace_root() / "audit.json").read_text())["scan"]
        rows = scan["findings"] + scan["test_findings"]
        paths = {row["path"] for row in rows}
        return (
            {row["path"] for row in rows if row["code"] == "RUF:F401"} == expected
            and {row["path"] for row in rows if row["code"] == "QG205"} == expected
            and not (paths - expected - {"."})
        )
