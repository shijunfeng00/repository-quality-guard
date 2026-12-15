"""通过公开报告和 Audit 接口核验测试发现完整披露及原门禁语义。"""

import json
import os
from pathlib import Path

from rqgtest import CaseConfig, TestCase
from runtime.src.compact_report import render_compact_report
from runtime.src.model import ScanReport
from scripts.quality_guard import main
from test_support.entrypoint_command_inputs import REPORT_ENVIRONMENT
from test_support.report_finding_inputs import command_report_project, report_finding_input


class TestFindingJsonCase(TestCase):
    """JSON 明细保留全部字段，同时维持生产与测试计数各自独立。"""

    def get_enterpoint(self):
        return ScanReport.to_dict

    def get_input_data(self):
        for populated in (True, False):
            with report_finding_input(populated) as report:
                yield ((report,), {})

    def get_output_data(self):
        yield (2, 1, 1)
        yield (0, 0, 0)

    def equals(self, expected, actual):
        count, info, critical = expected
        rows = actual["test_findings"]
        if not (
            len(rows) == count
            and actual["summary"] == {"critical": 0, "error": 0, "warning": 1, "info": 0}
            and actual["test_summary"]["findings"]
            == {"critical": critical, "error": 0, "warning": 0, "info": info}
            and [item["path"] for item in actual["findings"]] == ["app.py"]
        ):
            return False
        if not rows:
            return True
        return (
            {key: value for key, value in rows[0].items() if key != "fingerprint"}
            == {
                "code": "QG245", "severity": "info", "confidence": "low",
                "path": "tests/test_command.py", "line": 12, "column": 4,
                "message": "命令身份未知 | 保留观察\n下一行",
                "symbol": "CommandCase.get_input_data", "suggestion": "核对实际命令",
                "evidence": {"kind": "UNRESOLVED_COMMAND_IDENTITY",
                    "absolute_blocker": False, "details": ["甲|乙", "换行\n理由"]},
                "source": "test-contract",
            }
            and bool(rows[0]["fingerprint"])
            and rows[1]["severity"] == "critical"
            and rows[1]["evidence"] == {"absolute_blocker": True}
        )


class TestFindingMarkdownCase(TestCase):
    """Markdown 在同一份报告中展现未知理由、建议与确定阻断。"""

    def get_enterpoint(self):
        return render_compact_report

    def get_input_data(self):
        for populated in (True, False):
            with report_finding_input(populated) as report:
                yield ((report, "HEAD"), {})

    def get_output_data(self):
        yield (
            "UNRESOLVED_COMMAND_IDENTITY", "info / low", "test-contract",
            "tests/test_command.py:12:4", "CommandCase.get_input_data",
            "核对实际命令", "甲\\|乙", "换行\\n理由", "critical / high",
            "提前执行被测入口", "tool_status: REJECT",
        )
        yield ("无测试质量发现", "critical=0；error=0；warning=0；info=0")

    def equals(self, expected, actual):
        return all(part in actual for part in expected)


class TestFindingAuditCase(TestCase):
    """真实 Audit 同时生成测试 JSON 明细、Markdown 理由和未变的门禁。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return main

    def get_input_data(self):
        for dynamic in (True, False):
            with command_report_project(dynamic) as root:
                yield (([
                    "audit", str(root), "--mode", "ignore-diff",
                    "--json-output", str(root / "audit.json"),
                    "--report-output", str(root / "audit.md"),
                ],), {})

    def get_output_data(self):
        yield ("info", "low", False)
        yield ("critical", "high", True)

    def equals(self, expected, actual):
        if actual not in {0, 3}:
            return False
        report_path = Path(os.environ[REPORT_ENVIRONMENT])
        result = json.loads(report_path.with_suffix(".json").read_text(encoding="utf-8"))
        rows = [row for row in result["scan"]["test_findings"] if row["code"] == "QG245"]
        text = report_path.read_text(encoding="utf-8")
        severity, confidence, blocking = expected
        return (
            len(rows) == 1
            and rows[0]["severity"] == severity
            and rows[0]["confidence"] == confidence
            and rows[0]["evidence"]["absolute_blocker"] == blocking
            and rows[0]["message"] in text
            and rows[0]["suggestion"] in text
            and (blocking or "UNRESOLVED_COMMAND_IDENTITY" in text)
            and (not blocking or "tool_status: REJECT" in text)
            and not any(row["code"] == "QG245" for row in result["scan"]["findings"])
        )
