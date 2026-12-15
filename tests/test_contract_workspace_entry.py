"""Verify source-bound module entry candidates across imported aliases."""

import argparse
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase

from runtime.src import evidence_lookup


class ImportedModuleEntryCase(TestCase):
    """A call in a separate module can join the two endpoint chains."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """Use the public Evidence query."""
        return evidence_lookup.execute_query

    def get_input_data(self):
        """Contrast a qualified native invocation with import-only exposure."""
        for module_body in ("accept(origin())", "exported = origin"):
            with TemporaryDirectory(
                prefix="rqg-contract-workspace-entry-"
            ) as directory:
                root = Path(directory)
                (root / "sample.py").write_text(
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
                    "    return consume(data)\n",
                    encoding="utf-8",
                )
                (root / "main.py").write_text(
                    "from sample import source_layer as origin, sink_layer as accept\n"
                    f"{module_body}\n",
                    encoding="utf-8",
                )
                parser = argparse.ArgumentParser()
                evidence_lookup.add_arguments(parser)
                parsed = parser.parse_args(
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
                    yield ((parsed,), {})

    def get_output_data(self):
        """Only the actual call supplies native delivery."""
        yield True
        yield False

    def equals(self, expected, actual):
        """Match the exact entry and preserve the open workspace status."""
        if actual != 0:
            return False
        doc = json.loads(sys.stdout.getvalue())
        closure = doc["coverage"]["usage_closure"]
        main = any(
            row["path"] == "main.py" and row["qualified_name"] == "main"
            for row in closure["candidate_roots"]
        )
        delivered = any(
            row["producer"] == "sample.produce"
            and row["consumer"] == "sample.consume"
            and row["proof"] == "SOURCE_BOUND_MAY"
            and row["boundary"]["kind"] == "CALL_ARGUMENT_BINDING"
            for row in doc["usage_witnesses"]
        )
        return (
            main is expected
            and delivered is expected
            and closure["caller_inventory"] == "OPEN"
            and closure["all_path_must"] == "NOT_PROVEN"
            and closure["whole_program_unused"] == "NOT_PROVEN"
        )
