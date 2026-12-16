"""已安装命令与源码入口共享的离线行为契约。"""

import io
import json
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from rqgtest import CaseConfig, TestCase
from scripts.rqg import main


class AgentCommandCase(TestCase):
    """帮助与规则查询不依赖当前业务项目。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return main

    def get_input_data(self):
        for command in (
            ["--help"],
            ["graph", "path", "--help"],
            ["rule", "QG195", "QG004", "QG195", "--json"],
            ["rule", "QG9999"],
        ):
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                yield (command, Path(__file__).resolve().parents[1]), {}

    def get_output_data(self):
        yield "rqg verify"
        yield "--to"
        yield ["QG195", "QG004"]
        yield 2

    def equals(self, expected, actual):
        text = sys.stdout.getvalue()
        if expected == 2:
            return actual == 2 and not text and "QG9999" in sys.stderr.getvalue()
        if isinstance(expected, list):
            rows = json.loads(text)["rules"]
            return (
                actual == 0
                and [row["code"] for row in rows] == expected
                and all("规则定义" in row["markdown"] for row in rows)
            )
        return actual == 0 and expected in text
