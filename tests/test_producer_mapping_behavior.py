"""在公开报告中核对必有返回键及可缺失、重绑、开放来源。"""

from pathlib import Path
import subprocess
import sys
import tempfile
import json
from rqgtest import TestCase, CaseConfig


class ProducerMappingCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "project"
            root.mkdir()
            (root / "example.py").write_text("""def produce():
    return {"a": 1}

def consume():
    row = produce()
    return row.get("a", 0)

def immediate():
    return produce().get("a", 0)

def external(client):
    return client.search().get("chunk_id", -1)

def shadow(produce):
    return produce().get("a", 0)

def altered():
    data = produce()
    data.pop("a")
    return data.get("a", 0)

def flexible(flag):
    if flag:
        return {"a": 1}
    return {}

def legitimate(flag):
    return flexible(flag).get("a", 0)

def direct():
    return produce()["a"]
""")
            yield (
                (
                    [
                        sys.executable,
                        "scripts/quality_guard.py",
                        "audit",
                        str(root),
                        "--json-output",
                        tmp + "/audit.json",
                        "--report-output",
                        tmp + "/audit.md",
                    ],
                ),
                {"capture_output": True},
            )

    def get_output_data(self):
        yield {6, 9}

    def equals(self, expected, actual):
        if actual.returncode not in (0, 3):
            return False
        rows = json.loads(Path(actual.args[-3]).read_text())["scan"]["findings"]
        hard = [r["line"] for r in rows if r["code"] == "QG004"]
        reviews = [
            r["line"]
            for r in rows
            if r["code"] == "QG026" and r["evidence"].get("semantic_review_required")
        ]
        return (
            sorted(hard) == sorted(expected)
            and 12 in reviews
            and not expected.intersection(reviews)
        )
