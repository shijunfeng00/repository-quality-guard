"""公开 Audit 必须拒绝 Graph 执行失败，合法 OPEN 继续产生报告。"""

from __future__ import annotations

import json
import os
from pathlib import Path

from rqgtest import CaseConfig, StatefulTestCase
from scripts.quality_guard import main

from test_support.model_query_failure_fixture import audit_model_query_failure_inputs


class AuditModelQueryFailureCase(StatefulTestCase):
    """固定来源和模型身份，只改变独立 JSONL 对端的执行状态。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """由正式 TestUnit 调用公开 Audit 启动器。"""
        return main

    def get_input_data(self):
        """逐步提供同一仓库的真实扫描与缓存复用输入。"""
        for arguments in audit_model_query_failure_inputs():
            yield None, (arguments,), {}

    def get_output_data(self):
        """执行失败拒绝输出，恢复和合法 OPEN 正常产生报告。"""
        yield from (
            "REPORT",
            "REPORT",
            "REJECT",
            "REPORT",
            "REJECT",
            "REPORT",
            "REJECT",
            "REPORT",
            "REJECT",
            "REPORT",
        )

    def equals(self, expected, actual):
        """检查公开退出码、失败时无报告、恢复后返回真实结果。"""
        log = Path(os.environ["RQG_MODEL_QUERY_LOG"]).read_text(encoding="utf-8")
        report = Path(os.environ["RQG_MODEL_QUERY_REPORT"])
        markers = [
            line.split("scan-snapshot ", 1)[1].split(":", 1)[0]
            for line in log.splitlines()
            if "scan-snapshot " in line
        ]
        if expected == "REJECT":
            return (
                actual == 2
                and "拒绝复用审计缓存" in log
                and not markers
                and not report.exists()
            )
        if expected != "REPORT" or actual not in {0, 3} or not report.is_file():
            return False
        document = json.loads(report.read_text(encoding="utf-8"))
        return document["audit"]["mode"] == "normal" and isinstance(
            document["scan"]["findings"], list
        )
