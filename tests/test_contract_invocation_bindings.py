"""Keep bounded consumer certificates attached to the delivered formal value."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

from rqgtest import CaseConfig, TestCase


class ContractInvocationBindingIsolationCase(TestCase):
    """One observed formal and one unused formal share a schema independently."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """Launch the real public CLI in its ordinary process boundary."""
        return subprocess.run

    def get_input_data(self):
        """Expose two distinct exact deliveries into one consumer invocation."""
        with tempfile.TemporaryDirectory(prefix="rqg-invocation-binding-") as directory:
            root = Path(directory)
            (root / "sample.py").write_text(
                """from typing import TypedDict

class Payload(TypedDict):
    id: int

def make_first() -> Payload:
    return {"id": 1}

def make_second() -> Payload:
    return {"id": 2}

def select(first: Payload, second: Payload):
    return first

def entry():
    select(make_first(), make_second())
""",
                encoding="utf-8",
            )
            command = [
                sys.executable,
                str(Path(__file__).resolve().parents[1] / "scripts/quality_guard.py"),
                "evidence",
                "--contract-evidence",
                "--repo",
                str(root),
                "--symbol",
                "sample.select",
                "--file",
                "sample.py",
            ]
            yield ((command,), {"capture_output": True, "text": True, "check": False})

    def get_output_data(self):
        """Specify the observations of each delivered return independently."""
        yield {
            ("first", 7): ("SOURCE_BOUND_MAY", "PROVEN", "OPEN"),
            ("second", 10): ("UNUSED_IN_THIS_CONSUMER_INVOCATION", "OPEN", "CLOSED"),
        }

    def equals(self, expected, actual):
        """Check exact delivery, scoped proof and retention of both prior usages."""
        if actual.returncode != 0:
            return False
        payload = json.loads(actual.stdout)
        coverage = payload["coverage"]["usage_closure"]
        if (
            coverage["whole_program_unused"] != "NOT_PROVEN"
            or coverage["all_path_must"] != "NOT_PROVEN"
        ):
            return False
        bindings = {
            row["binding_index"]: row["receiver"]
            for row in coverage["consumer_bindings"]
        }
        observed = {}
        for scope in coverage["consumer_scopes"]:
            formal = bindings[scope["binding_index"]]
            for certificate in scope["certificates"]:
                line = certificate["source"]["range"]["start_line"]
                if certificate["delivery"] is None:
                    if certificate["observation"] != "UNKNOWN":
                        return False
                    continue
                observed[(formal, line)] = (
                    certificate["observation"],
                    certificate["control"]["all_local_paths_must"],
                    certificate["negative_certificate"]["status"],
                )
        delivered = {
            (row["producer"], row["boundary"]["parameter"]["name"])
            for row in payload["usage_witnesses"]
            if row["boundary"]["kind"] == "CALL_ARGUMENT_BINDING"
        }
        return observed == expected and delivered == {
            ("sample.make_first", "first"),
            ("sample.make_second", "second"),
        }
