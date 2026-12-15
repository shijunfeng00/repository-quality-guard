"""真实生成器守卫的公开审计、语义证据与合法修复对照。"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase

from test_support.audit_case_inputs import guarded_producer_report_inputs as cases


class GuardedProducerReportCase(TestCase):
    """真实历史原件与修后对照经公开 Audit，使用同一质量报告合同。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        ROOT = Path(__file__).resolve().parents[1]

        for origin, raw in cases():
            with TemporaryDirectory(prefix="rqg-guarded-producer-") as directory:
                work = Path(directory)
                path = work / "project" / origin["path"]
                path.parent.mkdir(parents=True)
                path.write_bytes(raw)
                yield (
                    (
                        [
                            sys.executable,
                            str(ROOT / "scripts/quality_guard.py"),
                            "audit",
                            str(work / "project"),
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
        for origin, _ in cases():
            yield origin["label"]

    def equals(self, expected, actual):
        def compare_guarded_report(label, document, text):
            """核对目标字段、修复后对照、机器绑定及未决业务边界。"""
            scan = document["scan"]
            observed = [
                row
                for row in scan["findings"]
                if row["code"] == "QG026"
                and row["symbol"].endswith("TraditionalKnowledgeGraph.forward")
                and row["evidence"].get("selector") == "chunk_id"
            ]
            if label == "after":
                return not observed and scan["files_scanned"] > 0
            if len(observed) != 1:
                return False
            row = observed[0]
            contract = row["evidence"]["producer_output_contract"]
            if not (
                contract["status"] == "SOURCE_BOUND_GUARDED_ITERABLE_OBSERVATION"
                and contract["producer"].endswith(
                    "TraditionalKnowledgeGraph._iter_bulk_sources"
                )
                and contract["observed_guard_fields"] == ["chunk_id"]
                and contract["business_obligation"] == "UNKNOWN"
                and contract["intervening_call_lines"]
                and row["evidence"]["semantic_review_required"]
            ):
                return False
            # 实际机器证据必须同时绑定 SEM 裁决，未完成答卷不能假通过。
            for line in text.splitlines():
                if "SOURCE_BOUND_GUARDED_ITERABLE_OBSERVATION" not in line:
                    continue
                match = re.match(
                    r"^\| (SEM-[0-9a-f]{10}) \| .* \| `RQG-EVIDENCE-[0-9a-f]{64}` \|$",
                    line,
                )
                if match and f"| {match[1]} | PENDING |" in text:
                    return document["audit"]["status"] == "UNVERIFIED"
            return False

        if actual.returncode not in {0, 3}:
            return False
        machine = Path(actual.args[actual.args.index("--json-output") + 1])
        report = Path(actual.args[actual.args.index("--report-output") + 1])
        return compare_guarded_report(
            expected, json.loads(machine.read_text()), report.read_text()
        )
