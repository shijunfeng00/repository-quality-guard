"""Keep source-proven Producer return aliases distinct from opaque endpoints."""

import argparse
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase

from runtime.src.evidence_lookup import add_arguments, execute_query


class NativeProducerReturnAliasCase(TestCase):
    """Both Consumers retain bounded literal and copied dictionary endpoints."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return execute_query

    def get_input_data(self):
        source = """from typing import TypedDict

class Payload(TypedDict):
    id: int

def literal(flag) -> Payload:
    if flag is None:
        return {"id": 1}
    return {"id": 2}

def alias() -> Payload:
    payload = {"id": 3}
    copied = payload
    return copied

def mixed(flag, fallback) -> Payload:
    if flag is None:
        return {"id": 4}
    return fallback

def opaque(fallback) -> Payload:
    return fallback

def untyped():
    return {"id": 5}

def rebound(fallback) -> Payload:
    payload = {"id": 6}
    copied = payload
    copied = fallback
    return copied

def mutated() -> Payload:
    payload = {"id": 7}
    copied = payload
    copied["id"] = 9
    return copied

def consumer_a(data: Payload):
    return data["id"]

def consumer_b(data: Payload):
    return data["id"]

def launch(flag, fallback):
    consumer_a(literal(flag))
    consumer_a(alias())
    consumer_a(mixed(flag, fallback))
    consumer_a(opaque(fallback))
    consumer_a(untyped())
    consumer_a(rebound(fallback))
    consumer_a(mutated())
    consumer_b(literal(flag))
    consumer_b(alias())
    consumer_b(mixed(flag, fallback))
    consumer_b(opaque(fallback))
    consumer_b(untyped())
    consumer_b(rebound(fallback))
    consumer_b(mutated())
"""
        for consumer in ("consumer_a", "consumer_b"):
            with TemporaryDirectory(prefix="rqg-native-producer-returns-") as directory:
                (Path(directory) / "case.py").write_text(source, encoding="utf-8")
                parser = argparse.ArgumentParser()
                add_arguments(parser)
                args = parser.parse_args(
                    [
                        "--contract-evidence",
                        "--repo",
                        directory,
                        "--file",
                        "case.py",
                        "--symbol",
                        f"case.{consumer}",
                    ]
                )
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    yield (args,), {}

    def get_output_data(self):
        yield "case.consumer_a"
        yield "case.consumer_b"

    def equals(self, expected, actual):
        if not (actual == 0):
            return False
        result = json.loads(sys.stdout.getvalue())
        usage = result["coverage"]["usage_closure"]
        if not (usage["caller_inventory"] == "OPEN"):
            return False
        if not (
            usage["all_path_must"] == usage["whole_program_unused"] == "NOT_PROVEN"
        ):
            return False
        if not (usage["source_snapshot_sha256"] == result["source_snapshot"]["sha256"]):
            return False
        witnesses = {
            (row["producer"], row["value_flow"]["source"]["range"]["start_line"])
            for row in result["usage_witnesses"]
            if row["consumer"] == expected
            and row["proof"] == "SOURCE_BOUND_MAY"
            and row["boundary"]["kind"] == "CALL_ARGUMENT_BINDING"
            and row["value_flow"]["native_path_proven"]
        }
        if not (
            witnesses
            == {
                ("case.literal", 8),
                ("case.literal", 9),
                ("case.alias", 14),
                ("case.mixed", 18),
            }
        ):
            return False
        open_returns = {
            reason.removeprefix("producer return endpoint inventory remains open: ")
            for reason in usage["open_reasons"]
            if reason.startswith("producer return endpoint inventory remains open: ")
        }
        if not (
            {"case.mixed", "case.opaque", "case.rebound", "case.mutated"}
            <= open_returns
        ):
            return False
        if not (not {"case.literal", "case.alias"} & open_returns):
            return False
        return True
