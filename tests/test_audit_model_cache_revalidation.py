"""每轮审计都应识别模型配置失效及恢复。"""

import json
from pathlib import Path
import subprocess

from rqgtest import CaseConfig, StatefulTestCase

from test_support.model_cache_fixture import audit_model_cache_inputs


class AuditModelCacheRevalidationCase(StatefulTestCase):
    """真实 Audit/Graph 路径验证有效、失效和恢复，不替换原生结果。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """让 TestUnit 启动真实公开 Audit 命令。"""
        return subprocess.run

    def get_input_data(self):
        """保留三个原序列，各自持有独立仓库和缓存目录。"""
        for mode in ("unchanged", "invalid_after_cached", "restore_after_rejection"):
            for arguments, keywords in audit_model_cache_inputs(mode):
                yield None, arguments, keywords

    def get_output_data(self):
        """合法配置必须产出本次报告，错误配置必须被拒绝。"""
        yield from ("REPORT", "REPORT")
        yield from ("REPORT", "REPORT", "REJECTED_CONFIG")
        yield from ("REPORT", "REJECTED_CONFIG", "REPORT")

    def equals(self, expected, actual):
        """核验配置诊断和本轮产出的报告，不绑定内部缓存策略。"""
        path = Path(actual.args[actual.args.index("--json-output") + 1])
        if expected == "REJECTED_CONFIG":
            return (
                actual.returncode not in {0, 3}
                and "schema_version" in (actual.stdout + actual.stderr)
                and not path.exists()
            )
        if actual.returncode not in {0, 3} or not path.is_file():
            return False
        report = json.loads(path.read_text(encoding="utf-8"))
        return report["audit"]["mode"] == "normal" and isinstance(
            report["scan"]["findings"], list
        )
