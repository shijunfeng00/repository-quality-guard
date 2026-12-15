"""公开 Audit 在三个模型身份边界检测新增、删除和配置错误。"""

import json
from pathlib import Path
import subprocess

from rqgtest import CaseConfig, TestCase

from test_support.model_input_boundary_fixture import model_input_boundary_arguments


class AuditModelInputBoundaryCase(TestCase):
    """真实审计和缓存流程不能发布模型输入变化前的报告。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """执行正式审计进程；独立对端只提供原生传输边界输入。"""
        return subprocess.run

    def get_input_data(self):
        """逐项输入一次完整审计会观察到的原生元数据序列。"""
        yield from model_input_boundary_arguments()

    def get_output_data(self):
        """稳定无模型不建 Graph Session，变更与错误在对应边界拒绝。"""
        yield "MISS", 3, 0
        yield "CHANGED", 2, 1
        yield "CHANGED", 3, 1
        yield "CHANGED", 2, 1
        yield "CHANGED", 3, 2
        yield "ERROR", 1, 0
        yield "ERROR", 2, 0
        yield "ERROR", 3, 0

    def equals(self, expected, actual):
        """检查公开退出、报告与独立协议对端的实际请求计数。"""
        state, reads, sessions = expected
        report = Path(actual.args[actual.args.index("--json-output") + 1])
        peer = json.loads((report.parent / "model-peer.json").read_text())
        if (peer["reads"], peer["sessions"]) != (reads, sessions):
            return False
        output = actual.stdout + actual.stderr
        if state == "MISS":
            return (
                actual.returncode in {0, 3}
                and report.is_file()
                and "scan-snapshot MISS" in output
            )
        if actual.returncode != 2 or report.exists():
            return False
        return (
            "源码快照变化" in output
            if state == "CHANGED"
            else "schema_version" in output
        )
