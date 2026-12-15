"""公开 Audit 验证失败返回歧义、Guard 支配及真实整数转换历史。"""

import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase

from test_support.audit_case_inputs import outcome_guard_contract_inputs as inputs


class OutcomeGuardContractCase(TestCase):
    """经真实公开启动器执行四组源码及独立需求对照。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        ROOT = Path(__file__).resolve().parents[1]

        for _, sources in inputs():
            with TemporaryDirectory(prefix="rqg-outcome-guard-") as directory:
                work = Path(directory)
                project = work / "project"
                for relative, raw in sources.items():
                    path = project / relative
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(raw)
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
        def compare_report(label, document):
            """依据独立业务行为检查真实报告，不将开放边界当作已证失败。"""
            findings = document["scan"]["findings"]
            if label.startswith("int_"):
                conversions = [
                    row
                    for row in findings
                    if row["code"] == "QG033"
                    and row["symbol"].endswith("fetch_chunks_by_pairs")
                    and row["evidence"].get("conversion") == "builtins.int"
                ]
                if label == "int_after":
                    return not conversions
                return (
                    len(conversions) == 1
                    and conversions[0]["line"] == 448
                    and all(
                        line < 448
                        for line in conversions[0]["evidence"]["origin_lines"]
                    )
                )
            if label == "plate":
                rows = [
                    row
                    for row in findings
                    if row["code"] == "QG048"
                    and row["symbol"] in {"export", "export_rknn"}
                ]
                return len(rows) == 2 and all(
                    row["evidence"]["failure_consumer_contract"]["return_contract"][
                        "status"
                    ]
                    == "OBSERVED_SAME_SCALAR"
                    and row["evidence"]["failure_consumer_contract"]["return_contract"][
                        "shared_values"
                    ]
                    == [{"type": "NoneType", "value": "None"}]
                    and row["evidence"]["failure_consumer_contract"][
                        "business_failure_obligation"
                    ]
                    == "UNKNOWN"
                    for row in rows
                )
            outcomes = {
                row["symbol"]: row["evidence"]["failure_consumer_contract"][
                    "return_contract"
                ]["status"]
                for row in findings
                if row["code"] in {"QG048", "QG214"}
                and "failure_consumer_contract" in row["evidence"]
            }
            mapping = {
                row["symbol"]: row["evidence"]["presence_guard"]
                for row in findings
                if row["code"] in {"QG012", "QG025"}
            }
            expected_mapping = {
                "guarded": True,
                "foreign_guard": False,
                "rebound": False,
                "escaped": False,
                "argument_effect": False,
                "branch": True,
                "joined": False,
                "literal_producer": False,
                "optional_producer": False,
                "altered_producer": False,
                "open_producer": False,
            }
            producers = {
                row["symbol"]: row["evidence"]["producer_output_contract"]
                for row in findings
                if row["code"] == "QG012"
                and "producer_output_contract" in row["evidence"]
            }
            return (
                set(producers) == {"literal_producer"}
                and producers["literal_producer"]["common_fields"] == ["key"]
                and [
                    shape["fields"]
                    for shape in producers["literal_producer"]["return_shapes"]
                ]
                == [["key", "optional"], ["key"]]
                and outcomes
                == {
                    "same_result": "OBSERVED_SAME_SCALAR",
                    "distinct_result": "DISTINCT_OBSERVED_SCALARS",
                    "unknown_result": "UNKNOWN",
                    "file_output": "OBSERVED_SAME_SCALAR",
                    "finally_overrides": "UNKNOWN",
                }
                and mapping == expected_mapping
                and not any(
                    row["code"] == "QG157" and row["symbol"] == "declared_guard"
                    for row in findings
                )
            )

        if actual.returncode not in {0, 3}:
            return False
        path = Path(actual.args[actual.args.index("--json-output") + 1])
        return compare_report(expected, json.loads(path.read_text()))
