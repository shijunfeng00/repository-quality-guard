"""验证调度证据必须具有完整且一致的调用来源。"""

from unittest.mock import patch

from rqgtest import CaseConfig, StatefulTestCase

from runtime.src.native_async_usage import deferred_async_call_facts
from test_support import async_projection_fixture as fixture


class SchedulerSourceIdentityCase(StatefulTestCase):
    """来源缺失不能仅因两端值相等而认定 Task 调度。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """消费真实的异步调用事实。"""
        return deferred_async_call_facts

    def get_input_data(self):
        """只调整调用与回执的来源，保留原有构造和参数绑定。"""
        original = fixture._native_projection
        for mode in ("valid", "call", "receipt", "both", "null", "empty", "foreign"):

            def projection(kind, sources, state=mode):
                """构造来源字段有缺口或错位的传输样本。"""
                result = original(kind, sources)
                procedure = result.records[0]
                call = procedure["calls"][1]
                receipt = procedure["deferred_task_activations"]["receipts"][0]
                scheduler = receipt["scheduler"]
                if state in ("call", "both"):
                    del call["source"]
                if state in ("receipt", "both"):
                    del scheduler["source"]
                if state == "null":
                    call["source"] = scheduler["source"] = None
                if state == "empty":
                    call["source"] = scheduler["source"] = {}
                if state == "foreign":
                    call["source"]["source_path"] = "producer.py"
                    scheduler["source"]["source_path"] = "producer.py"
                return result

            with patch.object(fixture, "_native_projection", projection):
                with fixture.async_projection_input("direct") as arguments:
                    yield None, arguments, {}

    def get_output_data(self):
        """只有完整且属于调用文件的样本证明调度。"""
        yield (1,)
        yield from ((),) * 6

    def equals(self, expected, actual):
        """缺少调度证明仍须保留跨文件的异步构造调用。"""
        return (
            len(actual) == 1
            and actual[0].caller_symbol_id == "scheduler.factory"
            and actual[0].target_symbol_id == "producer._leaf"
            and tuple(task.scheduler_call_site_id for task in actual[0].task_scheduling)
            == expected
        )
