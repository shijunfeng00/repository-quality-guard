"""跨独立 Audit 验证 CSS 内容复用、重复声明全局账本与外部读集边界。"""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase


class CssContentReuseCase(TestCase):
    """使用真实 Node parser 与公开 Audit，检查源码变化前后的工作量和发现。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """由 TestUnit 执行正式审计进程。"""
        return subprocess.run

    def get_input_data(self):
        """逐次冻结真实文件，独立保存 V8 执行证据和完整机器报告。"""
        launcher = Path(__file__).resolve().parents[1] / "scripts/quality_guard.py"
        with TemporaryDirectory(prefix="rqg-css-reuse-") as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            block = "color:red; padding:1px; margin:2px;"
            (project / "a.css").write_text(f".a {{{block}}}\n", encoding="utf-8")
            (project / "b.css").write_text(f".b {{{block}}}\n", encoding="utf-8")
            (project / "c.css").write_text(".c {color:blue;}\n", encoding="utf-8")
            for stage in (
                "cold",
                "warm",
                "edit",
                "rename",
                "corruption",
                "map",
                "map-warm",
            ):
                if stage == "edit":
                    (project / "b.css").write_text(
                        f".b {{{block.replace('red', 'tan')}}}\n", encoding="utf-8"
                    )
                elif stage == "rename":
                    (project / "a.css").rename(project / "renamed.css")
                elif stage == "corruption":
                    for entry in (root / "cache/css-content").glob("*.json"):
                        entry.write_text("truncated", encoding="utf-8")
                elif stage == "map":
                    (project / "map.css").write_text(
                        ".map {color:orange;} /*# sourceMappingURL=outside.css.map */\n",
                        encoding="utf-8",
                    )
                coverage = root / stage
                coverage.mkdir()
                environment = dict(os.environ)
                environment.pop("NODE_OPTIONS", None)
                environment["REPO_QUALITY_GUARD_CACHE_DIR"] = str(root / "cache")
                environment["NODE_V8_COVERAGE"] = str(coverage)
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
                            str(coverage / "audit.json"),
                            "--report-output",
                            str(coverage / "audit.md"),
                        ],
                    ),
                    {"capture_output": True, "text": True, "env": environment},
                )

    def get_output_data(self):
        """相同声明应为 Info；改动一文件后消失，内容重命名不重新解析。"""
        yield 3, ["a.css::.a", "b.css::.b"]
        yield 0, ["a.css::.a", "b.css::.b"]
        yield 1, []
        yield 0, []
        yield 3, []
        yield 1, []
        yield 1, []

    def equals(self, expected, actual):
        """核对独立规则 Oracle，并由 V8 计数真实 parseCss 入口而非推算缓存命中。"""
        if actual.returncode not in {0, 3}:
            return False
        report_path = Path(actual.args[actual.args.index("--json-output") + 1])
        findings = json.loads(report_path.read_text(encoding="utf-8"))["scan"][
            "findings"
        ]
        duplicates = [row for row in findings if row["code"] == "QG201"]
        if any(
            row["code"] == "QG000" or row["severity"] != "info" for row in duplicates
        ):
            return False
        members = [
            member for row in duplicates for member in row["evidence"]["members"]
        ]
        count = 0
        observed = False
        for coverage in report_path.parent.glob("coverage-*.json"):
            for script in json.loads(coverage.read_text(encoding="utf-8"))["result"]:
                if script["url"].endswith("/multilang_parser.js"):
                    for function in script["functions"]:
                        if function["functionName"] == "parseCss":
                            observed = True
                            count += function["ranges"][0]["count"]
        return (
            observed
            and (count, members) == expected
            and not any(row["code"] == "QG000" for row in findings)
        )
