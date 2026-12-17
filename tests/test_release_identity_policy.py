"""通过公开 normal Audit 验证版本标识默认语义审阅与项目等级覆盖。"""

import json
import io
import sys
from contextlib import redirect_stderr, redirect_stdout

from rqgtest import CaseConfig, StatefulTestCase, TestCase
from scripts.quality_guard import main
from test_support.native_schema_support import audit_workspace_root
from test_support.release_policy_inputs import (
    RELEASE_POLICY_SCENARIOS,
    release_policy_project,
    release_policy_cache_project,
)


class ReleaseIdentityPolicyCase(TestCase):
    """默认质量诊断保留语法和必需实参问题，项目政策保持原等级。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """执行公开入口，不直接调用任何版本规则实现。"""
        return main

    def get_input_data(self):
        """normal 的基线、工作树与索引均使用真实 Git 数据。"""
        for staged, levels, disabled, _ in RELEASE_POLICY_SCENARIOS:
            with release_policy_project(staged, levels, disabled) as arguments:
                yield ((arguments,), {})

    def get_output_data(self):
        """原有 Profile 等级声明继续生效，普通审计默认审阅版本身份。"""
        for staged, levels, _disabled, expected in RELEASE_POLICY_SCENARIOS:
            yield staged, expected, levels or {}

    def equals(self, expected, actual):
        """同时核对当前发现、基线记账以及真实质量错误未被过滤。"""
        staged, expected_codes, levels = expected
        if actual not in {0, 3}:
            return False
        payload = json.loads((audit_workspace_root() / "audit.json").read_text())
        report = payload["scan"]
        if not payload["target"]["git_repository"] or payload["audit"]["mode"] != "normal":
            return False
        if report["baseline"] is None or report["comparison_target"] != ("STAGED" if staged else "WORKTREE"):
            return False
        rows = report["findings"]
        if not {"QG003", "QG157"}.issubset({row["code"] for row in rows}):
            return False
        policies = [row for row in rows if row["code"] in {"QG203", "QG205"}]
        baseline_codes = set(report["baseline"]["by_rule"]) & {"QG203", "QG205"}
        if {row["code"] for row in policies} != expected_codes or baseline_codes != expected_codes:
            return False
        for row in policies:
            evidence = row["evidence"]
            source = "explicit-profile" if row["code"] in levels else "default-semantic"
            if evidence["policy_source"] != source:
                return False
            if levels.get(row["code"]) == "BLOCKER":
                if row["severity"] != "critical" or evidence["absolute_blocker"] is not True:
                    return False
            elif row["severity"] != "info" or evidence["semantic_review_required"] is not True:
                return False
        return True


class ReleasePolicySyntaxRejectionCase(TestCase):
    """保留 normal 工作树/索引的语法失败退出合同，不发布不完整报告。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """公开入口承担语法拒绝和原始工具错误传播。"""
        return main

    def get_input_data(self):
        """只准备坏源码，真实 Ruff 与原生审计按正常流程执行。"""
        for staged in (False, True):
            with release_policy_project(staged, None, (), syntax_error=True) as arguments:
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    yield ((arguments,), {})

    def get_output_data(self):
        """沿用现有 Git revision 测试冻结的退出2和无报告合同。"""
        yield 2
        yield 2

    def equals(self, expected, actual):
        """明确语法错误仍然阻止发布，且来源定位为真实坏文件。"""
        return (
            actual == expected
            and not (audit_workspace_root() / "audit.json").exists()
            and "Failed to parse invalid.py:" in sys.stderr.getvalue()
        )


class ReleasePolicyToolConfigurationCase(StatefulTestCase):
    """默认审阅版本文本时，真实 Ruff 配置变化仍使审计缓存失效。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """调用公开 Audit 读取配置和完整发现。"""
        return main

    def get_input_data(self):
        """同一源码先查 F841，再同长度改为 E501；没有修改审计器内部状态。"""
        with release_policy_cache_project() as (_root, project, arguments):
            yield None, (arguments,), {}
            (project / "ruff.toml").write_text('[lint]\nselect = ["E501"]\n', encoding="utf-8")
            yield None, (arguments,), {}

    def get_output_data(self):
        """固定未使用赋值命中F841；同一短行代码不命中E501。"""
        yield {"RUF:F841"}
        yield set()

    def equals(self, expected, actual):
        """只读公开结果，确认工具配置没有被错误排除在缓存身份外。"""
        if actual not in {0, 3}:
            return False
        report = json.loads((audit_workspace_root() / "audit.json").read_text())
        return {
            row["code"] for row in report["scan"]["findings"]
            if row["code"] in {"RUF:F841", "RUF:E501"}
        } == expected
