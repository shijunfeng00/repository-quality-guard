"""Keep deferred callable construction separate from the body's return ports."""

from pathlib import Path
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase

from runtime.src.evidence_lookup import query_graph


class DeferredCallBindingsCase(TestCase):
    """Retain callable and argument identity for coroutine and generator creation."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return query_graph

    def get_input_data(self):
        templates = (
            "def direct(q):\n"
            "    def worker():\n"
            "        return q\n"
            "    return worker()\n",
            "async def async_outer(q):\n"
            "    async def worker():\n"
            "        return q\n"
            "    return await worker()\n",
            "async def worker(q):\n"
            "    if q:\n"
            "        raise ValueError()\n"
            "    return q\n"
            "def construct(q):\n"
            "    return worker(q)\n",
            "def worker(q):\n    yield q\ndef construct(q):\n    return worker(q)\n",
        )
        for source in templates:
            with TemporaryDirectory(prefix="rqg-deferred-call-bindings-") as directory:
                root = Path(directory)
                (root / "probe.py").write_text(source, encoding="utf-8")
                yield (root, "flow-state"), {"file": "probe.py"}

    def get_output_data(self):
        yield ("direct",), ("direct", "worker"), False, False
        yield ("async_outer",), ("async_outer", "worker"), True, False
        yield ("construct",), ("worker",), True, True
        yield ("construct",), ("worker",), True, True

    def equals(self, expected, actual):
        caller_path, target_path, deferred, argument = expected
        rows = {
            tuple(row["identity"]["source"]["declaration_segments"][1:]): row
            for row in actual.coverage["native_semantics"]["procedures"]
        }
        caller = rows[caller_path]
        target = rows[target_path]
        (call,) = caller["calls"]
        candidates = call["dispatch"]["candidates"]
        if not (len(candidates) == 1):
            return False
        (candidate,) = candidates
        if not (candidate["target"] == target["identity"]):
            return False
        if not (candidate["proof"] == "proven"):
            return False
        if not (candidate["completeness"] == "complete"):
            return False
        if not (
            target["properties"]["invocation"]
            == ("deferred" if deferred else "immediate")
        ):
            return False
        bindings = candidate["call_bindings"]
        kinds = {binding["kind"] for binding in bindings["bindings"]}
        if not deferred:
            return bindings["coverage"] == "exhaustive" and kinds == {
                "normal_return",
                "exceptional_return",
            }
        if not (bindings["coverage"] == "open"):
            return False
        if not (kinds == ({"argument_group"} if argument else set())):
            return False
        if not (call["invocation_mode"] == "ordinary"):
            return False
        uses = caller["deferred_async_result_uses"]
        if argument and target["properties"]["is_async"]:
            if not (len(uses) == 1):
                return False
            if not (uses[0]["origin_call_site_id"] == call["call_site_id"]):
                return False
            if not ({use["kind"] for use in uses[0]["uses"]} == {"procedure_return"}):
                return False
        return all(
            row["body_execution"] == "unknown" and row["cancellation"] == "unknown"
            for row in uses
        )
