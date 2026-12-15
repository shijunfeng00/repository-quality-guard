"""公开消费者运行时账本只排除原生证实不可达的局部调用。"""

import argparse
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase
from runtime.src.evidence_lookup import add_arguments, execute_query


class ConsumerRuntimeScopeCase(TestCase):
    """死调用不污染本地运行时账本，活调用必须保持开放。"""

    def __init__(self):
        """采用主进程执行策略，以便读取正式入口的标准输出。"""
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """返回公开 Evidence 查询入口，由 TestUnit 负责调用。"""
        return execute_query

    def get_input_data(self):
        """提供调用位于 return 前后的两个独立源码输入。"""
        fixtures = (
            Path(__file__).resolve().parents[1]
            / "test_support/fixtures/contract_consumer_runtime_scope"
        )
        for filename in ("unreachable_call.txt", "reachable_call.txt"):
            with TemporaryDirectory(prefix="rqg-consumer-runtime-") as directory:
                (Path(directory) / "case.py").write_bytes(
                    (fixtures / filename).read_bytes()
                )
                parser = argparse.ArgumentParser()
                add_arguments(parser)
                args = parser.parse_args(
                    [
                        "--contract-evidence",
                        "--repo",
                        directory,
                        "--symbol",
                        "case.consume",
                        "--file",
                        "case.py",
                    ]
                )
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    yield ((args,), {})

    def get_output_data(self):
        """死点调用允许本地账本闭合，活点未知调用保持开放。"""
        yield True
        yield False

    def equals(self, expected, actual):
        """核对查询退出码、真实交付和公开运行时账本。

        Args:
            expected: 当前输入的账本闭合期望。
            actual: 正式 Evidence 入口返回的退出码。

        Returns:
            交付存在、本地账本符合期望且整程序仍开放时返回 True。
        """
        if actual != 0:
            return False
        closure = json.loads(sys.stdout.getvalue())["coverage"]["usage_closure"]
        certificates = [
            cert
            for scope in closure["consumer_scopes"]
            for cert in scope["certificates"]
        ]
        if not certificates or any(
            cert["formal_delivery"] != "PROVEN" for cert in certificates
        ):
            return False
        ledgers = [cert["negative_certificate"] for cert in certificates]
        return (
            closure["whole_program_unused"] == "NOT_PROVEN"
            and closure["all_path_must"] == "NOT_PROVEN"
            and all(
                ledger["consumer_has_no_explicit_call_sites"] is False
                for ledger in ledgers
            )
            and all(
                ledger["consumer_runtime_execution_account_closed"] is expected
                for ledger in ledgers
            )
        )
