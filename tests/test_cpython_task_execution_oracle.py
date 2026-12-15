"""独立执行 Oracle；通过不代表尚未编译的 Graph Task 证书已经验收。"""

import json
from pathlib import Path
import subprocess
import sys
from rqgtest import CaseConfig, TestCase


class CpythonTaskExecutionOracleCase(TestCase):
    """同一个标准 Task constructor 可正常完成、异常或在 body 前后取消。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """运行真实解释器；这是执行前提 Oracle，不代表 RQG/Graph 已通过。"""
        return subprocess.run

    def get_input_data(self):
        script = (
            Path(__file__).resolve().parents[1]
            / "test_support/task_execution_oracle.py"
        )
        for mode in (
            "normal",
            "exception",
            "cancel_before_entry",
            "cancel_after_suspend",
            "direct_await",
            "constructed_only",
            "explicit_loop",
        ):
            yield (
                ([sys.executable, "-I", "-B", str(script), mode],),
                {"capture_output": True, "text": True, "check": False, "timeout": 30},
            )

    def get_output_data(self):
        yield ("task_created", "independent_task", "normal_completion")
        yield (
            "task_created",
            "independent_task",
            "exceptional_completion",
            "await_exception",
        )
        yield ("task_created", "await_cancelled")
        yield ("task_created", "independent_task", "body_cancelled", "await_cancelled")
        yield ("same_task", "normal_completion")
        yield ()
        yield ("task_created", "normal_return_without_body")

    def equals(self, expected, actual):
        return actual.returncode == 0 and expected == tuple(json.loads(actual.stdout))
