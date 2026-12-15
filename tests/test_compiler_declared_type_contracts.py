"""公开 Audit 验证真实 checker 证据、来源合并及未知调用的开放边界。"""

import hashlib
import json
import os
from operator import itemgetter

from rqgtest import CaseConfig, TestCase
from scripts.quality_guard import main
from test_support.compiler_declared_type_fixture import (
    SCENARIOS,
    actual_provider_identity,
    keep_public_reports,
    prepare_sources,
    source_text,
)
from test_support.native_schema_support import audit_workspace, audit_workspace_root


class CompilerDeclaredTypeContractsCase(TestCase):
    """显式 checker 使用真实工具；默认模式仍验证既有源码合同。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """直接调用正式 Audit 启动器，不替换 provider 或内部计算。"""
        return main

    def get_input_data(self):
        """为各正反输入准备真实 Git 差分和完整公开报告路径。"""
        provider_identity = actual_provider_identity() if os.environ.get("RQG_PYRIGHT_ENTRY") else {}
        for scenario in SCENARIOS:
            with audit_workspace() as root:
                project = root / "project"
                prepare_sources(project, scenario["sources"])
                (root / "provider-identity.json").write_text(json.dumps(provider_identity))
                yield (([
                    "audit", str(project), "--json-output", str(root / "audit.json"),
                    "--report-output", str(root / "audit.md"),
                ],), {})
                keep_public_reports(root, scenario["name"], provider_identity)

    def get_output_data(self):
        """两种公开配置均有固定预期，编译器未启用不冒充完成泛型证明。"""
        field = "compiler_expected" if os.environ.get("RQG_PYRIGHT_ENTRY") else "source_expected"
        for scenario in SCENARIOS:
            yield scenario[field]

    def equals(self, expected, actual):
        """核对每个真实冲突、源码绑定和两路证据，不能只靠总数变少。"""
        if actual not in {0, 3}:
            return False
        root = audit_workspace_root()
        compiler_enabled = bool(os.environ.get("RQG_PYRIGHT_ENTRY"))
        provider_identity = json.loads((root / "provider-identity.json").read_text())
        report = json.loads((root / "audit.json").read_text())
        rows = [row for row in report["scan"]["findings"] if row["code"] == "QG209"]
        location = itemgetter("line", "column", "symbol")
        if sorted(map(location, rows)) != sorted(map(location, expected)):
            return False
        primary = "compiler-bound-call-contract" if compiler_enabled else "source-bound-call-contract"
        for row, wanted in zip(sorted(rows, key=location), sorted(expected, key=location)):
            evidence = row["evidence"]
            caller = (root / "project" / row["path"]).read_bytes()
            callee = (root / "project" / evidence["callee_path"]).read_bytes()
            if (
                row["source"] != primary or row["severity"] != "warning"
                or row["confidence"] != "medium" or evidence["dispatch"] != "OPEN_WORLD"
                or evidence["caller_sha256"] != hashlib.sha256(caller).hexdigest()
                or evidence["callee_sha256"] != hashlib.sha256(callee).hexdigest()
            ):
                return False
            if compiler_enabled and evidence["provider_identity"] != provider_identity:
                return False
            source_evidence = evidence.get("source_evidence")
            if bool(source_evidence) != wanted["source_evidence"]:
                return False
            if source_evidence is not None:
                if source_evidence["kind"] != "UNIQUE_SOURCE_CALL" or any(
                    source_evidence[key] != evidence[key]
                    for key in ("caller_sha256", "callee_sha256", "callee_path", "dispatch")
                ):
                    return False
            if wanted["conflict_kind"] == "argument_type":
                if (
                    evidence["conflict_kind"] != "argument_type"
                    or evidence["parameter"] != wanted["parameter"]
                    or evidence["annotation"] != wanted["annotation"]
                    or source_text(caller.decode(), evidence["actual_span"]) != wanted["actual_text"]
                    or source_text(callee.decode(), evidence["declaration_span"]) != wanted["annotation"]
                ):
                    return False
                if source_evidence is not None and any(
                    source_evidence[key] != evidence[key]
                    for key in ("parameter", "annotation", "actual_span", "declaration_span")
                ):
                    return False
            elif evidence["signature_conflict"] != wanted["signature_conflict"]:
                return False
            elif source_evidence is not None and source_evidence["signature_conflict"] != evidence["signature_conflict"]:
                return False
        return True
