"""Python 调用图应随真实源码编辑刷新两个方向的可达路径。"""

import argparse
import io
import re
import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase
from runtime.src.evidence_lookup import add_arguments, execute_query


class PythonTraceEditsCase(TestCase):
    """同名函数、跨文件新调用、断边和成环不应互相污染。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return execute_query

    def get_input_data(self):
        parser = argparse.ArgumentParser()
        add_arguments(parser)
        diamond = (
            "def leaf():\n    return 1\n\n"
            "def left():\n    return leaf()\n\n"
            "def right():\n    return leaf()\n\n"
            "def entry():\n    return left() + right()\n"
        )
        cut = diamond.replace("return leaf()", "return 9", 1)
        cycle = cut.replace("return leaf()", "return entry()")
        with TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "-q", directory], check=True)
            for name, body, depth in (
                ("service.py", diamond, 5),
                (
                    "other.py",
                    "def leaf():\n    return 20\n\ndef caller():\n    return leaf()\n",
                    5,
                ),
                (
                    "external.py",
                    "from service import entry\n\ndef client():\n    return entry()\n",
                    5,
                ),
                ("service.py", cut, 5),
                ("service.py", cycle, 1),
                ("service.py", cycle, 5),
                ("external.py", "def client():\n    return 3\n", 5),
            ):
                (root / name).write_text(body, encoding="utf-8")
                subprocess.run(["git", "-C", directory, "add", name], check=True)
                args = parser.parse_args(
                    [
                        "--repo",
                        directory,
                        "--file",
                        "service.py",
                        "--line",
                        "10",
                        "--trace",
                        "--depth",
                        str(depth),
                    ]
                )
                with redirect_stdout(io.StringIO()):
                    yield (args,), {}

    def get_output_data(self):
        direct = (
            "↓1  service.entry → service.left",
            "↓1  service.entry → service.right",
        )
        left = "↓2  service.entry → service.left → service.leaf"
        right = "↓2  service.entry → service.right → service.leaf"
        client = "↑1  external.client → service.entry"
        back = "↑1  service.right → service.entry"
        loop = "service.entry → service.right → service.entry"
        yield (*direct, left, right)
        yield (*direct, left, right)
        yield (*direct, left, right, client)
        yield (*direct, right, client)
        yield (*direct, client, back)
        yield (*direct, client, back, "↑2  " + loop, "↓2  " + loop)
        yield (*direct, back, "↑2  " + loop, "↓2  " + loop)

    def equals(self, expected, actual):
        trace = sys.stdout.getvalue()
        paths = re.findall(r"[↑↓]\d+  [^\n]+?(?=  \S+\.py:\d+)", trace)
        return actual == 0 and sorted(paths) == sorted(expected)
