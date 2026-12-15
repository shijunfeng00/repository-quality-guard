"""公开审计保留脚本调用身份和重载声明与实现的区别。"""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase


class ScriptQualityContractCase(TestCase):
    """按真实源码判断重复实现以及短函数的已观察调用次数。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """执行正式审计启动器并读取完整报告。"""
        return subprocess.run

    def get_input_data(self):
        """重载声明、重复实现和别名调用各自有独立语言事实。"""
        sources = (
            (
                "ts",
                "function convert(value: string): string;\n"
                "function convert(value: string) { return value; }\n",
            ),
            (
                "ts",
                "function convert(value: string) { return value; }\n"
                "function convert(value: string) { return value.trim(); }\n",
            ),
            (
                "ts",
                "function leaf(value: number) { return value + 1; }\n"
                "const alias = leaf;\n"
                "function first() { return alias(1); }\n"
                "function second() { return leaf(2); }\n",
            ),
            (
                "ts",
                "function leaf(value: number) { return value + 1; }\n"
                "const alias = leaf;\n"
                "function first() { return alias(1); }\n",
            ),
            (
                "js",
                "function leaf(value) { return value + 1; }\n"
                "const alias = leaf;\n"
                "function first() { return alias(1); }\n"
                "function second() { return leaf(2); }\n",
            ),
        )
        launcher = Path(__file__).resolve().parents[1] / "scripts/quality_guard.py"
        for extension, source in sources:
            with TemporaryDirectory(prefix="rqg-script-quality-") as directory:
                root = Path(directory)
                project = root / "project"
                project.mkdir()
                (project / f"sample.{extension}").write_text(source, encoding="utf-8")
                yield (
                    (
                        [
                            sys.executable,
                            str(launcher),
                            "audit",
                            str(project),
                            "--mode",
                            "ignore-diff",
                            "--json-output",
                            str(root / "audit.json"),
                            "--report-output",
                            str(root / "audit.md"),
                        ],
                    ),
                    {"capture_output": True, "text": True, "check": False},
                )

    def get_output_data(self):
        """两份实现重复；两个已绑定调用超过短函数低调用阈值。"""
        yield 0, [], []
        yield 1, [], []
        yield 0, [], ["alias", "leaf"]
        yield 0, [1], ["alias"]
        yield 0, [], ["alias", "leaf"]

    def equals(self, expected, actual):
        """检查公开发现中的代码、符号和调用证据，不读取内部提取器。"""
        if actual.returncode not in {0, 3}:
            return False
        report_path = Path(actual.args[actual.args.index("--json-output") + 1])
        report = json.loads(report_path.read_text(encoding="utf-8"))
        rows = report["scan"]["findings"]
        duplicate_count = sum(row["code"] == "QG195" for row in rows)
        observed_calls = [
            row["evidence"]["observed_may_calls"]
            for row in rows
            if row["code"] == "QG001" and row["symbol"] == "leaf"
        ]
        wrapper_targets = sorted(
            row["evidence"]["target"]
            for row in rows
            if row["code"] == "QG010" and row["symbol"] in {"first", "second"}
        )
        return (duplicate_count, observed_calls, wrapper_targets) == expected
