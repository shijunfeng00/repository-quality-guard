"""调用点的完整证明不覆盖到达该点之前的参数求值。"""
import argparse
import io
import json
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from rqgtest import CaseConfig, TestCase
from runtime.src.evidence_lookup import add_arguments, execute_query


class ContractMatchedContinuationCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return execute_query

    def get_input_data(self):
        cases = (
            ("def helper():\n    return 1\n", "helper()"),
            ("def helper(x):\n    return 1\n"
             "def explode():\n    raise RuntimeError()\n", "helper(explode())"),
            ("def helper():\n    while True:\n        pass\n", "helper()"),
            ("def helper():\n    raise RuntimeError()\n", "helper()"),
        )
        for helper, invocation in cases:
            with tempfile.TemporaryDirectory(prefix="rqg-matched-continuation-") as directory:
                source = (
                    "from typing import TypedDict\n"
                    "class Payload(TypedDict):\n    id: int\n"
                    "def produce() -> Payload:\n    return {\"id\": 1}\n"
                    + helper +
                    "def consume(data: Payload):\n    " + invocation + "\n    return data\n"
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
        yield True, True
        yield True, False
        yield False, False
        yield False, False

    def equals(self, expected, actual):
        has_matched_return, completes_locally = expected
        if actual != 0:
            return False
        result = json.loads(sys.stdout.getvalue())
        closure = result["coverage"]["usage_closure"]
        controls = [cert["control"] for scope in closure["consumer_scopes"] for cert in scope["certificates"]]
        return any(
            (any(row["kind"] == "NORMAL_RETURN"
                 and row["proof"] == "PROVEN_COMPLETE_MATCHED_RETURN"
                 and row["call_point"]["path"] == "case.py"
                 and row["callee_exit"]["path"] == "case.py"
                 and row["caller_continuation"]["path"] == "case.py"
                 and row["caller_evaluation"] == "PROVEN_AT_CALL_POINT"
                 and row["caller_evaluation_scope"] == "ONLY_THIS_CALL_POINT_NOT_ITS_PRECEDING_EVALUATIONS"
                 for row in control.get("matched_return_edges", [])) == has_matched_return)
            and control["all_local_paths_must"] == ("PROVEN" if completes_locally else "OPEN")
            and closure["all_path_must"] == "NOT_PROVEN"
            for control in controls
        )
