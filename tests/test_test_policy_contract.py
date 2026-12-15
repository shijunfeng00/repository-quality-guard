"""通过公开 Audit 验证测试组织政策退出后仍保留真实行为合同。"""

import json

from rqgtest import CaseConfig, TestCase
from scripts.quality_guard import main
from test_support.native_schema_support import audit_workspace_root
from test_support.test_policy_inputs import test_policy_project


class TestPolicyContractCase(TestCase):
    """普通测试与合法工厂可保留，确定违约和动态未知各有准确证据。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """公开审计承担实际规则执行和报告生成。"""
        return main

    def get_input_data(self):
        """输入包含三十份独立代码行为和正常测试包初始化。"""
        with test_policy_project() as arguments:
            yield ((arguments,), {})

    def get_output_data(self):
        """期望来自执行器 Callable 合同及保留的五类测试质量规则。"""
        yield {
            "integer": ("QG241", "critical", True),
            "none": ("QG241", "critical", True),
            "container": ("QG241", "critical", True),
            "implicit": ("QG241", "critical", True),
            "factory": ("QG241", "info", False),
            "dynamic": ("QG241", "info", False),
            "conditional": ("QG241", "info", False),
            "destructured": ("QG241", "info", False),
            "closure_write": ("QG241", "info", False),
            "named_write": ("QG241", "info", False),
            "decorated": ("QG241", "info", False),
            "class_decorated": ("QG241", "info", False),
            "class_rebound": ("QG241", "info", False),
            "generator": ("QG241", "critical", True),
            "default_generator": ("QG241", "critical", True),
            "definition_rebound": ("QG241", "info", False),
            "always_true": ("QG242", "critical", True),
            "empty": ("QG243", "error", True),
            "oracle": ("QG244", "critical", True),
            "early_call": ("QG245", "critical", True),
            "signature": ("QG241", "critical", True),
        }

    def equals(self, expected, actual):
        """核对全部测试规则结果，包含消失的政策与保留下来的独立反例。"""
        if actual not in {0, 3}:
            return False
        root = audit_workspace_root()
        payload = json.loads((root / "audit.json").read_text(encoding="utf-8"))
        codes = {"QG240", "QG241", "QG242", "QG243", "QG244", "QG245", "QG246"}
        rows = [row for row in payload["scan"]["test_findings"] if row["code"] in codes]
        observed = {}
        for row in rows:
            key = row["path"].removeprefix("tests/test_").removesuffix(".py")
            if key in observed:
                return False
            observed[key] = (
                row["code"],
                row["severity"],
                row["evidence"]["absolute_blocker"],
            )
            if key in {"integer", "none", "container"} and row["line"] != 6:
                return False
            if key in {
                "factory",
                "dynamic",
                "conditional",
                "destructured",
                "closure_write",
                "named_write",
                "decorated",
                "class_decorated",
                "class_rebound",
                "definition_rebound",
            }:
                evidence = row["evidence"]
                if evidence["resolution"] != "UNKNOWN" or not evidence["reason"]:
                    return False
        markdown = (root / "audit.md").read_text(encoding="utf-8")
        return (
            observed == expected and "DYNAMIC_RESULT_CALLABILITY_UNRESOLVED" in markdown
        )
