"""QG033 跳过确定的新建容器，并公开尚未证明的参数别名覆盖。"""

import json

from rqgtest import CaseConfig, TestCase

from runtime.src.cli import scan_target
from test_support.boolean_flow_scope_fixture import boolean_flow_audit_input


class BooleanFlowScopeCase(TestCase):
    """通过完整扫描、真实请求账本和公开 scope_notes 保护 QG 需求边界。"""

    def __init__(self):
        """固定传输配置保持到正式入口及报告比较结束。"""
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """由正式扫描执行规则与原生消费者，不在测试内拼装 ScanReport。"""
        return scan_target

    def get_input_data(self):
        """保留失败场景，并区分已阻断值身份与仍可能来自形参的透明链。"""
        for mode in (
            "literals",
            "failed",
            "retired",
            "blocked_values",
            "transparent_formal",
        ):
            with boolean_flow_audit_input(mode) as arguments:
                yield ((arguments,), {})

    def get_output_data(self):
        """别名没有正证时不制造 Finding，但两个未完成候选都应公开未知。"""
        yield (), ()
        yield ("a.py", "b.py"), ("a.py:3:12", "b.py:5:12")
        yield ("a.py",), ("a.py:3:12", "b.py:5:12")
        yield (), ()
        yield ("sample.py",), ("sample.py:4:12", "sample.py:9:12", "sample.py:14:12")

    def equals(self, expected, actual):
        """比较真实查询范围及公开诊断，不依赖内部候选函数或缓存结构。"""
        target, report, _interfaces = actual
        requests = [
            json.loads(line)
            for line in (target.root.parent / "graph-requests.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
        ]
        flow_paths = tuple(
            request["argv"][request["argv"].index("--file") + 1]
            for request in requests
            if request["argv"][0] == "flow-state"
        )
        notices = [note for note in report.scope_notes if "QG033" in note]
        paths, locations = expected
        return (
            flow_paths == paths
            and not any(item.code == "QG033" for item in report.findings)
            and len(notices) == len(locations)
            and all("UNKNOWN" in note for note in notices)
            and all(
                sum(location in note for note in notices) == 1 for location in locations
            )
        )
