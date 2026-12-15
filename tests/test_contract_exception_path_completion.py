"""原生已证正常返回可以排除 handler；调用前异常仍须保留该路径。"""

import argparse
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase

from runtime.src.evidence_lookup import add_arguments, execute_query


class ExceptionPathCompletionCase(TestCase):
    """相同未知 handler 只在确有原生不可达证书时不阻断正常完成。"""

    def __init__(self):
        """主进程执行正式入口，保留可校验的标准输出。"""
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """返回公开合同证据操作，不调用内部完成性 Helper。"""
        return execute_query

    def get_input_data(self):
        """仅改变调用前的实参求值，保持相同异常分支和数据交付。"""
        for argument in ("error", "unresolved()", "explode(error)"):
            source = (
                "from typing import TypedDict\n"
                "class Payload(TypedDict):\n    id: int\n"
                'def produce() -> Payload:\n    return {"id": 1}\n'
                "def leaf(value):\n    return 1\n"
                "def explode(error):\n    raise error\n"
                "def bridge(error):\n"
                "    try:\n"
                f"        leaf({argument})\n"
                "    except BaseException:\n"
                "        handler_unknown()\n"
                "    return 1\n"
                "def consume(data: Payload, error):\n"
                "    bridge(error)\n"
                "    return data\n"
                "def run(error):\n    return consume(produce(), error)\n"
            )
            with TemporaryDirectory(
                prefix="rqg-exception-path-completion-"
            ) as directory:
                (Path(directory) / "case.py").write_text(source, encoding="utf-8")
                parser = argparse.ArgumentParser()
                add_arguments(parser)
                arguments = parser.parse_args(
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
                    yield ((arguments,), {})

    def get_output_data(self):
        """正常叶调用闭合；未知求值与确实抛出均无法签正常完成。"""
        yield True
        yield False
        yield False

    def equals(self, expected, actual):
        """核对公开交付后的本地完成性，并保持整程序入口开放。

        Args:
            expected: 该实参求值是否允许原生正常完成证书。
            actual: 正式 Evidence 操作的退出码。

        Returns:
            公开证书与独立期望一致时返回 True。
        """
        if actual != 0:
            return False
        result = json.loads(sys.stdout.getvalue())
        closure = result["coverage"]["usage_closure"]
        controls = [
            certificate["control"]
            for scope in closure["consumer_scopes"]
            for certificate in scope["certificates"]
            if certificate["formal_delivery"] == "PROVEN"
        ]
        if not controls:
            return False
        calls = [
            call for control in controls for call in control.get("call_completion", [])
        ]
        if not calls or any(
            call["caller_evaluation"] != "PROVEN_AT_CALL_POINT" for call in calls
        ):
            return False
        return (
            all((call["normal_completion"] == "PROVEN") is expected for call in calls)
            and all(
                (control["all_local_paths_must"] == "PROVEN") is expected
                for control in controls
            )
            and closure["all_path_must"] == "NOT_PROVEN"
            and closure["whole_program_unused"] == "NOT_PROVEN"
        )
