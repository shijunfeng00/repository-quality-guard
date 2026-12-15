"""Native value-flow owns the identity of reads before and after rebinding."""

import argparse
import io
import json
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from rqgtest import CaseConfig, TestCase

from runtime.src.evidence_lookup import add_arguments, execute_query


class ContractRebindingCandidatesCase(TestCase):
    """Keep both authored read anchors; only the incoming value's read is usage."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return execute_query

    def get_input_data(self):
        for body in (
            "    first = data['id']\n    data = {'id': 2}\n    return first + data['id']\n",
            "    data = {'id': 2}\n    return data['id']\n",
        ):
            with tempfile.TemporaryDirectory(prefix="rqg-native-read-") as directory:
                (Path(directory) / "sample.py").write_text(
                    "from typing import TypedDict\nclass Payload(TypedDict):\n    id: int\n\n"
                    "def produce() -> Payload:\n    return {'id': 1}\n\n"
                    "def consume(data: Payload):\n" + body +
                    "\ndef dispatch():\n    return consume(produce())\n",
                    encoding="utf-8",
                )
                parser = argparse.ArgumentParser()
                add_arguments(parser)
                args = parser.parse_args([
                    "--contract-evidence", "--repo", directory,
                    "--symbol", "sample.consume", "--file", "sample.py",
                ])
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    yield ((args,), {})

    def get_output_data(self):
        yield (2, {9})
        yield (1, set())

    def equals(self, expected, actual):
        if actual != 0:
            return False
        result = json.loads(sys.stdout.getvalue())
        observations = {
            row["boundary"]["observation"]["line"]
            for row in result["usage_witnesses"]
            if row["producer"] == "sample.produce"
            and row["boundary"]["kind"] == "FIELD_READ"
            and "observation" in row["boundary"]
        }
        return (
            result["provider"] == "bifrost-native"
            and result["validated_contracts"]["consumers"] == expected[0]
            and observations == expected[1]
            and any(row["boundary"]["kind"] == "CALL_ARGUMENT_BINDING"
                    and row["producer"] == "sample.produce"
                    for row in result["usage_witnesses"])
            and result["coverage"]["usage_closure"]["whole_program_unused"] == "NOT_PROVEN"
        )
