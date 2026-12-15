"""Check which exception-path calls trigger QG130 through real Audit."""

from pathlib import Path
import json
import subprocess
import sys
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase


class FailureHistoryPollutionEvidenceCase(TestCase):
    """Suppress the inert call while retaining possible writes."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """Use the release Audit launcher."""
        return subprocess.run

    def get_input_data(self):
        """Create bounded read, write, mixed, open and rebound calls."""
        with TemporaryDirectory(prefix="rqg-history-") as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            (project / "pyproject.toml").write_text(
                '[tool.repo_quality_guard]\nhistory_markers = ["history"]\n',
                encoding="utf-8",
            )
            (project / "sample.py").write_text(
                """history = []

def write_history():
    return ("previous",)

def read_history():
    history.append("failure")
    return ("previous",)

def inert_history(value):
    return ("previous",)

def writer_history(value):
    history.append(value)
    return None

def trigger():
    history.append("argument")
    return 42

def readonly_args():
    try:
        raise RuntimeError("failed")
    except RuntimeError:
        return inert_history(42)

def readonly_keyword():
    try:
        raise RuntimeError("failed")
    except RuntimeError:
        return inert_history(value=(1, 2))

def starred_args(args):
    try:
        raise RuntimeError("failed")
    except RuntimeError:
        return inert_history(*args)

def write_args():
    try:
        raise RuntimeError("failed")
    except RuntimeError:
        return writer_history(42)

def effectful_arg():
    try:
        raise RuntimeError("failed")
    except RuntimeError:
        return inert_history(trigger())

def raises_arg():
    try:
        raise RuntimeError("failed")
    except RuntimeError:
        return inert_history(1 / 0)

def readonly():
    try:
        raise RuntimeError("failed")
    except RuntimeError:
        return write_history()

def write():
    try:
        raise RuntimeError("failed")
    except RuntimeError:
        return read_history()

def mixed():
    try:
        raise RuntimeError("failed")
    except RuntimeError:
        write_history()
        read_history()

def open_target(history_callback):
    try:
        raise RuntimeError("failed")
    except RuntimeError:
        history_callback()

def rebound():
    write_history = read_history
    try:
        raise RuntimeError("failed")
    except RuntimeError:
        write_history()
""",
                encoding="utf-8",
            )
            script = Path(__file__).resolve().parents[1] / "scripts/quality_guard.py"
            command = [
                sys.executable,
                str(script),
                "audit",
                str(project),
                "--json-output",
                str(root / "audit.json"),
                "--report-output",
                str(root / "audit.md"),
            ]
            yield ((command,), {"capture_output": True, "text": True, "check": False})

    def get_output_data(self):
        """Expect an error for actual writes and for the open target."""
        yield [
            ("starred_args", "return inert_history(*args)", "error", "high"),
            ("write_args", "return writer_history(42)", "error", "high"),
            ("effectful_arg", "return inert_history(trigger())", "error", "high"),
            ("raises_arg", "return inert_history(1 / 0)", "error", "high"),
            ("write", "return read_history()", "error", "high"),
            ("mixed", "read_history()", "error", "high"),
            ("open_target", "history_callback()", "error", "high"),
            ("rebound", "write_history()", "error", "high"),
        ]

    def equals(self, expected, actual):
        """Compare the surviving Findings and the source each one points to."""
        if actual.returncode not in {0, 3}:
            return False
        report = Path(actual.args[actual.args.index("--json-output") + 1])
        lines = (
            (report.parent / "project" / "sample.py")
            .read_text(encoding="utf-8")
            .splitlines()
        )
        findings = json.loads(report.read_text(encoding="utf-8"))["scan"]["findings"]
        return [
            (
                row["symbol"],
                lines[row["line"] - 1].strip(),
                row["severity"],
                row["confidence"],
            )
            for row in findings
            if row["code"] == "QG130"
        ] == expected


class FailureHistoryFormalReadCase(TestCase):
    """A native-complete formal read leaves the real History write visible."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        with TemporaryDirectory(prefix="rqg-history-formal-read-") as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            (project / "pyproject.toml").write_text(
                '[tool.repo_quality_guard]\nhistory_markers = ["history"]\n',
                encoding="utf-8",
            )
            (project / "sample.py").write_text(
                "history = []\n\n"
                "def read_history(token):\n    return token\n\n"
                "def write_history(token):\n    history.append(token)\n\n"
                "def readonly_failure():\n"
                "    try:\n        raise ValueError()\n"
                "    except ValueError:\n        return read_history('retained')\n\n"
                "def real_write_failure():\n"
                "    try:\n        raise ValueError()\n"
                "    except ValueError:\n        write_history('retained')\n",
                encoding="utf-8",
            )
            launcher = Path(__file__).resolve().parents[1] / "scripts/quality_guard.py"
            yield (
                (
                    [
                        sys.executable, str(launcher), "audit", str(project),
                        "--json-output", str(root / "audit.json"),
                        "--report-output", str(root / "audit.md"),
                    ],
                ),
                {"capture_output": True, "text": True, "check": False},
            )

    def get_output_data(self):
        yield ["real_write_failure"]

    def equals(self, expected, actual):
        if actual.returncode not in {0, 3}:
            return False
        report = Path(actual.args[actual.args.index("--json-output") + 1])
        findings = json.loads(report.read_text(encoding="utf-8"))["scan"]["findings"]
        return [row["symbol"] for row in findings if row["code"] == "QG130"] == expected
