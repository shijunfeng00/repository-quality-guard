"""Public Audit distinguishes reuse and callable transfer from one-shot calls."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase
from scripts.quality_guard import main
from test_support.helper_usage_source import helper_usage_source


class HelperUsageBoundaryCase(TestCase):
    """Exercise QG001, QG013 and QG168 through the same call owners."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return main

    def get_input_data(self):

        for use in ("once", "repeated", "callback"):
            with TemporaryDirectory(prefix="rqg-helper-usage-") as directory:
                root = Path(directory)
                (root / "sample.py").write_text(
                    helper_usage_source(use), encoding="utf-8"
                )
                for args in (
                    ("init", "-q"),
                    ("add", "sample.py"),
                    (
                        "-c",
                        "user.name=RQG Fixture",
                        "-c",
                        "user.email=rqg-fixture@example.invalid",
                        "-c",
                        "commit.gpgsign=false",
                        "commit",
                        "-qm",
                        "helper usage fixture",
                    ),
                ):
                    subprocess.run(
                        ("git", *args), cwd=root, check=True, capture_output=True
                    )
                previous_report = os.environ.get("RQG_ACTIVE_BEHAVIOR_REPORT")
                os.environ["RQG_ACTIVE_BEHAVIOR_REPORT"] = str(root / "audit.json")
                try:
                    yield (
                        (
                            [
                                "audit",
                                str(root),
                                "--diff-base",
                                "HEAD",
                                "--json-output",
                                str(root / "audit.json"),
                                "--report-output",
                                str(root / "audit.md"),
                            ],
                        ),
                        {},
                    )
                finally:
                    if previous_report is None:
                        del os.environ["RQG_ACTIVE_BEHAVIOR_REPORT"]
                    else:
                        os.environ["RQG_ACTIVE_BEHAVIOR_REPORT"] = previous_report

    def get_output_data(self):
        yield True
        yield False
        yield False

    def equals(self, expected, actual):
        if actual not in {0, 3}:
            return False
        report = Path(os.environ["RQG_ACTIVE_BEHAVIOR_REPORT"])
        findings = json.loads(report.read_text(encoding="utf-8"))["scan"]["findings"]
        verdicts = {
            (finding["code"], finding["symbol"]): finding["evidence"]
            for finding in findings
        }
        helper = verdicts.get(("QG001", "sample._leaf"))
        owner = verdicts.get(("QG013", "sample.Worker"))
        chain = verdicts.get(("QG168", "sample._root"))
        if not expected:
            return helper is None and owner is None and chain is None
        return (
            helper is not None
            and helper["calls"] == 1
            and helper["references"] == 0
            and owner is not None
            and owner["ephemeral_helpers"] == 5
            and chain is not None
            and chain["chain"]
            == ["sample.entry", "sample._root", "sample._middle", "sample._leaf"]
        )
