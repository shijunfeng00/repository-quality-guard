"""Verify shared native caller roots and keep the open entry boundary visible."""

import argparse
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase

from runtime.src import evidence_lookup


class TransitiveCallerRootsCase(TestCase):
    """An upper caller joins separately wrapped endpoints only if the value flows."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """Use the public Evidence command."""
        return evidence_lookup.execute_query

    def get_input_data(self):
        """Keep the same endpoint graph with and without a native delivery."""
        for entry in (
            "def app_entry():\n    return sink_layer(source_layer())",
            'def app_entry():\n    source_layer()\n    return sink_layer({"id": 9})',
            "sink_layer(source_layer())",
        ):
            source = (
                "from typing import TypedDict\n\n"
                "class Payload(TypedDict):\n"
                "    id: int\n\n"
                "def produce() -> Payload:\n"
                '    return {"id": 7}\n\n'
                "def consume(data: Payload):\n"
                '    return data["id"]\n\n'
                "def source_layer():\n"
                "    return produce()\n\n"
                "def sink_layer(data: Payload):\n"
                "    return consume(data)\n\n"
                f"{entry}\n"
            )
            with TemporaryDirectory(prefix="rqg-c3-caller-roots-") as directory:
                (Path(directory) / "sample.py").write_text(source, encoding="utf-8")
                parser = argparse.ArgumentParser()
                evidence_lookup.add_arguments(parser)
                arguments = parser.parse_args(
                    [
                        "--contract-evidence",
                        "--repo",
                        directory,
                        "--symbol",
                        "sample.consume",
                        "--file",
                        "sample.py",
                    ]
                )
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    yield ((arguments,), {})

    def get_output_data(self):
        """Only the connected branch delivers the original Producer value."""
        yield ("sample.app_entry", True)
        yield ("sample.app_entry", False)
        yield ("sample", True)

    def equals(self, expected, actual):
        """Check the real caller root and bounded delivery without a global verdict."""
        if actual != 0:
            return False
        document = json.loads(sys.stdout.getvalue())
        closure = document["coverage"]["usage_closure"]
        root, has_delivery = expected
        roots = {item["qualified_name"] for item in closure["candidate_roots"]}
        delivered = any(
            row["producer"] == "sample.produce"
            and row["consumer"] == "sample.consume"
            and row["proof"] == "SOURCE_BOUND_MAY"
            and row["boundary"]["kind"] == "CALL_ARGUMENT_BINDING"
            for row in document["usage_witnesses"]
        )
        return (
            closure["source_snapshot_sha256"] == document["source_snapshot"]["sha256"]
            and closure["caller_inventory"] == "OPEN"
            and closure["whole_program_unused"] == "NOT_PROVEN"
            and closure["all_path_must"] == "NOT_PROVEN"
            and {root, "sample.source_layer", "sample.sink_layer"} <= roots
            and any(query["root"] == root for query in closure["native_queries"])
            and delivered is has_delivery
        )
