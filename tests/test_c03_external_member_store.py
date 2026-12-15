"""Keep external API identity open when authored code replaces its member."""

import json
import subprocess
import sys

from rqgtest import CaseConfig, TestCase
from scripts.quality_guard import main
from test_support.native_schema_support import audit_workspace, audit_workspace_root


class ExternalMemberStoreCase(TestCase):
    """Direct and aliased writes are distinct from writes to another member."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """由 TestUnit 调用公开 Audit；输入准备仅运行独立 CPython。"""
        return main

    def get_input_data(self):
        for mutation in (None, "direct", "aliased", "same_line"):
            with audit_workspace() as root:
                project = root / "project"
                project.mkdir()
                source = """import subprocess as process
import time as clock

def replacement(arguments, **kwargs):
    return arguments

def direct():
    return process.run(["direct"])

def aliased():
    alias = process
    return alias.run(["alias"])

def known():
    process.unrelated = replacement
    return process.run(["known"])

async def unaffected():
    return clock.sleep(0)
"""
                if mutation == "same_line":
                    source = source.replace(
                        "    alias = process",
                        "    alias = process; alias.run = replacement",
                    )
                elif mutation is not None:
                    receiver, argument = (
                        ("process", "direct")
                        if mutation == "direct"
                        else ("alias", "alias")
                    )
                    original_call = f'    return {receiver}.run(["{argument}"])'
                    source = source.replace(
                        original_call,
                        f"    {receiver}.run = replacement\n{original_call}",
                    )
                if mutation is not None:
                    function, argument = (
                        ("direct", "direct")
                        if mutation == "direct"
                        else ("aliased", "alias")
                    )
                    source += f"""
if __name__ == "__main__":
    original = process.run
    try:
        assert {function}() == ["{argument}"]
    finally:
        process.run = original
"""
                (project / "owner.py").write_text(source, encoding="utf-8")
                (project / "independent.py").write_text(
                    """import requests as request_module
import httpx as alternate

def substitute(address):
    return address

def touched():
    request_module.get = substitute
    return request_module.get("local")

def other_module():
    return alternate.get("https://example.invalid")
""",
                    encoding="utf-8",
                )
                output = root / "findings.json"
                subprocess.run([sys.executable, str(project / "owner.py")], check=True)
                yield (
                    (
                        [
                            "audit",
                            str(project),
                            "--json-output",
                            str(output),
                            "--report-output",
                            str(output.with_suffix(".md")),
                        ],
                    ),
                    {},
                )

    def get_output_data(self):
        preserved = {("QG054", "other_module"), ("QG055", "unaffected")}
        yield preserved | {("QG053", "direct"), ("QG053", "known")}
        yield preserved
        yield preserved
        yield preserved

    def equals(self, expected, actual):
        if actual not in {0, 3}:
            return False
        output = audit_workspace_root() / "findings.json"
        rows = [
            (row["code"], row["symbol"])
            for row in json.loads(output.read_text(encoding="utf-8"))["scan"][
                "findings"
            ]
            if row["code"] in {"QG053", "QG054", "QG055"}
        ]
        if not (len(rows) == len(expected) and set(rows) == expected):
            return False
        return True
