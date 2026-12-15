"""真实调用目标、资源责任与局部参数的公开审计合同。"""

import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase

from test_support.audit_case_inputs import helper_quality_contract_inputs as inputs


class HelperQualityContractCase(TestCase):
    """正式启动器的独立业务对照。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        ROOT = Path(__file__).resolve().parents[1]

        for _, sources in inputs():
            with TemporaryDirectory(prefix="rqg-helper-quality-") as directory:
                work = Path(directory)
                project = work / "project"
                for relative, raw in sources.items():
                    source = project / relative
                    source.parent.mkdir(parents=True, exist_ok=True)
                    source.write_bytes(raw)
                yield (
                    (
                        [
                            sys.executable,
                            str(ROOT / "scripts/quality_guard.py"),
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
        for label, _ in inputs():
            yield label

    def equals(self, expected, actual):
        HELPER_CODES = {"QG001", "QG010", "QG013", "QG021", "QG168", "QG185"}

        def compare_report(label, document):
            """以业务需求断言公开报告，不将无覆盖或未知的动态行为判为正确。"""
            rows = document["scan"]["findings"]
            helper = [row for row in rows if row["code"] in HELPER_CODES]
            if label == "sample":
                parameter = [row for row in rows if row["code"] == "QG145"]
                if {
                    (
                        row["symbol"],
                        row["evidence"].get("parameter"),
                        row["evidence"].get("semantic_review_kind"),
                    )
                    for row in parameter
                } != {
                    ("consume._local", "unused", "unread_parameter"),
                    ("consume._local", "fixed", "fixed_literal_argument"),
                }:
                    return False
                if not all(
                    row["evidence"]["parameter_removal"] == "NOT_PROVEN"
                    and row["evidence"]["configuration_authority"] == "UNKNOWN"
                    for row in parameter
                ):
                    return False
                duplicate = [row for row in helper if row["code"] == "QG021"]
                if not duplicate:
                    return False
                for row in duplicate:
                    contract = row["evidence"]["helper_quality_contract"]
                    members = {
                        member["symbol"]: member for member in contract["members"]
                    }
                    if (
                        not {"duplicate_a.repeat", "duplicate_b.repeat"}
                        <= members.keys()
                    ):
                        return False
                    if members["duplicate_a.repeat"]["direct_callees"] != [
                        "target_a.actual"
                    ] or members["duplicate_b.repeat"]["direct_callees"] != [
                        "target_b.actual"
                    ]:
                        return False
                    if (
                        contract["duplicate_binding_comparison"]
                        != "DIFFERENT_OBSERVED_TARGET_SETS"
                    ):
                        return False
                return any(
                    row["symbol"].endswith("._resource")
                    and "With"
                    in row["evidence"]["helper_quality_contract"]["members"][0][
                        "resource_boundaries"
                    ]
                    for row in helper
                )
            if label == "rag_before":
                return any(
                    row["symbol"].endswith(".admitted_call")
                    and {"AsyncWith", "Await", "Raise"}
                    <= set(
                        row["evidence"]["helper_quality_contract"]["members"][0][
                            "resource_boundaries"
                        ]
                    )
                    for row in helper
                )
            if label == "rag_after":
                return not any(
                    row["symbol"].endswith((".admitted_call", ".page_worker"))
                    for row in helper
                )
            # 框架依赖认证是独立验收前置；本断言检查公开 Audit 的最终结果。
            target = {
                "validator": "._freeze_capabilities",
                "sql_hook": "._sqlite_pragmas",
            }[label]
            return not any(row["symbol"].endswith(target) for row in helper)

        if actual.returncode not in {0, 3}:
            return False
        path = Path(actual.args[actual.args.index("--json-output") + 1])
        return compare_report(expected, json.loads(path.read_text()))
