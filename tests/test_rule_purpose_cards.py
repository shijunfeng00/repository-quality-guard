"""通过公开批量 Evidence 查询核对规则目的、版本边界与完整编号覆盖。"""

import argparse
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import re
import sys

from rqgtest import CaseConfig, TestCase

from runtime.src.evidence_lookup import add_arguments, execute_query


class RulePurposeCardsCase(TestCase):
    """固定公开目录和独立语义要求，不从受测目的资产生成预期。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return execute_query

    def get_input_data(self):
        fixture = (
            Path(__file__).resolve().parents[1]
            / "test_support/fixtures/rule_purpose_cards/cases.json"
        )
        for item in json.loads(fixture.read_text()):
            parser = argparse.ArgumentParser()
            add_arguments(parser)
            arguments = parser.parse_args([f"--rule={code}" for code in item["codes"]])
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                yield ((arguments,), {})

    def get_output_data(self):
        fixture = (
            Path(__file__).resolve().parents[1]
            / "test_support/fixtures/rule_purpose_cards/cases.json"
        )
        yield from json.loads(fixture.read_text())

    def equals(self, expected, actual):
        if actual != expected["returncode"]:
            return False
        output = sys.stdout.getvalue()
        errors = sys.stderr.getvalue()
        if actual:
            return not output and all(
                term in errors for term in expected["error_contains"]
            )
        if errors:
            return False
        headings = list(re.finditer(r"^## (QG\d{3}|RUF:FORMAT)$", output, re.M))
        if [match.group(1) for match in headings] != expected["expected_codes"]:
            return False
        if not all(term in output for term in expected["contains"]):
            return False
        fields = (
            "**规则定义**",
            "### 质量目的与当前能力",
            "防范的坏代码：",
            "实际危害：",
            "当前公开合同：",
            "候选实现与版本差异：",
            "历史源码盘点（",
            "### 目标分析合同与证明边界",
            "以下为冻结目标方案",
            "分析模式：",
            "AST / 输入候选：",
            "所需关系与判定：",
            "何时可判：",
            "合法反例与不可直接判定边界：",
            "尚需语义裁决：",
            "共用规格 `F-",
            "样例与协议来源：",
            "不代表本版本已核实TP/TN",
        )
        for index, match in enumerate(headings):
            end = (
                headings[index + 1].start()
                if index + 1 < len(headings)
                else len(output)
            )
            card = output[match.end() : end]
            if not all(field in card for field in fields):
                return False
            if "card_contains" in expected:
                for term in expected["card_contains"][match.group(1)]:
                    if term not in card:
                        return False
        return True
