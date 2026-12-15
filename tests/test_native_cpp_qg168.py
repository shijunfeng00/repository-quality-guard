"""Public Audit consumes native-confirmed C++ one-shot call chains."""

from __future__ import annotations
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from rqgtest import CaseConfig, TestCase
from scripts.quality_guard import main


class NativeCppOneShotCase(TestCase):
    """The frozen source snapshot distinguishes one from two call sites."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return main

    def get_input_data(self):
        for (
            duplicate,
            native_available,
            changed,
            _missing_db,
            open_baseline,
            new_path,
        ) in (
            (False, True, False, False, False, False),
            (True, True, False, False, False, False),
            (False, False, False, False, False, False),
            (False, True, True, False, False, False),
            (False, True, False, False, True, False),
            (False, True, False, False, False, True),
            (False, True, False, True, False, False),
        ):
            with TemporaryDirectory(prefix="rqg-native-cpp-chain-") as directory:
                root = Path(directory)
                source = (
                    "static int _third(int x) { return x + 1; }\n"
                    "static int _second(int x) { return _third(x); }\n"
                    "static int _first(int x) { return _second(x); }\n"
                    "int entry(int x) { return _first(x); }\n"
                )
                if duplicate:
                    source = source.replace(
                        "return _first(x);", "_first(x); return _first(x);"
                    )
                committed = (
                    source.replace("return _first(x);", "_first(x); return _first(x);")
                    if changed
                    else source
                )
                (root / "main.cpp").write_text(committed, encoding="utf-8")
                if open_baseline:
                    (root / "main.cpp").write_text(
                        committed + "static int _third(double x) { return 0; }\n",
                        encoding="utf-8",
                    )
                if new_path:
                    (root / "main.cpp").unlink()
                    (root / "README.md").write_text("fixture", encoding="utf-8")
                for args in (
                    ["git", "init", "-q"],
                    ["git", "config", "user.email", "rqg-fixture@example.invalid"],
                    ["git", "config", "user.name", "RQG Fixture"],
                    ["git", "add", "-A"],
                    ["git", "commit", "-qm", "fixture"],
                ):
                    subprocess.run(args, cwd=root, check=True, capture_output=True)
                if changed or new_path:
                    (root / "main.cpp").write_text(source, encoding="utf-8")
                if open_baseline:
                    (root / "main.cpp").write_text(source, encoding="utf-8")
                report = root / "audit.json"
                cmd = [
                    "audit",
                    str(root),
                    "--diff-base",
                    "HEAD",
                    "--json-output",
                    str(report),
                    "--report-output",
                    str(root / "audit.md"),
                ]
                previous_report = os.environ.get("RQG_ACTIVE_BEHAVIOR_REPORT")
                previous_cli = os.environ.get("RQG_GRAPH_CLI")
                os.environ["RQG_ACTIVE_BEHAVIOR_REPORT"] = str(report)
                if not native_available:
                    os.environ["RQG_GRAPH_CLI"] = "/rqg-test-absent-native-cli"
                try:
                    yield ((cmd,), {})
                finally:
                    if previous_report is None:
                        del os.environ["RQG_ACTIVE_BEHAVIOR_REPORT"]
                    else:
                        os.environ["RQG_ACTIVE_BEHAVIOR_REPORT"] = previous_report
                    if previous_cli is None:
                        os.environ.pop("RQG_GRAPH_CLI", None)
                    else:
                        os.environ["RQG_GRAPH_CLI"] = previous_cli

    def get_output_data(self):
        yield (True, False, "CERTIFIED", False)
        yield (False, False, None, False)
        yield (False, False, None, False)
        yield (True, True, "CERTIFIED", False)
        yield (True, False, "UNKNOWN", False)
        yield (True, True, "ABSENT", False)
        yield (True, False, "CERTIFIED", True)

    def equals(self, expected, actual):
        if actual not in {0, 3}:
            return False
        report = Path(os.environ["RQG_ACTIVE_BEHAVIOR_REPORT"])
        scan = json.loads(report.read_text(encoding="utf-8"))["scan"]
        rows = scan["findings"]
        matches = [row for row in rows if row["code"] == "QG168"]
        expected_chain, expected_gate, expected_status, require_coverage_hint = expected
        if any(row["code"] == "QG208" for row in rows):
            return False
        coverage = scan["multilang_summary"]
        if require_coverage_hint and (
            coverage["cpp_missing_native_build_contracts"] != 1
            or coverage["cpp_missing_build_paths"] != ["main.cpp"]
            or coverage["cpp_semantic_coverage"] != "NOT_MEASURED"
        ):
            return False
        if (
            expected_status
            and scan["baseline"]["native_cpp_qg168_coverage"].get("main.cpp")
            != expected_status
        ):
            return False
        if (
            bool(matches) != expected_chain
            or len(matches) > 1
            or any(row["code"] == "QG179" for row in rows) != expected_gate
        ):
            return False
        return not matches or (
            matches[0]["severity"] == "critical"
            and "native_cpp_calls" in matches[0]["evidence"]
        )
