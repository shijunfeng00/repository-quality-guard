"""Exact nested call links retain conditional body completion without closing entry."""
import argparse
import io
import json
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from rqgtest import CaseConfig, TestCase
from runtime.src.evidence_lookup import add_arguments, execute_query


class ContractCalleeChainCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return execute_query

    def get_input_data(self):
        for helper in ("return 1", "while True:\n        pass", "return bridge()"):
            with tempfile.TemporaryDirectory(prefix="rqg-callee-chain-") as directory:
                source = (
                    "from typing import TypedDict\n"
                    "class Payload(TypedDict):\n    id: int\n"
                    "def produce() -> Payload:\n    return {\"id\": 1}\n"
                    "def helper():\n    " + helper + "\n"
                    "def bridge():\n    return helper()\n"
                    "def consume(data: Payload):\n    bridge()\n    return data\n"
                    "def run():\n    return consume(produce())\n"
                )
                (Path(directory) / "case.py").write_text(source, encoding="utf-8")
                parser = argparse.ArgumentParser()
                add_arguments(parser)
                args = parser.parse_args(["--contract-evidence", "--repo", directory,
                                          "--symbol", "case.consume", "--file", "case.py"])
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    yield ((args,), {})

    def get_output_data(self):
        yield True
        yield False
        yield False

    def equals(self, expected, actual):
        if actual != 0:
            return False
        result = json.loads(sys.stdout.getvalue())
        closure = result["coverage"]["usage_closure"]
        controls = [cert["control"] for scope in closure["consumer_scopes"] for cert in scope["certificates"]]
        return any(
            (any(row["callee_body_normal_completion"] == "PROVEN"
                 and len(row["call_chain"]) == 2
                 and row["caller_evaluation_and_exceptional_continuation"] == "OPEN"
                 and all(hop["call_point"]["path"] == "case.py"
                         and hop["call_point"]["source_sha256"]
                         and hop["dispatch"] == "EXHAUSTIVE_COMPLETE_SINGLE_TARGET"
                         and hop["binding"] == "COMPLETE"
                         and hop["entry_condition"] == "IF_CALL_REACHED_AND_CALLEE_ENTERED"
                         for hop in row["call_chain"])
                 for row in control.get("callee_body_completion_chains", [])) == expected)
            and control["all_local_paths_must"] == ("PROVEN" if expected else "OPEN")
            and closure["all_path_must"] == "NOT_PROVEN"
            for control in controls
        )
