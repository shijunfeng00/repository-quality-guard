"""通过公开 Audit 验证调用类型、重复判别和容器边界的真实质量结果。"""

import json
from pathlib import Path

from rqgtest import CaseConfig, TestCase
from scripts.quality_guard import main
from test_support.declared_type_inputs import TYPE_CONTRACT_SCENARIOS
from test_support.native_schema_support import audit_workspace, audit_workspace_root


class DeclaredTypeContractsCase(TestCase):
    """同一公开审计覆盖低质量调用与合法类型分派、词法遮蔽和边界适配。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """由运行器调用正式质量审计入口。"""
        return main

    def get_input_data(self):
        """只准备独立源码，正式 Audit 统一读取和计算。"""
        for sources, _ in TYPE_CONTRACT_SCENARIOS:
            with audit_workspace() as root:
                project = root / "project"
                project.mkdir()
                for name, source in sources.items():
                    (project / name).write_text(source, encoding="utf-8")
                yield (([
                    "audit", str(project), "--json-output", str(root / "audit.json"),
                    "--report-output", str(root / "audit.md"),
                ],), {})

    def get_output_data(self):
        """固定正反预期独立于被测实现。"""
        for _, expected in TYPE_CONTRACT_SCENARIOS:
            yield expected

    def equals(self, expected, actual):
        """核对完整公开结果及调用实参、声明和来源证据。"""
        if actual not in {0, 3}:
            return False
        report = json.loads((audit_workspace_root() / "audit.json").read_text())
        observed = []
        for row in report["scan"]["findings"]:
            if row["code"] not in {"QG060", "QG061", "QG209"}:
                continue
            evidence = row["evidence"]
            if row["code"] == "QG060":
                outcome = evidence["relation"]
            elif row["code"] == "QG061":
                outcome = evidence["classification"]
                if evidence["same_value"] is not True:
                    return False
            elif evidence.get("conflict_kind") == "argument_type":
                outcome = f"{evidence['actual_type']}->{evidence['formal_type']}"
                span = evidence["actual_span"]
                if (
                    evidence["dispatch"] != "OPEN_WORLD"
                    or span["line"] != row["line"]
                    or span["column"] != row["column"]
                    or not evidence["parameter"]
                    or not evidence["annotation"]
                    or not Path(audit_workspace_root() / "project" / evidence["callee_path"]).is_file()
                    or len(evidence["caller_sha256"]) != 64
                    or len(evidence["callee_sha256"]) != 64
                ):
                    return False
            else:
                outcome = "argument_binding"
            observed.append((row["code"], row["path"], row["symbol"], row["severity"], outcome))
        return sorted(observed) == sorted(expected)
