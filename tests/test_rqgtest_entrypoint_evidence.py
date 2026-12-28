"""Compare published Audit entrypoint evidence across configured test roots."""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase


class TestEntrypointSourceEvidenceCase(TestCase):
    """Retain the static owner of returned callables without adding gate findings."""

    def __init__(self):
        """Run the isolated Audit in the coordinator process."""
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """Use the public Audit command as the observed production behavior."""
        return subprocess.run

    def get_input_data(self):
        """Write two equivalent Python projects with different configured test roots."""
        case_body = """

class SourceCase(TestCase):
    def get_enterpoint(self):
        return {expression}

    def get_input_data(self):
        return ((3,),)

    def get_output_data(self):
        return 4

    def equals(self, expected, actual):
        return expected == actual
"""
        launcher = Path(__file__).resolve().parents[1] / "scripts" / "quality_guard.py"
        for name in ("tests", "validation"):
            with TemporaryDirectory(prefix="rqg-test-entry-origin-") as directory:
                scratch = Path(directory)
                root = scratch / "project"
                tests = root / name
                tests.mkdir(parents=True)
                (root / "pyproject.toml").write_text(
                    f'[tool.repo_quality_guard]\ntest_roots = ["{name}"]\n',
                    encoding="utf-8",
                )
                (root / "service.py").write_text(
                    '"""Production example."""\n\ndef compute(value):\n'
                    '    """Return the example successor."""\n    return value + 1\n',
                    encoding="utf-8",
                )
                (tests / "targets.py").write_text(
                    '"""Local test utility."""\n\ndef helper(value):\n'
                    '    """Return a fixture value."""\n    return value + 1\n',
                    encoding="utf-8",
                )
                (tests / "relay.py").write_text(
                    'from service import compute as forwarded\n\n__all__ = ["forwarded"]\n',
                    encoding="utf-8",
                )
                for file, declaration, expression in (
                    ("direct", f"from {name}.targets import helper", "helper"),
                    ("production", "from service import compute", "compute"),
                    ("reexport", f"from {name}.relay import forwarded", "forwarded"),
                    ("unknown", "from operator import itemgetter", "itemgetter(0)"),
                ):
                    (tests / f"test_{file}.py").write_text(
                        "from rqgtest import TestCase\n"
                        + declaration
                        + "\n"
                        + case_body.format(expression=expression),
                        encoding="utf-8",
                    )
                command = [
                    sys.executable,
                    str(launcher),
                    "audit",
                    str(root),
                    "--mode",
                    "ignore-diff",
                    "--report-output",
                    str(scratch / "audit.md"),
                    "--json-output",
                    str(scratch / "audit.json"),
                ]
                yield (command,), {"capture_output": True, "text": True, "timeout": 90}

    def get_output_data(self):
        """Declare owner paths and the existing uncertainty outcome independently."""
        for name in ("tests", "validation"):
            yield {
                "test_direct.py": ("TEST_SOURCE", f"{name}/targets.py"),
                "test_production.py": ("OUTSIDE_TEST_SOURCE", "service.py"),
                "test_reexport.py": ("OUTSIDE_TEST_SOURCE", "service.py"),
                "test_unknown.py": ("UNKNOWN", None),
            }

    def equals(self, expected, actual):
        """Check origin evidence and ensure it does not create a QG245 finding."""
        if actual.returncode not in {0, 3}:
            return False
        scan = json.loads(Path(actual.args[-1]).read_text(encoding="utf-8"))["scan"]
        entries = {
            Path(row["path"]).name: (
                row["status"],
                row["definition"]["path"] if "definition" in row else None,
            )
            for row in scan["test_summary"]["entrypoints"]
        }
        codes = {row["code"] for row in scan["test_findings"]}
        return entries == expected and "QG241" in codes and "QG245" not in codes
