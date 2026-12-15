"""Expose lexical procedures through default Graph declaration and call queries."""

from pathlib import Path
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, StatefulTestCase

from runtime.src.evidence_lookup import GraphQueryResult, query_graph


class NestedCallablePublicEvidenceCase(StatefulTestCase):
    """Join stable lexical calls and captures without widening indexed relations."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """每个正式步骤直接调用 Graph，比较器关联两种公开响应。"""
        return query_graph

    def get_input_data(self):
        source = (
            "def direct(value):\n"
            "    def worker():\n"
            "        return value\n"
            "    return worker()\n"
            "async def deferred(value):\n"
            "    async def worker():\n"
            "        return value\n"
            "    return await worker()\n"
            "def shadowed(value):\n"
            "    def worker(value):\n"
            "        return value\n"
            "    return worker(value)\n"
            "def rebound(value, make):\n"
            "    def worker():\n"
            "        return value\n"
            "    worker = make\n"
            "    return worker()\n"
        )
        with TemporaryDirectory(prefix="rqg-public-lexical-callables-") as directory:
            root = Path(directory)
            (root / "case.py").write_text(source, encoding="utf-8")
            (root / "outside.py").write_text(
                "def ignored():\n    return 0\n", encoding="utf-8"
            )
            for case in ("direct", "deferred", "shadowed", "rebound"):
                yield None, (root, "declarations"), {"file": "case.py"}
                yield (
                    None,
                    (root, "calls"),
                    {
                        "file": "case.py",
                        "direction": "outgoing",
                        "target_fqn": f"case.{case}",
                    },
                )

    def get_output_data(self):
        """保留 direct/deferred/shadowed/rebound 的原调用与捕获合同。"""
        for contract in (
            ("direct", "immediate", True),
            ("deferred", "deferred", True),
            ("shadowed", "immediate", False),
            ("rebound", "immediate", False),
        ):
            observations = []
            yield "declarations", None, observations
            yield "calls", contract, observations

    def equals(self, expected, actual):
        phase, contract, observations = expected
        if not isinstance(actual, GraphQueryResult):
            return False
        if phase == "declarations":
            observations.append(actual)
            return True
        if len(observations) != 1:
            return False
        name, invocation, exact_capture = contract
        declarations, calls = observations[0], actual
        if not (declarations.snapshot["sha256"] == calls.snapshot["sha256"]):
            return False
        if not (all((row["name"] != "worker" for row in declarations.records))):
            return False
        if not (not calls.records):
            return False
        if exact_capture:
            if not (
                any((row["code"] == "candidates_omitted" for row in calls.diagnostics))
            ):
                return False

        declared = declarations.coverage["native_semantics"]
        outgoing = calls.coverage["native_semantics"]
        if not (declared["source_sha256"] == outgoing["source_sha256"]):
            return False
        declarations_by_path = {
            tuple(row["identity"]["source"]["declaration_segments"]): row
            for row in declared["procedures"]
        }
        if not (all((path[0] == "case.py" for path in declarations_by_path))):
            return False
        child = declarations_by_path[("case.py", name, "worker")]
        (parent,) = outgoing["procedures"]
        if not (
            parent["identity"] == declarations_by_path["case.py", name]["identity"]
        ):
            return False
        if not (
            parent["identity"]["snapshot_match"] and child["identity"]["snapshot_match"]
        ):
            return False
        if not (child["lexical_parent_id"] == parent["identity"]["procedure_id"]):
            return False
        if not (child["properties"]["invocation"] == invocation):
            return False
        (call,) = parent["calls"]
        dispatch = call["dispatch"]
        if not exact_capture:
            return (
                not parent["captures"]
                and not dispatch["candidates"]
                and dispatch["coverage"] == "open"
            )
        (capture,) = parent["captures"]
        if not (capture["target_procedure_id"] == child["identity"]["procedure_id"]):
            return False
        if not (capture["mode"] == "shared_cell"):
            return False
        if not (
            declarations_by_path["case.py", name]["captures"] == parent["captures"]
        ):
            return False
        (candidate,) = dispatch["candidates"]
        if not (candidate["target"] == child["identity"]):
            return False
        if not (
            candidate["proof"] == "proven" and candidate["completeness"] == "complete"
        ):
            return False
        if not (dispatch["coverage"] == "exhaustive"):
            return False
        bindings = candidate["call_bindings"]
        kinds = {row["kind"] for row in bindings["bindings"]}
        if invocation == "deferred":
            return bindings["coverage"] == "open" and not kinds
        return bindings["coverage"] == "exhaustive" and kinds == {
            "normal_return",
            "exceptional_return",
        }
