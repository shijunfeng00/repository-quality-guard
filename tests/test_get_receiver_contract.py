"""用公开审计区分无键消费协议、未知接收者和内部必需字段。"""

import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase


class GetReceiverContractCase(TestCase):
    """真实队列生产者、局部别名和接收者改写必须分别判断。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """运行真实 Audit。"""
        return subprocess.run

    def get_input_data(self):
        """构造同名但不同绑定来源的 get 调用。"""
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "project"
            project.mkdir()
            (project / "consumer.py").write_text(
                """import queue as channel
from queue import Queue as Buffer

class Worker:
    def __init__(self):
        self.inbox: channel.Queue[int] = channel.Queue()
    def read(self):
        return self.inbox.get(timeout=1)

def consume():
    data = Buffer()
    return data.get(timeout=2)

def unknown(data):
    return data.get(timeout=1)

def shadow(Buffer):
    data = Buffer()
    return data.get(timeout=2)

def changed(other):
    data = Buffer()
    data = other
    return data.get("field")

def producer():
    return {"field": 3}

def required():
    return producer().get("field", 0)
""",
                encoding="utf-8",
            )
            command = [
                sys.executable,
                str(Path(__file__).resolve().parents[1] / "scripts/quality_guard.py"),
                "audit",
                str(project),
                "--report-output",
                str(root / "review.md"),
                "--json-output",
                str(root / "facts.json"),
            ]
            yield ((command,), {"capture_output": True, "text": True})

    def get_output_data(self):
        """真实队列无候选，未知、遮蔽和重新赋值保留，必需字段阻断。"""
        yield {"QG026": [15, 19, 24], "QG004": [30]}

    def equals(self, expected, actual):
        """按完整规则行集合检查，拒绝扫描故障。"""
        if actual.returncode not in (0, 3):
            return False
        rows = json.loads(Path(actual.args[-1]).read_text())["scan"]["findings"]
        return {
            code: sorted(row["line"] for row in rows if row["code"] == code)
            for code in expected
        } == expected
