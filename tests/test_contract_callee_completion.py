"""Native callee-body completion remains distinct from caller completion."""
import argparse
import io
import json
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from rqgtest import CaseConfig, TestCase
from runtime.src.evidence_lookup import add_arguments, execute_query


class ContractCalleeCompletionCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return execute_query

    def get_input_data(self):
        for body in ("return 1", "while True:\n        pass", "raise ValueError()"):
            with tempfile.TemporaryDirectory(prefix="rqg-callee-completion-") as directory:
                source = (
                    "from typing import TypedDict\n"
                    "class Payload(TypedDict):\n    id: int\n"
                    "def produce() -> Payload:\n    return {\"id\": 1}\n"
                    "def helper():\n    " + body + "\n"
                    "def consume(data: Payload):\n    helper()\n    return data\n"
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
        scopes = result["coverage"]["usage_closure"]["consumer_scopes"]
        controls = [cert["control"] for scope in scopes for cert in scope["certificates"]]
        if not controls:
            return False
        return any(
            (any(row["callee_body_normal_completion"] == "PROVEN"
                 for row in control.get("callee_body_completion", []) ) == expected)
            and control["all_local_paths_must"] == ("PROVEN" if expected else "OPEN")
            and not control["pre_observation_runtime_execution_open"]
            and control["pre_observation_call_completion_open"] is (not expected)
            and all(row["normal_completion"] == ("PROVEN" if expected else "OPEN")
                    for row in control["call_completion"])
            for control in controls
        )
