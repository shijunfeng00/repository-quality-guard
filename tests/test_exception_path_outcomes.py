"""公开 Audit 对异常路径的分支、词法所有权和哨兵返回进行独立对照。"""

import hashlib
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase

from test_support.quality_claim_inputs import quality_claim_command

from test_support.exception_path_inputs import SOURCE


class ExceptionPathOutcomesCase(TestCase):
    """独立源码对照通过官方审计入口和只读 Verify，旧 Case 不受修改。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """由 TestUnit 调用官方启动器。"""
        return subprocess.run

    def get_input_data(self):
        """建立固定 Git 基线和真实变更，保留完整报告供比较。"""
        with TemporaryDirectory(prefix="rqg-handler-path-") as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            sample = project / "sample.py"
            sample.write_text('"""固定基线。"""\n', encoding="utf-8")
            for command in (
                ["git", "init", "-q"],
                ["git", "add", "sample.py"],
                [
                    "git",
                    "-c",
                    "user.name=RQG",
                    "-c",
                    "user.email=rqg@example.invalid",
                    "-c",
                    "commit.gpgsign=false",
                    "commit",
                    "-qm",
                    "baseline",
                ],
            ):
                subprocess.run(command, cwd=project, check=True, capture_output=True)
            sample.write_text(SOURCE, encoding="utf-8")
            yield quality_claim_command(root, "audit")
            yield quality_claim_command(root, "verify")

    def get_output_data(self):
        """正反例集合由 Python 异常与分支语义独立确定。"""
        yield "audit"
        yield "verify"

    def equals(self, expected, actual):
        """审计必须保留两类 Finding 和原始源码证据，未审答卷不能假通过。"""
        if expected == "verify":
            return actual.returncode == 3 and "verify ACCEPT" not in actual.stdout
        report = Path(actual.args[actual.args.index("--report-output") + 1])
        if actual.returncode not in {0, 3} or not report.is_file():
            print(actual.stderr)
            return False
        scan = json.loads(report.with_suffix(".json").read_text())["scan"]
        logged = {
            row["symbol"].split(".")[-1]
            for row in scan["findings"]
            if row["code"] == "QG048"
        }
        returned = [row for row in scan["findings"] if row["code"] == "QG214"]
        if logged != {"nested_raise", "split_raise", "loop_continue", "loop_break"} or {
            row["symbol"] for row in returned
        } != {"logged_sentinel", "direct_sentinel"}:
            print(logged, returned)
            return False
        digest = hashlib.sha256(SOURCE.encode()).hexdigest()
        logged_return = next(
            row for row in returned if row["symbol"] == "logged_sentinel"
        )
        return (
            all(row["evidence"]["source_sha256"] == digest for row in returned)
            and logged_return["evidence"]["outcome"] == "return"
            and logged_return["evidence"]["fallback"] == "None"
            and SOURCE.splitlines()[logged_return["line"] - 1].strip() == "return None"
            and SOURCE.splitlines()[
                logged_return["evidence"]["log_lines"][0] - 1
            ].strip()
            == 'print("failed")'
            and "QG214" in report.read_text()
        )
