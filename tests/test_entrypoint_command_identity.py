"""公开 Audit 区分 QG245 的生产入口、被测命令与输入准备工作。"""

import os
from pathlib import Path

from rqgtest import CaseConfig, TestCase

from scripts.quality_guard import main
from test_support.entrypoint_command_inputs import (
    COMMAND_IDENTITY_MODES,
    REPORT_ENVIRONMENT,
    command_identity_project,
)


class EntrypointCommandIdentityCase(TestCase):
    """提前执行生产入口或同一被测命令命中，独立 git 准备命令不命中。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """由正式 TestUnit 调用本仓公开审计入口。"""
        return main

    def get_input_data(self):
        """五个独立输入不运行样本 Case，只运行对源码的公开审计。"""
        for mode in COMMAND_IDENTITY_MODES:
            with command_identity_project(mode) as root:
                yield (
                    (
                        [
                            "audit", str(root), "--mode", "ignore-diff",
                            "--json-output", str(root / "audit.json"),
                            "--report-output", str(root / "audit.md"),
                        ],
                    ),
                    {},
                )

    def get_output_data(self):
        """只阻断第一、三项的提前执行；第四项仅准备 Git 仓库。"""
        yield True
        yield False
        yield True
        yield False
        yield False

    def equals(self, expected, actual):
        """只比较公开返回码与原始报告中的真实 QG245 位置。"""
        if actual not in {0, 3}:
            return False
        report = Path(os.environ[REPORT_ENVIRONMENT]).read_text(encoding="utf-8")
        rows = [line for line in report.splitlines() if line.startswith("| `QG245` |")]
        return (
            len(rows) == int(expected)
            and all("tests/test_command.py:" in row for row in rows)
            and all("CommandCase.get_input_data" in row for row in rows)
        )
