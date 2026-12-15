"""Task 调度 不自动免除 QG001/013/168 的结构审查候选。"""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from rqgtest import CaseConfig, TestCase
from test_support.task_helper_policy_fixture import checked_task_policy_project


class CheckedTaskHelperPolicyCase(TestCase):
    """正例、精确别名、取消和构造/交付反例使用原始业务源码。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """Audit 由正式 TestUnit 直接运行公开 CLI。"""
        return subprocess.run

    def get_input_data(self):
        """每个固定项目依次进入 Graph 与 Audit，保留原有输入与命令。"""
        command = Path(__file__).resolve().parents[1] / "scripts/quality_guard.py"
        for case in (
            "direct",
            "alias",
            "import_alias",
            "cancel",
            "missing_argument",
            "rebound",
            "explicit_loop",
        ):
            with (
                checked_task_policy_project(case) as root,
                TemporaryDirectory(prefix="rqg-task-policy-") as directory,
            ):
                yield (
                    (
                        [
                            sys.executable,
                            str(command),
                            "audit",
                            str(root),
                            "--diff-base",
                            "HEAD",
                            "--json-output",
                            str(Path(directory) / "audit.json"),
                            "--report-output",
                            str(Path(directory) / "audit.md"),
                        ],
                    ),
                    {
                        "capture_output": True,
                        "text": True,
                        "check": False,
                        "timeout": 120,
                    },
                )

    def get_output_data(self):
        for _ in range(7):
            yield True

    def equals(self, expected, actual):
        """保留原 Audit 行为要求。"""
        if actual.returncode not in {0, 3}:
            return False
        output = Path(actual.args[actual.args.index("--json-output") + 1])
        if not output.is_file():
            return False
        findings = json.loads(output.read_text(encoding="utf-8"))["scan"][
            "findings"
        ]
        leaf = [
            row
            for row in findings
            if row["code"] == "QG001" and row["symbol"].endswith("._leaf")
        ]
        owners = [
            row
            for row in findings
            if row["code"] == "QG013" and row["path"].endswith("app/sample.py")
        ]
        chains = [
            row
            for row in findings
            if row["code"] == "QG168" and row["symbol"].endswith("._root")
        ]
        return (
            len(leaf) == 1
            and len(owners) == 1
            and owners[0]["evidence"]["ephemeral_helpers"] == 5
            and len(chains) == 1
            and all("async_usage" not in row["evidence"] for row in leaf + owners)
            and "async_usage"
            not in chains[0]["evidence"]["usage"][leaf[0]["symbol"]]
        )
