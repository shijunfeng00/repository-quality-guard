"""Use lexical builtin identities through the public audit workflow."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

from rqgtest import CaseConfig, TestCase


class BuiltinCallBindingCase(TestCase):
    """Report known incompatible returns and keep shadowed calls unknown."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """Launch the real public audit CLI through the normal process boundary."""
        return subprocess.run

    def get_input_data(self):
        """Use independent functions with builtin and shadowed call identities."""
        with tempfile.TemporaryDirectory(prefix="rqg-return-constructor-") as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            (project / "sample.py").write_text(
                """import builtins as native

def shadowed(flag, str):
    if flag:
        return str()
    return 1

def implicit(flag):
    if flag:
        return str()
    return 1

def explicit(flag):
    if flag:
        return native.str()
    return 1

def conditional(flag, select, str):
    if flag:
        return "text" if select else str()
    return 1

def implicit_bool(value):
    return bool(value)

def shadowed_bool(value, bool):
    return bool(value)

def explicit_bool(value):
    return native.bool(value)

def captured_bool(value, input_data):
    match input_data:
        case {"predicate": bool}:
            return bool(value)

def captured_return(flag, input_data):
    match input_data:
        case {"converter": str} if flag:
            return str()
    return 1

def serialize_builtin(value):
    return native.repr(value)

def serialize_shadowed(value, repr):
    return repr(value)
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
        """Only the actual builtin conversions conflict with the integer return."""
        yield {
            ("QG045", "implicit", "error"),
            ("QG045", "explicit", "error"),
            ("QG033", "implicit_bool", "warning"),
            ("QG033", "explicit_bool", "warning"),
            ("QG047", "serialize_builtin", "warning"),
        }

    def equals(self, expected, actual):
        """Compare exact finding identities and reject duplicates."""
        if actual.returncode not in {0, 3}:
            return False
        report = Path(actual.args[actual.args.index("--json-output") + 1])
        published = json.loads(report.read_text(encoding="utf-8"))
        if published["schema"] != "repository-quality-guard/scan-report-v1":
            return False
        findings = [
            (finding["code"], finding["symbol"], finding["severity"])
            for finding in published["scan"]["findings"]
            if finding["code"] in {"QG033", "QG045", "QG047"}
        ]
        return len(findings) == len(expected) and set(findings) == expected
