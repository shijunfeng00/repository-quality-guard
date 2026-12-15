"""Exceptional matched returns never certify exception identity or catch matching."""
import argparse
import io
import json
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from rqgtest import CaseConfig, TestCase
from runtime.src.evidence_lookup import add_arguments, execute_query


class ContractExceptionalContinuationCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return execute_query

    def get_input_data(self):
        cases = (
            ("def propagate(error):\n    raise error\n", "propagate(error)"),
            ("def propagate(error):\n    raise error\n", "try:\n        propagate(error)\n    except BaseException:\n        pass"),
            ("def propagate(error, flag):\n    if flag is None:\n        raise error\n    return 1\n", "propagate(error, error)"),
            ("def propagate(error):\n    raise error\n"
             "def explode():\n    raise RuntimeError()\n", "propagate(explode())"),
            ("def propagate(error):\n    return 1\n", "propagate(error)"),
            ("def propagate(error):\n    while True:\n        pass\n", "propagate(error)"),
        )
        for helper, invocation in cases:
            with tempfile.TemporaryDirectory(prefix="rqg-exceptional-return-") as directory:
                source = (
                    "from typing import TypedDict\n"
                    "class Payload(TypedDict):\n    id: int\n"
                    "def produce() -> Payload:\n    return {\"id\": 1}\n"
                    + helper +
                    "def consume(data: Payload, error):\n    " + invocation + "\n    return data\n"
                    "def run(error):\n    return consume(produce(), error)\n"
                )
                (Path(directory) / "case.py").write_text(source, encoding="utf-8")
                parser = argparse.ArgumentParser()
                add_arguments(parser)
                args = parser.parse_args(["--contract-evidence", "--repo", directory,
                                         "--symbol", "case.consume", "--file", "case.py"])
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    yield ((args,), {})

    def get_output_data(self):
        yield True, False
        yield True, False
        yield True, False
        yield True, False
        yield False, True
        yield False, False

    def equals(self, expected, actual):
        has_matched_exception, completes_locally = expected
        if actual != 0:
            return False
        result = json.loads(sys.stdout.getvalue())
        closure = result["coverage"]["usage_closure"]
        controls = [cert["control"] for scope in closure["consumer_scopes"] for cert in scope["certificates"]]
        return any(
            (any(row["kind"] == "EXCEPTIONAL_RETURN"
                 and row["proof"] == "PROVEN_COMPLETE_MATCHED_RETURN"
                 and row["call_point"]["path"] == "case.py"
                 and row["callee_exit"]["path"] == "case.py"
                 and row["caller_continuation"]["path"] == "case.py"
                 and row["scope"] == "IF_EXACT_CALLEE_EXITS_EXCEPTIONALLY"
                 and row["caller_evaluation"] == "PROVEN_AT_CALL_POINT"
                 and row["caller_evaluation_scope"] == "ONLY_THIS_CALL_POINT_NOT_ITS_PRECEDING_EVALUATIONS"
                 and row["exception_identity"] == "OPEN"
                 and row["catch_matching"] == "OPEN"
                 and not row.get("must_exit_exceptionally", False)
                 for row in control.get("matched_return_edges", [])) == has_matched_exception)
            and control["all_local_paths_must"] == ("PROVEN" if completes_locally else "OPEN")
            and closure["all_path_must"] == "NOT_PROVEN"
            and closure["whole_program_unused"] == "NOT_PROVEN"
            for control in controls
        )
