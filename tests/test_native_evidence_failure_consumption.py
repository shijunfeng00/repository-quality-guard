"""已完成的调用/类型消费者也必须服从原生实际失败与开放覆盖的区别。"""

from rqgtest import CaseConfig, StatefulTestCase, TestCase

from runtime.src.evidence_lookup import native_source_bytes
from runtime.src.scanner import RepositoryScanner
from test_support.native_evidence_failure_fixture import (
    native_failure_scan_input,
    source_confirmation_input,
)


class NativeFailureFindingCase(TestCase):
    """残留 inert 证书不能消除 QG056，失败 bool 回执不能附到 QG033。"""

    def __init__(self):
        """在同一进程保留固定 native 传输上下文。"""
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """返回真实 Scanner 公开方法，由执行器调用。"""
        return RepositoryScanner.scan

    def get_input_data(self):
        """仅改变执行状态；正证字段、源码与原规则配置保持相同。"""
        for mode in (
            "complete",
            "partial",
            "failed",
            "cancelled",
            "budget_exhausted",
            "panic",
            "query_stopped",
        ):
            with native_failure_scan_input(mode) as scanner:
                yield ((scanner,), {})

    def get_output_data(self):
        """完整与普通 OPEN 可使用正证，实际失败必须保留原 Finding。"""
        yield (False, True)
        yield (False, True)
        yield from ((True, False),) * 5

    def equals(self, expected, actual):
        """比较最终规则 Finding，不单测状态判断函数。"""
        boolean = [row for row in actual.findings if row.code == "QG033"]
        return (
            any(row.code == "QG056" for row in actual.findings) == expected[0]
            and len(boolean) == 1
            and ("native_boolean_call" in boolean[0].evidence) == expected[1]
            and (
                expected[1]
                or any("query failed or stopped" in note for note in actual.scope_notes)
            )
        )


class NativeSourceConfirmationFailureCase(StatefulTestCase):
    """Schema/声明源读取不能用失败的第二次查询确认快照。"""

    def __init__(self):
        """由执行器按逐项异常 Oracle 判定公开源读取行为。"""
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """返回 Graph 源码确认的共享公开入口。"""
        return native_source_bytes

    def get_input_data(self):
        """相同源码摘要下的合法 OPEN 与失败不能混为一谈。"""
        for mode in (
            "complete",
            "partial",
            "failed",
            "cancelled",
            "budget_exhausted",
            "panic",
            "query_stopped",
            "initial_failed",
        ):
            with source_confirmation_input(mode) as arguments:
                yield None, arguments, {}

    def get_output_data(self):
        """源码字节仅在未中断的确认查询后可交付。"""
        yield {"sample.py": b"value = 1\n"}
        yield {"sample.py": b"value = 1\n"}
        yield from (RuntimeError,) * 6

    def equals(self, expected, actual):
        """确认真实读取结果或明确的原生复核失败。"""
        if expected is RuntimeError:
            return isinstance(actual, RuntimeError) and str(actual).startswith(
                ("Graph 源码快照复核失败", "Graph 初始源码快照查询失败")
            )
        return actual == expected
