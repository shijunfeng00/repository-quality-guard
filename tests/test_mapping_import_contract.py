"""公开审计验证标准 Mapping 别名、真实本地遮蔽及按需导入查询。"""

import json
from pathlib import Path
import subprocess

from rqgtest import CaseConfig, TestCase

from runtime.src.cli import scan_target
from test_support.mapping_import_contract_fixture import (
    mapping_import_audit_input,
    mapping_unused_import_input,
)


class MappingImportIdentityAuditCase(TestCase):
    """标准 get 缺 key 必须报告；自定义实现和未闭合的词法身份保守保留。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """由正式 TestUnit 执行公开审计启动器。"""
        return subprocess.run

    def get_input_data(self):
        """每个输入具有真实 Git 修改与可独立重放的生产源码。"""
        for case_id in (
            "standard_aliases",
            "typing_module_alias",
            "typing_package_alias",
            "typing_module_attribute",
            "typing_package_attribute",
            "collections_package_alias",
            "collections_package_attribute",
            "extensions_module_alias",
            "custom_direct_method",
            "foreign_import_alias",
            "conditional_import_rebinding",
            "receiver_rebinding",
            "enclosing_type_shadow",
            "module_member_rebinding",
            "local_annotated_shadow",
            "local_generic_rebinding",
            "local_module_with_nested_import",
            "ambiguous_import_binding",
            "unrelated_function_import",
            "annotation_before_body_binding",
        ):
            with mapping_import_audit_input(case_id) as command:
                yield (
                    (command,),
                    {"capture_output": True, "text": True, "check": False},
                )

    def get_output_data(self):
        """Oracle 来自 Mapping.get 的必需 key 合同和输入中实际方法 owner。"""
        yield (
            "typed_alias",
            "abc_alias",
            "generic_alias",
            "module_alias",
            "abc_module",
            "abc_module_alias",
            "mutable_alias",
            "typed_dict_alias",
            "inherited_alias",
            "local_annotation",
            "local_generic_annotation",
        )
        yield from ((),) * 17
        yield ("consume",)
        yield ("consume",)

    def equals(self, expected, actual):
        """核对公开 Finding 身份、缺参证据及 normal 基线中的新增问题。"""
        if actual.returncode not in {0, 3}:
            return False
        report = Path(actual.args[actual.args.index("--json-output") + 1])
        if not report.is_file():
            return False
        document = json.loads(report.read_text(encoding="utf-8"))
        findings = [
            row for row in document["scan"]["findings"] if row["code"] == "QG003"
        ]
        return (
            document["target"]["git_repository"]
            and document["audit"]["mode"] == "normal"
            and document["scan"]["baseline"] is not None
            and tuple(row["symbol"] for row in findings) == expected
            and all(
                row["path"] == "sample.py"
                and row["severity"] == "error"
                and row["confidence"] == "high"
                and row["evidence"]["receiver"] == "value"
                and row["evidence"]["arity"] == 0
                for row in findings
            )
        )


class MappingUnusedImportDemandCase(TestCase):
    """无实际映射身份需求时，Audit 在零原生请求下仍保留真实 QG003。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """直接扫描公开输入，查询由正式 Graph 会话边界观察。"""
        return scan_target

    def get_input_data(self):
        """非映射 typing 成员、未消费映射和没有 get 的源码均不请求证明。"""
        for source in (
            "from typing import Annotated, Callable, Literal\ndef consume(value: dict):\n    return value.get()\n",
            "import typing as t\ndef consume(value: dict, callback: t.Callable):\n    return value.get()\n",
            "import collections.abc as abc\ndef consume(value: dict, callback: abc.Callable):\n    return value.get()\n",
            "from typing import Mapping as M\ndef consume(value: dict):\n    return value.get()\n",
            "from typing import Mapping as M\ndef consume(value: M):\n    return value['key']\n",
            "import typing as t\nclass Payload(t.TypedDict):\n    amount: int\ndef consume(value: Payload):\n    return value['amount']\n",
        ):
            with mapping_unused_import_input(source) as arguments:
                yield ((arguments,), {})

    def get_output_data(self):
        """四个内置 dict 缺参问题保留；没有 get 的两份源码没有此问题。"""
        yield from (("consume",),) * 4
        yield from ((),) * 2

    def equals(self, expected, actual):
        """QG 结果独立比较，零原生查询合同由对端在退出时核验。"""
        _target, report, _interfaces = actual
        findings = [item for item in report.findings if item.code == "QG003"]
        return tuple(item.symbol for item in findings) == expected and all(
            item.path == "sample.py"
            and item.evidence["receiver"] == "value"
            and item.evidence["arity"] == 0
            for item in findings
        )
