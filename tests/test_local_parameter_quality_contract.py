"""公开 Audit 的闭合缺省值与实际非空分支分别审判。"""

import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase

from test_support.audit_case_inputs import (
    local_parameter_quality_contract_inputs as quality_oracles,
)


class LocalParameterQualityContractCase(TestCase):
    """经标准公开 Audit 输入检查原始真实业务及独立合法控制。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        root = Path(__file__).resolve().parents[1]
        for _, relative, raw, _ in quality_oracles():
            with TemporaryDirectory(prefix="rqg-parameter-quality-") as directory:
                work = Path(directory)
                project = work / "project"
                source = project / relative
                source.parent.mkdir(parents=True, exist_ok=True)
                source.write_bytes(raw)
                yield (
                    (
                        [
                            sys.executable,
                            str(root / "scripts/quality_guard.py"),
                            "audit",
                            str(project),
                            "--json-output",
                            str(work / "audit.json"),
                            "--report-output",
                            str(work / "audit.md"),
                        ],
                    ),
                    {
                        "env": dict(
                            os.environ, REPO_QUALITY_GUARD_CACHE_DIR=str(work / "cache")
                        ),
                        "capture_output": True,
                        "text": True,
                        "check": False,
                    },
                )

    def get_output_data(self):
        for _, _, _, expected in quality_oracles():
            yield expected

    def equals(self, expected, actual):
        def compare_quality_report(document, expected):
            """依据真实公开报告核对不同命题及完整来源，不将 UNKNOWN 判成通过。"""
            rows = [
                row for row in document["scan"]["findings"] if row["code"] == "QG247"
            ]
            for symbol, expected_rows in expected.items():
                relevant = [row for row in rows if row["symbol"] == symbol]
                if {
                    (
                        row["evidence"]["parameter"],
                        row["evidence"]["semantic_review_kind"],
                    )
                    for row in relevant
                } != expected_rows or len(relevant) != len(expected_rows):
                    return False
                for row in relevant:
                    evidence = row["evidence"]
                    if (
                        not evidence["semantic_review_required"]
                        or evidence["quality_claim"] != "UNRESOLVED"
                        or not evidence["source_sha256"]
                        or not evidence["binding_owner"]
                    ):
                        return False
                    if evidence["semantic_review_kind"] == "unused_default" and (
                        evidence["omitted_calls"]
                        or evidence["status"] != "UNSELECTED_DEFAULT"
                    ):
                        return False
                    if (
                        evidence["semantic_review_kind"] == "unreachable_none_guard"
                        and evidence["argument_none_domain"] != "NON_NONE"
                    ):
                        return False
            return True

        if actual.returncode not in {0, 3}:
            return False
        path = Path(actual.args[actual.args.index("--json-output") + 1])
        return compare_quality_report(json.loads(path.read_text()), expected)
