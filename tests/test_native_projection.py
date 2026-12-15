"""Public Graph query contract: native facts survive transport and remain scoped."""

from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path

from rqgtest import CaseConfig, TestCase

from runtime.src.evidence_lookup import query_graph
from test_support.native_projection_fixture import SOURCE, call_start_byte


class NativeProjectionCase(TestCase):
    """Call defaults/returns, nested identities, binding facts and capability gaps."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return query_graph

    def get_input_data(self):
        with tempfile.TemporaryDirectory(prefix="rqg-native-projection-") as directory:
            root = Path(directory)
            (root / "sample.py").write_bytes(SOURCE.encode())
            yield (
                (root, "calls"),
                {"direction": "outgoing", "target_fqn": "sample.caller"},
            )
            yield ((root, "flow-state"), {"file": "sample.py"})
            yield ((root, "flow-state"), {"file": "sample.py"})

    def get_output_data(self):
        yield "calls"
        yield "extended"
        yield "default"

    def equals(self, expected, actual):
        sha = hashlib.sha256(SOURCE.encode()).hexdigest()
        if not (actual.snapshot["sha256"]):
            return False
        if expected == "calls":
            rows = sorted(actual.records, key=call_start_byte)
            if len(rows) != 2 or not all("binding_evidence" in row for row in rows):
                return False
            if not (all((row["source_sha256"] == sha for row in rows))):
                return False
            if not (
                [
                    x["formal_name"]
                    for x in rows[0]["binding_evidence"]["defaulted_formals"]
                ]
                == ["optional"]
            ):
                return False
            if not (rows[1]["binding_evidence"]["defaulted_formals"] == []):
                return False
            if not (
                all(
                    (
                        row["proof_authority"] in actual.coverage["proof_authority"]
                        for row in rows
                    )
                )
            ):
                return False
            if not (
                actual.coverage["target_coverage"][0]["caller_inventory"]
                == "not_applicable"
            ):
                return False
            returns = actual.coverage["return_sources"]
            if not (
                {
                    row["call_range"]["start_line"]
                    for row in returns
                    if row["snapshot_match"]
                }
                == {5, 6}
            ):
                return False
            return all(
                row["callee_sha256"] == sha and row["source_range"]["start_line"] == 2
                for row in returns
            )
        if expected == "default" and not all(
            "property_events" in row and "binding_events" in row
            for row in actual.records
        ):
            return False
        native = actual.coverage["native_semantics"]
        if not (native["source_sha256"] == sha):
            return False
        if not (native["capabilities"]["async_suspend_resume"] != "complete"):
            return False
        rows = {
            row["identity"]["source"]["source_range"]["start_line"]: row
            for row in native["procedures"]
        }
        caller = rows[4]
        worker = rows[10]
        if not (worker["lexical_parent_id"] == rows[9]["identity"]["procedure_id"]):
            return False
        if not (
            any(
                (
                    gap["capability"] == "captures" and gap["kind"] == "unsupported"
                    for gap in worker["gaps"]
                )
            )
        ):
            return False
        if not (all((row["identity"]["snapshot_match"] for row in rows.values()))):
            return False
        if not (len(caller["calls"]) == 2):
            return False
        if not (
            all(
                (
                    "outcome" in call["dispatch"] and call["normal_results"]
                    for call in caller["calls"]
                )
            )
        ):
            return False
        flow = next(
            row
            for row in actual.records
            if row["procedure_wire_id"] == caller["identity"]["procedure_wire_id"]
        )
        events = {event["event"]: event for event in flow["binding_events"]}
        if not (
            events and all((event["source_sha256"] == sha for event in events.values()))
        ):
            return False
        if not (
            all(
                (
                    rel["source_event"] in events and rel["target_event"] in events
                    for rel in flow["binding_relations"]
                )
            )
        ):
            return False
        if not (isinstance(flow["binding_axes"]["binding_events"], bool)):
            return False
        return any(
            gap["capability"] == "async_suspend_resume" for gap in worker["gaps"]
        )
