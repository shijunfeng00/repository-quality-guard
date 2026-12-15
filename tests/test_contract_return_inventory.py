"""Source-distinct returns retain bounded witnesses without closing the program."""

import argparse
import io
import json
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from rqgtest import CaseConfig, TestCase

from runtime.src.evidence_lookup import add_arguments, execute_query


class ContractReturnInventoryCase(TestCase):
    """Two literal sources survive an additional opaque return path."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return execute_query

    def get_input_data(self):
        with tempfile.TemporaryDirectory(prefix="rqg-return-inventory-") as directory:
            (Path(directory) / "case.py").write_text(
                "from typing import TypedDict\n"
                "class Payload(TypedDict):\n"
                "    id: int\n\n"
                "def produce(flag, fallback) -> Payload:\n"
                "    if flag == 1:\n"
                '        return {"id": 1}\n'
                "    if flag == 2:\n"
                '        return {"id": 2}\n'
                "    return fallback\n\n"
                "def consume(data: Payload):\n"
                '    return data["id"]\n\n'
                "def dispatch(flag, fallback):\n"
                "    return consume(produce(flag, fallback))\n",
                encoding="utf-8",
            )
            parser = argparse.ArgumentParser()
            add_arguments(parser)
            args = parser.parse_args(
                [
                    "--contract-evidence",
                    "--repo",
                    directory,
                    "--symbol",
                    "case.consume",
                    "--file",
                    "case.py",
                ]
            )
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                yield ((args,), {})

    def get_output_data(self):
        yield {7, 9}

    def equals(self, expected, actual):
        if actual != 0:
            return False
        result = json.loads(sys.stdout.getvalue())
        witnesses = [
            row
            for row in result["usage_witnesses"]
            if row["producer"] == "case.produce"
            and row["boundary"]["kind"] == "CALL_ARGUMENT_BINDING"
        ]
        lines = {
            row["value_flow"]["source"]["range"]["start_line"]
            for row in witnesses
            if row["proof"] == "SOURCE_BOUND_MAY"
            and row["value_flow"]["native_path_proven"]
        }
        closure = result["coverage"]["usage_closure"]
        return (
            result["provider"] == "bifrost-native"
            and lines == expected
            and closure["whole_program_unused"] == "NOT_PROVEN"
            and closure["all_path_must"] == "NOT_PROVEN"
            and "producer return endpoint inventory remains open: case.produce"
            in closure["open_reasons"]
        )
