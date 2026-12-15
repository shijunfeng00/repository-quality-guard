"""QG157 依据必需字段与回退的真实矛盾，映射身份本身不能证明违约。"""

import json
from pathlib import Path
import subprocess

from rqgtest import CaseConfig, TestCase

from test_support.mapping_fallback_contract_fixture import mapping_fallback_audit_input


class MappingFallbackContractCase(TestCase):
    """通过公开 normal 审计保留真实必需字段问题及合法缺键分支。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """执行正式启动器，由审计入口读取实际 Git 质量基线。"""
        return subprocess.run

    def get_input_data(self):
        """分别准备必需、可选、查询、重绑和已有 Guard 的真实源码。"""
        for mode in (
            "required_expression",
            "required_assignment",
            "required_exception",
            "required_marker",
            "required_self_field",
            "cache_expression",
            "cache_assignment",
            "cache_exception",
            "optional_member",
            "optional_total",
            "unknown_owner",
            "rebound",
            "foreign_owner",
            "nested_attribute",
            "established_guard",
        ):
            with mapping_fallback_audit_input(mode) as arguments:
                yield (
                    (arguments,),
                    {"capture_output": True, "text": True, "check": False},
                )

    def get_output_data(self):
        """只有来源明确的必需字段与缺键回退构成已证矛盾。"""
        yield from [("consume",)] * 4
        yield ("Owner.consume",)
        yield from [()] * 10

    def equals(self, expected, actual):
        """核验 QG157 来源证据，以及 normal 模式保留的新增问题门禁。"""
        if actual.returncode not in {0, 3}:
            return False
        path = Path(actual.args[actual.args.index("--json-output") + 1])
        if not path.is_file():
            return False
        result = json.loads(path.read_text(encoding="utf-8"))
        report = result["scan"]
        findings = [row for row in report["findings"] if row["code"] == "QG157"]
        regressions = [
            row
            for finding in report["findings"]
            if finding["code"] == "QG179"
            for row in finding["evidence"]["introduced"]
            if row["code"] == "QG157"
        ]
        return (
            result["target"]["git_repository"]
            and result["audit"]["mode"] == "normal"
            and report["baseline"] is not None
            and tuple(row["symbol"] for row in findings) == expected
            and len(regressions) == len(expected)
            and all(
                row["path"] == "sample.py"
                and row["severity"] == "critical"
                and row["confidence"] == "high"
                and row["evidence"]["ownership"] == "internal_formal"
                and row["evidence"]["requiredness"] == "REQUIRED"
                and row["evidence"]["field"] == "amount"
                for row in findings
            )
            and all(row["severity"] == "critical" for row in regressions)
        )
