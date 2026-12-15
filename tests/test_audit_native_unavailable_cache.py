"""原生程序不可用时，公开 Audit 保留源码审计并绕过完整报告缓存。"""

import json
from pathlib import Path
import subprocess

from rqgtest import CaseConfig, TestCase

from test_support.model_cache_fixture import audit_model_cache_inputs


class AuditNativeUnavailableCacheCase(TestCase):
    """同一仓库连续审计均声明 UNKNOWN，不能伪造空模型后的缓存命中。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """通过正式 Audit 启动器执行真实扫描、基线比较及报告输出。"""
        return subprocess.run

    def get_input_data(self):
        """复用有效配置及稳定 Git 输入，只让原生可执行文件缺失。"""
        for arguments, keywords in audit_model_cache_inputs("unchanged"):
            command = arguments[0]
            output = Path(command[command.index("--json-output") + 1])
            keywords["env"]["RQG_GRAPH_CLI"] = str(output.parent / "missing-native")
            yield arguments, keywords

    def get_output_data(self):
        """缺少原生身份时，两次完整审计均不能读写可复用扫描快照。"""
        yield "BYPASS"
        yield "BYPASS"

    def equals(self, expected, actual):
        """以公开缓存回执、真实 normal 报告及 UNKNOWN 说明验收。"""
        if actual.returncode not in {0, 3}:
            return False
        command = actual.args
        output = Path(command[command.index("--json-output") + 1])
        markdown = Path(command[command.index("--report-output") + 1])
        if not output.is_file() or not markdown.is_file():
            return False
        document = json.loads(output.read_text(encoding="utf-8"))
        markers = [
            line.split("scan-snapshot ", 1)[1].split(":", 1)[0]
            for line in actual.stdout.splitlines()
            if "scan-snapshot " in line
        ]
        return (
            markers == [expected]
            and document["target"]["git_repository"]
            and document["audit"]["mode"] == "normal"
            and document["scan"]["baseline"] is not None
            and any(
                "Native Graph CLI 不可用" in note and "UNKNOWN" in note
                for note in document["scan"]["scope_notes"]
            )
        )
