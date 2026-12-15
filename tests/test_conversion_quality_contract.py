"""QG033 公开审计：值域、真实桶消费、重绑定与逃逸。"""

import json
from rqgtest import CaseConfig, TestCase
from scripts.quality_guard import main
from test_support.conversion_quality_inputs import conversion_sources
from test_support.native_schema_support import audit_workspace, audit_workspace_root


class ConversionQualityCase(TestCase):
    """独立验证重复转换的具体源码位置与普通非空判断。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """由运行器调用实际 Audit。"""
        return main

    def get_input_data(self):
        """准备真实和独立语料。"""
        for name, source, _ in conversion_sources():
            with audit_workspace() as root:
                project = root / "project"
                project.mkdir()
                (project / name).write_text(source, encoding="utf-8")
                yield (
                    (
                        [
                            "audit",
                            str(project),
                            "--json-output",
                            str(root / "audit.json"),
                            "--report-output",
                            str(root / "audit.md"),
                        ],
                    ),
                    {},
                )

    def get_output_data(self):
        """固定位置和转换类型来源于输入的实际语义。"""
        for _, _, expected in conversion_sources():
            yield expected

    def equals(self, expected, actual):
        """检查同规则的重复转换证据和整数写入来源。"""
        if actual not in {0, 3}:
            return False
        report = json.loads((audit_workspace_root() / "audit.json").read_text())
        observed = []
        for row in report["scan"]["findings"]:
            if row["code"] != "QG033":
                continue
            evidence = row["evidence"]
            if evidence.get("classification") != "redundant_conversion":
                if row["symbol"] in {
                    "text_nonempty",
                    "set_nonempty",
                    "redundant",
                    "converted",
                    "KnowledgeGraphQuery.fetch_chunks_by_pairs",
                }:
                    return False
                continue
            if evidence["conversion"] == "builtins.int" and not all(
                line < row["line"] for line in evidence["origin_lines"]
            ):
                return False
            observed.append((row["symbol"], row["line"], evidence["conversion"]))
        # 真实文件的其他函数也保留原规则行为；本 Case 仅验选定合同。
        return sorted(
            row
            for row in observed
            if row[0]
            in {"redundant", "converted", "KnowledgeGraphQuery.fetch_chunks_by_pairs"}
        ) == sorted(expected)
