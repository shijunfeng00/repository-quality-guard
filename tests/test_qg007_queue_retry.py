"""QG007 distinguishes a retried request from silently lost queue submissions."""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase


class QueueRetryAuditCase(TestCase):
    """Run one public audit and require the exact reported failure-path handlers."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """Use the real command through the test executor."""
        return subprocess.run

    def get_input_data(self):
        """Set up authored success, silent exit and changed-request cases."""
        fixture = Path(__file__).parent / "fixtures" / "qg007_queue_retry.py"
        launcher = Path(__file__).resolve().parents[1] / "scripts" / "quality_guard.py"
        with TemporaryDirectory(prefix="rqg-qg007-retry-") as directory:
            root = Path(directory) / "repo"
            root.mkdir()
            (root / "example.py").write_bytes(fixture.read_bytes())
            command = [
                sys.executable,
                str(launcher),
                "audit",
                str(root),
                "--mode",
                "ignore-diff",
                "--report-output",
                str(root.parent / "audit.md"),
                "--json-output",
                str(root.parent / "audit.json"),
            ]
            yield (command,), {"capture_output": True, "text": True, "timeout": 90}

    def get_output_data(self):
        """Keep silent exits and a replaced request, without flagging true retry."""
        yield {"drop", "wait_then_exit", "replace_request", "foreign_full"}

    def equals(self, expected, actual):
        """Assert observed QG007 symbols using the public JSON scan."""
        output = Path(actual.args[-1])
        if actual.returncode not in {0, 3} or not output.is_file():
            return False
        findings = json.loads(output.read_text())["scan"]["findings"]
        return {row["symbol"] for row in findings if row["code"] == "QG007"} == expected
