"""Audit lexical call ownership when a comprehension rebinds builtin spellings."""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase
from scripts.quality_guard import main
from test_support.native_schema_support import audit_workspace, audit_workspace_root


class ComprehensionCallOwnersCase(TestCase):
    """Preserve genuine builtin findings and conservative dynamic-call handling."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """公开 Audit 由 TestUnit 执行；独立 CPython 只验证原输入前提。"""
        return main

    def get_input_data(self):
        with audit_workspace() as root:
            project = root / "project"
            project.mkdir()
            profile = root / "profile"
            profile.mkdir()
            (profile / "profile.json").write_text(
                json.dumps(
                    {
                        "schema": "repository-quality-guard/profile-v1",
                        "name": "lexical-call-owner",
                        "version": "1",
                        "capabilities": ["dynamic-execution-blocker"],
                    }
                ),
                encoding="utf-8",
            )
            (project / "owned.py").write_text(
                """from __future__ import annotations

def known_return(flag):
    [str for str in (1,)]
    if flag:
        return str()
    return 1

def report(flag, replacement):
    [[(str := replacement) for inner in (0,)] for outer in (0,)]
    if flag:
        return str()
    return 1

def serialize_payload(value, replacement):
    [(lambda unused=(repr := replacement): unused) for item in (0,)]
    return repr(value)

def coerce(value, replacement):
    [(bool := replacement) for item in (0,)]
    return bool(value)

def known_bool(value):
    [(lambda: (bool := value)) for item in (0,)]
    return bool(value)

def dynamic_unknown(replacement):
    [(eval := replacement) for item in (0,)]
    return eval("1")

def known_dynamic():
    return eval("1")

def definition_default(eval=eval("1")):
    return eval

def shadowed_default(replacement):
    eval = replacement
    def local(eval=eval("ordinary data")):
        return eval
    return local()

def postponed(value: eval("raise_undefined_name()")):
    return value

def lambda_default():
    return (lambda eval=eval("1"): eval)()

def known_decorator(eval):
    @eval
    def local():
        return 1
    return local()

if __name__ == "__main__":
    assert report(True, lambda: 1) == report(False, lambda: 1) == 1
    assert serialize_payload(7, lambda n: n + 1) == 8
    assert coerce(7, lambda n: n + 1) == 8
    assert known_bool(7) is True and known_return(True) == ""
    assert dynamic_unknown(lambda n: 2) == 2
    assert definition_default() == lambda_default() == known_dynamic() == 1
    assert shadowed_default(str) == "ordinary data"
    assert postponed(7) == 7 and known_decorator(lambda fn: fn) == 1
""",
                encoding="utf-8",
            )
            subprocess.run([sys.executable, str(project / "owned.py")], check=True)
            yield (
                (
                    [
                        "audit",
                        str(project),
                        "--profile",
                        str(profile),
                        "--json-output",
                        str(root / "findings.json"),
                        "--report-output",
                        str(root / "findings.md"),
                    ],
                ),
                {},
            )

    def get_output_data(self):
        yield {
            ("QG045", "known_return", "error"),
            ("QG033", "known_bool", "warning"),
            ("QG056", "dynamic_unknown", "error"),
            ("QG056", "known_dynamic", "error"),
            ("QG190", "owned.known_dynamic", "critical"),
            ("QG190", "owned.<module>", "critical"),
            ("QG190", "owned.lambda_default", "critical"),
        }

    def equals(self, expected, actual):
        if actual not in {0, 3}:
            return False
        report = audit_workspace_root() / "findings.json"
        rows = [
            (row["code"], row["symbol"], row["severity"])
            for row in json.loads(report.read_text(encoding="utf-8"))["scan"][
                "findings"
            ]
            if row["code"] in {"QG033", "QG045", "QG047", "QG056", "QG190"}
        ]
        if not (len(rows) == len(expected) and set(rows) == expected):
            return False
        return True


class ExternalCallOwnersCase(TestCase):
    """Only apply external API policy when the module import owns the call."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        with TemporaryDirectory(prefix="rqg-c03-external-call-owners-") as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            (project / "safety.py").write_text(
                """import subprocess as process
import time as timing

def known_process():
    return process.run(["true"])

async def known_timing():
    return timing.sleep(0)

def shadow_process(process):
    def nested():
        return process.run(["true"])
    return nested()

def shadow_timing(timing):
    async def nested():
        return timing.sleep(0)
    return nested
""",
                encoding="utf-8",
            )
            (project / "network.py").write_text(
                """import httpx as net

def known_network():
    return net.get("https://example.invalid")

def shadow_network(net):
    async def nested():
        return net.get("local")
    return nested
""",
                encoding="utf-8",
            )
            output = root / "findings.json"
            yield (
                (
                    [
                        sys.executable,
                        str(
                            Path(__file__).resolve().parents[1]
                            / "scripts/quality_guard.py"
                        ),
                        "audit",
                        str(project),
                        "--json-output",
                        str(output),
                        "--report-output",
                        str(output.with_suffix(".md")),
                    ],
                ),
                {"capture_output": True, "text": True, "check": False},
            )

    def get_output_data(self):
        yield {
            ("QG053", "known_process", "warning"),
            ("QG054", "known_network", "warning"),
            ("QG055", "known_timing", "warning"),
        }

    def equals(self, expected, actual):
        if actual.returncode not in {0, 3}:
            return False
        output = Path(actual.args[actual.args.index("--json-output") + 1])
        rows = [
            (row["code"], row["symbol"], row["severity"])
            for row in json.loads(output.read_text(encoding="utf-8"))["scan"][
                "findings"
            ]
            if row["code"] in {"QG053", "QG054", "QG055"}
        ]
        if not (len(rows) == len(expected) and set(rows) == expected):
            return False
        return True
