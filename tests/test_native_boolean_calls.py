"""Observe native bool identity and its exact formal on the public Audit report."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase


class NativeBooleanCallCase(TestCase):
    """Only the exact builtin call on the incoming argument is certified."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """Run Audit through its production command line."""
        return subprocess.run

    def get_input_data(self):
        """Contrast exact, rebound, legacy and shadowed inputs in one snapshot."""
        with TemporaryDirectory(prefix="rqg-native-bool-") as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            (project / "sample.py").write_text(
                """import builtins as native

def explicit(value):
    return native.bool(value)

def rebound(value):
    value = 0
    return native.bool(value)

def implicit(value):
    return bool(value)

def shadowed(value, bool):
    return bool(value)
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
        """A proved native receipt supplements the existing explicit Finding."""
        yield {"explicit": "value", "implicit": None, "rebound": None}

    def equals(self, expected, actual):
        """Check the original Finding identities and the witnessed operand."""
        if actual.returncode not in {0, 3}:
            return False
        report = Path(actual.args[actual.args.index("--json-output") + 1])
        source = report.parent / "project" / "sample.py"
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        findings = json.loads(report.read_text(encoding="utf-8"))["scan"]["findings"]
        witnesses = {}
        for item in findings:
            if item["code"] != "QG033":
                continue
            row = item["evidence"].get("native_boolean_call")
            if row is not None and (
                row["source_sha256"] != digest
                or row["actual"]["value_id"] not in row["formal"]["exact_read_values"]
            ):
                return False
            witnesses[item["symbol"]] = (
                row["formal"]["name"] if row is not None else None
            )
        return witnesses == expected
