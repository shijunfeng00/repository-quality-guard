"""QG065 只把真正的属性与字段协议混用作为候选，保留序列操作。"""

import json
from pathlib import Path
import subprocess

from rqgtest import CaseConfig, TestCase
from test_support.field_protocol_inputs import (
    FIELD_PROTOCOL_CASES,
    field_protocol_audit_input,
)


class FieldProtocolBoundaryCase(TestCase):
    """一个公开 normal Audit 同时覆盖八个序列边界与四个真实混用控制。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """执行正式启动器与真实 Git 基线。"""
        return subprocess.run

    def get_input_data(self):
        """所有源码与独立预期来自固定协议语料。"""
        with field_protocol_audit_input() as arguments:
            yield arguments

    def get_output_data(self):
        """保留四个显式写定的正例，覆盖类型遮蔽和参数失效。"""
        yield tuple(
            sorted(case["file"] for case in FIELD_PROTOCOL_CASES if case["qg065"])
        )

    def equals(self, expected, actual):
        """核对完整 QG065 路径集合和同一次 normal 回归账本。"""
        if actual.returncode not in {0, 3}:
            return False
        path = Path(actual.args[actual.args.index("--json-output") + 1])
        if not path.is_file():
            return False
        document = json.loads(path.read_text(encoding="utf-8"))
        findings = document["scan"]["findings"]
        selected = [row for row in findings if row["code"] == "QG065"]
        introduced = [
            row
            for finding in findings
            if finding["code"] == "QG179"
            for row in finding["evidence"]["introduced"]
            if row["code"] == "QG065"
        ]
        return (
            document["audit"]["mode"] == "normal"
            and document["target"]["git_repository"]
            and tuple(sorted(row["path"] for row in selected)) == expected
            and tuple(sorted(row["path"] for row in introduced)) == expected
            and all(row["severity"] == "warning" for row in selected)
            and len(document["scan"]["source_manifest"]["source_paths"])
            == len(FIELD_PROTOCOL_CASES)
        )
