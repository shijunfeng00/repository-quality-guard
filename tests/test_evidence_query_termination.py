"""公开 Evidence 必须同时保留原生 JSON 和真实执行退出状态。"""

import json
import sys

from rqgtest import CaseConfig, TestCase

from runtime.src.evidence_lookup import execute_query
from test_support.evidence_query_termination_fixture import (
    bounded_call_evidence_input,
    evidence_termination_input,
)


class EvidenceQueryTerminationCase(TestCase):
    """开放覆盖可读取；失败、取消、预算与 panic 不得以零状态成功。"""

    def __init__(self):
        """保持固定传输与输出上下文，由官方执行器调用公开入口。"""
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """返回正式 Evidence 命令入口。"""
        return execute_query

    def get_input_data(self):
        """各场景只改变原生终止状态，保留已得到的独立正证。"""
        for mode in (
            "partial",
            "unsupported",
            "failed",
            "cancelled",
            "budget_exhausted",
            "panic",
            "query_stopped",
            "query_termination",
        ):
            with evidence_termination_input(mode) as arguments:
                yield ((arguments,), {})

    def get_output_data(self):
        """OPEN 与不支持返回零；六种实际执行失败返回二。"""
        yield 0
        yield 0
        yield from (2,) * 6

    def equals(self, expected, actual):
        """退出码不覆盖 JSON，正 Witness 与原生诊断必须仍可读取。"""
        if actual != expected:
            return False
        result = json.loads(sys.stdout.getvalue())
        return (
            result["schema"] == "rqg.graph.contract_evidence.v1"
            and result["witnesses"]
            == [{"boundary": {"kind": "CALL_ARGUMENT_OBSERVATION"}, "proof": "MAY"}]
            and result["diagnostics"][0]["code"] == "FIXED_TRANSPORT_TERMINATION"
            and result["source_snapshot"]["sha256"] == "a" * 64
            and result["provider_run"]["sha256"] == "b" * 64
        )


class BoundedCallEvidenceCase(TestCase):
    """用户范围限制返回可读 OPEN；真实求解失败不借数量截断掩盖。"""

    def __init__(self):
        """让执行器与固定输出捕获处于同一进程。"""
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """返回公开 Evidence 命令入口。"""
        return execute_query

    def get_input_data(self):
        """数量截断与真正预算、取消、panic、停止保持相邻对照。"""
        for mode in (
            "bounded",
            "semantic_budget",
            "cancelled",
            "panic",
            "query_stopped",
        ):
            with bounded_call_evidence_input(mode) as arguments:
                yield ((arguments,), {})

    def get_output_data(self):
        """仅正常有界结果可呈现，其他情形均返回执行失败。"""
        yield 0
        yield from (2,) * 4

    def equals(self, expected, actual):
        """公开报告必须显式截断和 UNKNOWN，不产生闭合负证书。"""
        if actual != expected:
            return False
        if expected:
            return "Graph calls 查询失败" in sys.stderr.getvalue()
        output = sys.stdout.getvalue()
        return (
            "**TRUNCATED**" in output
            and "**Graph 状态**：PARTIAL" in output
            and "未查询的 frontier 保持 UNKNOWN" in output
            and "当前结果不能用于证明未观察到的关系不存在" in output
        )
