"""Public Audit tests conservative N06 receiver ownership at exact sites."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase


class ReceiverOwnershipCase(TestCase):
    """Unrebound own receiver is distinct from external, inherited and static."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        with TemporaryDirectory(prefix="rqg-qg149-owner-") as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            (project / "sample.py").write_text(
                "class Box:\n"
                "    def __init__(receiver):\n"
                "        old = receiver.__token\n"
                "        receiver.__token = 1\n"
                "class Rebound:\n"
                "    def __init__(receiver):\n"
                "        receiver = object()\n"
                "        receiver._secret = 1\n"
                "class External:\n"
                "    def __init__(receiver, other):\n"
                "        other._secret = 1\n"
                "class Base:\n"
                "    def __init__(self): self._inherited = 1\n"
                "class Child(Base):\n"
                "    def __init__(receiver): receiver._inherited = 1\n"
                "class Static:\n"
                "    @staticmethod\n"
                "    def f(receiver): receiver._secret = 1\n"
                "class Pattern:\n"
                "    def __init__(receiver, value):\n"
                "        match value:\n"
                "            case receiver: receiver._secret = 1\n"
                "class Nested:\n"
                "    def __init__(receiver):\n"
                "        def rebind():\n"
                "            nonlocal receiver\n"
                "            receiver = object()\n"
                "        rebind()\n"
                "        receiver._secret = 1\n"
                "class Foreign:\n"
                "    _private = 1\n"
                "class Borrowed:\n"
                "    def read(target): return target._private\n"
                "observed = Borrowed.read(Foreign())\n"
                "class Direct:\n"
                "    def assign(target): target._private = 1\n"
                "    def read(target): return target._private\n",
                encoding="utf-8",
            )
            report = root / "audit.json"
            cmd = [
                sys.executable,
                str(Path(__file__).resolve().parents[1] / "scripts/quality_guard.py"),
                "audit",
                str(project),
                "--json-output",
                str(report),
                "--report-output",
                str(root / "audit.md"),
            ]
            yield ((cmd,), {"capture_output": True, "text": True, "check": False})

    def get_output_data(self):
        yield True

    def equals(self, expected, actual):
        if actual.returncode not in {0, 3}:
            return False
        path = Path(actual.args[actual.args.index("--json-output") + 1])
        rows = json.loads(path.read_text(encoding="utf-8"))["scan"]["findings"]
        qg149 = {row["line"] for row in rows if row["code"] == "QG149"}
        qg210 = {row["line"] for row in rows if row["code"] == "QG210"}
        return qg149 == {8, 11, 15, 18, 22, 29, 33} and 3 in qg210
