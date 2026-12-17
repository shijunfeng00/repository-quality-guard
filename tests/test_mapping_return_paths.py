"""用公开审计区分返回字段、可选键和失效路径。"""

import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase


class MappingReturnContractCase(TestCase):
    """用相同源码比较跨文件和本地返回字段。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """运行真实 Audit。"""
        return subprocess.run

    def get_input_data(self):
        """构造同名但不同绑定来源的 get 调用。"""
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "project"
            project.mkdir()
            (project / "source.py").write_text(
                'def remote():\n    return {"required": 1}\n'
            )
            (project / "cases.py").write_text("""from source import remote
from typing import TypedDict

class Schema(TypedDict):
    required: int

def literal():
    return {"required": 1}

def direct():
    return literal().get("required", 0)

def via_local():
    row = literal()
    return row.get("required", 0)

def via_import():
    row = remote()
    return row.get("required", 0)

def both(flag):
    if flag:
        return {"required": 1}
    return {"required": 2}

def all_paths(flag):
    return both(flag).get("required", 0)

def optional(flag):
    if flag:
        return {"required": 1}
    return {}

def some_paths(flag):
    return optional(flag).get("required", 0)

def typed(row: Schema):
    return row.get("required", 0)

def after_write(row: dict):
    row["required"] = 1
    return row.get("required", 0)

def after_delete():
    row = literal()
    del row["required"]
    return row.get("required", 0)

def sparse(pairs, key):
    index = {name: value for name, value in pairs}
    return index.get(key, 0)

def shadow(remote):
    return remote().get("required", 0)

def changed(effect):
    row = remote()
    effect(row)
    return row.get("required", 0)

def alias():
    row = remote()
    second = row
    del second["required"]
    return row.get("required", 0)

def wrong():
    return remote(1).get("required", 0)

def may_fall(flag):
    if flag:
        return {"required": 1}

def incomplete(flag):
    return may_fall(flag).get("required", 0)
""")
            cli = [sys.executable, "scripts/quality_guard.py"]
            yield (
                (
                    cli
                    + [
                        "audit",
                        str(project),
                        "--report-output",
                        str(root / "audit.md"),
                        "--json-output",
                        str(root / "audit.json"),
                    ],
                ),
                {"capture_output": True},
            )
            yield (
                (
                    cli
                    + [
                        "graph",
                        "variable",
                        "--repo",
                        str(project),
                        "--symbol",
                        "via_import",
                        "--variable",
                        "row",
                        "--json",
                    ],
                ),
                {"capture_output": True},
            )

    def get_output_data(self):
        """必有字段报告冗余，开放边界保持审阅，变量查询交付生产者证据。"""
        yield {11, 15, 19, 27, 38, 42}
        yield ("source.py", 18, ["required"], [])

    def equals(self, expected, actual):
        """按公开审计和图查询输出检查字段裁决及来源。"""
        if actual.returncode not in (0, 3):
            return False
        if isinstance(expected, tuple):
            rows = json.loads(actual.stdout)["mapping_returns"]
            return actual.returncode == 0 and [
                (r["path"], r["call_line"], r["required"], r["optional"]) for r in rows
            ] == [expected]
        rows = json.loads(Path(actual.args[-1]).read_text())["scan"]["findings"]
        hard = [r["line"] for r in rows if r["code"] == "QG004"]
        review = {r["line"] for r in rows if r["code"] == "QG026"}
        return (
            sorted(hard) == sorted(expected)
            and not review.intersection(expected | {35})
            and {54, 59, 65, 68, 75} <= review
        )
