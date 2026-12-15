"""Public QG033 alias receipts retain exact native source-bound identity."""

from __future__ import annotations
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from rqgtest import CaseConfig, TestCase


class NativeBoolAliasReceiptCase(TestCase):
    """Differentiate exact alias, original formal and a rebound value."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        with TemporaryDirectory(prefix="rqg-native-bool-alias-") as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            (project / "sample.py").write_text(
                "import builtins as native\n\n"
                "def direct(value=True):\n    return native.bool(value)\n\n"
                "def alias(value=True):\n    forwarded = value\n    return native.bool(forwarded)\n\n"
                "def rebound(value=True):\n    value = 0\n    return native.bool(value)\n\n"
                "def overwritten(value):\n    forwarded = value\n    forwarded = 0\n    return native.bool(forwarded)\n\n"
                "def conditional(value, flag):\n    forwarded = value\n    if flag: forwarded = 0\n    return native.bool(forwarded)\n\n"
                "def shadow(value, bool):\n    return bool(value)\n",
                encoding="utf-8",
            )
            command = [
                sys.executable,
                str(Path(__file__).resolve().parents[1] / "scripts/quality_guard.py"),
                "audit",
                str(project),
                "--json-output",
                str(root / "audit.json"),
                "--report-output",
                str(root / "audit.md"),
            ]
            yield ((command,), {"capture_output": True, "text": True, "check": False})
            unavailable = os.environ.copy()
            unavailable["RQG_GRAPH_CLI"] = "/rqg-test-no-native-cli"
            yield (
                (command,),
                {
                    "capture_output": True,
                    "text": True,
                    "check": False,
                    "env": unavailable,
                },
            )

    def get_output_data(self):
        yield ({"direct", "alias", "rebound"}, True)
        yield ({"direct", "rebound"}, False)

    def equals(self, expected, actual):
        if actual.returncode not in {0, 3}:
            return False
        report = Path(actual.args[actual.args.index("--json-output") + 1])
        rows = {
            row["symbol"]: row
            for row in json.loads(report.read_text(encoding="utf-8"))["scan"][
                "findings"
            ]
            if row["code"] == "QG033"
        }
        names, native = expected
        if set(rows) != names:
            return False
        if not native:
            return all(
                "native_boolean_call" not in row["evidence"]
                and "native_boolean_alias_flow" not in row["evidence"]
                for row in rows.values()
            )
        direct = rows["direct"]["evidence"]
        alias = rows["alias"]["evidence"]
        rebound = rows["rebound"]["evidence"]
        receipt = alias.get("native_boolean_alias_flow", {})
        return (
            "native_boolean_call" in direct
            and receipt.get("formal", {}).get("name") == "value"
            and receipt.get("operand") == "forwarded"
            and receipt.get("source_snapshot_sha256")
            and receipt.get("provider_run_sha256")
            and "native_boolean_call" not in rebound
            and "native_boolean_alias_flow" not in rebound
        )
