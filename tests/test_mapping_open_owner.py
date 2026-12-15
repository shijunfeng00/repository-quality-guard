"""Exercise mapping owner uncertainty through the public audit."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase


class MappingOpenOwnerCase(TestCase):
    """An unresolved ancestor can own get even when another base is dict."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """Use the public audit launcher as the tested operation."""
        return subprocess.run

    def get_input_data(self):
        """Supply a real override and a known inherited method side by side."""
        with TemporaryDirectory(prefix="rqg-mapping-open-owner-") as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            (project / "foreign.py").write_text(
                "class Foreign:\n    def get(self):\n        return 1\n",
                encoding="utf-8",
            )
            (project / "sample.py").write_text(
                """from foreign import Foreign

class Mixed(Foreign, dict):
    pass

class Known(dict):
    pass

def mixed(value: Mixed):
    return value.get()

def known(value: Known):
    return value.get()
""",
                encoding="utf-8",
            )
            command = [
                sys.executable,
                str(Path(__file__).resolve().parents[1] / "scripts/quality_guard.py"),
                "audit",
                str(project),
                "--json-output",
                str(root / "audit.json"),
                "--report-output",
                str(root / "audit.md"),
            ]
            yield ((command,), {"capture_output": True, "text": True, "check": False})

    def get_output_data(self):
        """A missing key is proven only for the known Mapping method."""
        yield [("QG003", "known", "sample.py", 13)]

    def equals(self, expected, actual):
        """Check complete Finding identities for both functions."""
        if actual.returncode not in {0, 3}:
            return False
        report = Path(actual.args[actual.args.index("--json-output") + 1])
        findings = json.loads(report.read_text(encoding="utf-8"))["scan"]["findings"]
        return [
            (row["code"], row["symbol"], row["path"], row["line"])
            for row in findings
            if row["code"] in {"QG003", "QG004"}
        ] == expected
