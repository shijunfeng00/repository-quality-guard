"""Public Audit: bool argument identity follows proven source-bound flow."""

from __future__ import annotations
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from rqgtest import CaseConfig, TestCase


class BooleanFormalFlowCase(TestCase):
    """Distinguish direct, rebound, aliased and shadowed calls."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        with TemporaryDirectory(prefix="rqg-bool-formal-") as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            (project / "sample.py").write_text(
                "def direct(value):\n    return bool(value)\n\n"
                "def rebound(value):\n    value = 'False'\n    return bool(value)\n\n"
                "def alias(value):\n    forwarded = value\n    return bool(forwarded)\n\n"
                "def shadow(value, bool):\n    return bool(value)\n\n"
                "def conditional(value, flag):\n    if flag: value = 'False'\n    return bool(value)\n\n"
                "def mixed_alias(value, flag):\n    alias = value\n    if flag: alias = 'False'\n    return bool(alias)\n\n"
                "def overwritten_alias(value):\n    alias = value\n    alias = 'False'\n    return bool(alias)\n\n"
                "def const_zero(value):\n    value = 0\n    return bool(value)\n\n"
                "def const_one(value):\n    value = 1\n    return bool(value)\n\n"
                "def maybe_zero(value, flag):\n    if flag: value = 0\n    return bool(value)\n"
            )
            cmd = [
                sys.executable,
                str(Path(__file__).resolve().parents[1] / "scripts/quality_guard.py"),
                "audit",
                str(project),
                "--json-output",
                str(root / "audit.json"),
                "--report-output",
                str(root / "audit.md"),
            ]
            yield ((cmd,), {"capture_output": True, "text": True, "check": False})
            unavailable = os.environ.copy()
            unavailable["RQG_GRAPH_CLI"] = "/missing-rqg-graph-for-test"
            yield (
                (cmd,),
                {
                    "capture_output": True,
                    "text": True,
                    "check": False,
                    "env": unavailable,
                },
            )

    def get_output_data(self):
        yield (
            [
                "direct",
                "rebound",
                "alias",
                "conditional",
                "const_zero",
                "const_one",
                "maybe_zero",
            ],
            True,
        )
        yield (
            [
                "direct",
                "rebound",
                "conditional",
                "const_zero",
                "const_one",
                "maybe_zero",
            ],
            False,
        )

    def equals(self, expected, actual):
        if actual.returncode not in {0, 3}:
            return False
        report = Path(actual.args[actual.args.index("--json-output") + 1])
        findings = json.loads(report.read_text(encoding="utf-8"))["scan"]["findings"]
        rows = {row["symbol"]: row for row in findings if row["code"] == "QG033"}
        names, proved = expected
        if list(rows) != names:
            return False
        for name, result in (("const_zero", "False"), ("const_one", "True")):
            row = rows[name]
            if "native_boolean_call" in row["evidence"]:
                return False
            if proved and (
                "恒为 " + result not in row["message"]
                or result not in row["suggestion"]
            ):
                return False
            if not proved and "恒为" in row["message"]:
                return False
        return "恒为" not in rows["maybe_zero"]["message"]
