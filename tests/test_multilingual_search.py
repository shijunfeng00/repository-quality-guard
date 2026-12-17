"""公开 CLI 的多语言查询与提示。"""

import io
import json
import sys
import tempfile
import subprocess
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path

from rqgtest import CaseConfig, TestCase
from scripts.rqg import main


class MultilingualSearchCase(TestCase):
    """一次调用检索多个独立声明，重复的查询不能增加权重。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return main

    def get_input_data(self):
        source = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "project"
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            (root / "shop.py").write_text(
                'def first():\n    """订单金额"""\n    return 1\n'
                "def orderTotal():\n    return 2\n"
                'def third():\n    """Доставка"""\n    return 3\n',
                encoding="utf-8",
            )
            flags = [
                "--repo",
                str(root),
                "--output",
                str(Path(tmp) / "catalog"),
                "--json",
            ]
            queries = ["订单金额", "orderTotal", "доставка"]
            for args in (
                ["--help"],
                ["search", "--help"],
                ["search", *queries, *flags],
                ["search", *queries, "orderTotal", *flags],
                ["search", "订单", " ", *flags],
            ):
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    yield (["api", *args], source), {}

    def get_output_data(self):
        yield "多语言"
        yield "多语言"
        yield False
        yield True
        yield "invalid"

    def equals(self, expected, actual):
        text = sys.stdout.getvalue()
        if expected == "invalid":
            return actual == 2
        if expected == "多语言":
            return actual == 0 and expected in text and "order amount" in text
        if actual != 0:
            return False
        doc = json.loads(text)
        hits = doc["hits"]
        return (
            doc["metrics"]["cache_hit"] is expected
            and len(hits) == 3
            and hits[0]["record"]["symbol"] == "shop.orderTotal"
            and {x["record"]["symbol"] for x in hits}
            == {"shop.first", "shop.orderTotal", "shop.third"}
            and all(x["score"] == 1 / 61 for x in hits)
        )
