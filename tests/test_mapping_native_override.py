"""Public Audit preserves proven custom get and genuine mapping diagnostics."""

from __future__ import annotations
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from rqgtest import CaseConfig, TestCase


class MappingNativeOverrideCase(TestCase):
    """Only a native-proven exact local class may override Mapping.get."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        with TemporaryDirectory(prefix="rqg-mapping-native-") as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            (project / "fake.py").write_text(
                "class Mapping:\n    def get(self): return 42\n"
            )
            (project / "sample.py").write_text(
                "import fake\nfrom typing import Mapping\n"
                "def custom(x: fake.Mapping):\n    return x.get()\n"
                "def builtin(x: dict):\n    return x.get()\n"
                "def typed(x: Mapping):\n    return x.get()\n"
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
        yield [("builtin", 6), ("typed", 8)]

    def equals(self, expected, actual):
        if actual.returncode not in {0, 3}:
            return False
        report = Path(actual.args[actual.args.index("--json-output") + 1])
        findings = json.loads(report.read_text(encoding="utf-8"))["scan"]["findings"]
        return [
            (row["symbol"], row["line"]) for row in findings if row["code"] == "QG003"
        ] == expected
