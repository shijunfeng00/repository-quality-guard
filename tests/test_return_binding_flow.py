"""Use public Audit to test field propagation through a verified import."""

import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase


class ReturnBindingFlowCase(TestCase):
    """Independent statements preserve ownership, a later rebinding invalidates it."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """Invoke the installed audit entry."""
        return subprocess.run

    def get_input_data(self):
        """Exercise optional exits, alias writes and module rebindings."""
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "src"
            project.mkdir()
            (project / "items.py").write_text(
                """def make(flag):
    if flag:
        return {"id": None, "title": "sample"}
    return {"id": 1}
"""
            )
            (project / "client.py").write_text(
                """import items

def load(flag):
    row = items.make(flag)
    fallback = 2
    return row.get("id", 0)

def optional(flag):
    row = items.make(flag)
    return row.get("title", "")

def mutation(flag):
    row = items.make(flag)
    row.clear()
    return row.get("id", 0)
"""
            )
            (project / "rebound.py").write_text(
                """from items import make

def read():
    return make(True).get("id", 0)

make = lambda flag: {}
"""
            )
            command = [
                sys.executable,
                "scripts/quality_guard.py",
                "audit",
                str(project),
                "--report-output",
                str(root / "audit.md"),
                "--json-output",
                str(root / "audit.json"),
            ]
            yield ((command,), {"capture_output": True})

    def get_output_data(self):
        """Only the intact read is redundant; mutation and rebinding stay open."""
        yield {
            ("client.py", 6, "QG004"),
            ("client.py", 15, "QG026"),
            ("rebound.py", 4, "QG026"),
        }

    def equals(self, expected, actual):
        """Compare exact file, line and rule triples."""
        if actual.returncode not in (0, 3):
            return False
        rows = json.loads(Path(actual.args[-1]).read_text())["scan"]["findings"]
        return {
            (r["path"], r["line"], r["code"])
            for r in rows
            if r["code"] in {"QG004", "QG026"}
        } == expected
