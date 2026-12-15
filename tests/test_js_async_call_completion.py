"""Async JavaScript and TypeScript deliver body completion through a Promise."""

from pathlib import Path
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, StatefulTestCase

from runtime.src.evidence_lookup import GraphQueryResult, query_graph


class JavaScriptCallCompletionTransportCase(StatefulTestCase):
    """Keep eager dispatch and argument binding for Promise-producing calls."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """直接执行公开 Graph，两次查询结果在正式比较阶段关联。"""
        return query_graph

    def get_input_data(self):
        source = (
            "async function worker(value) {\n"
            "  if (value === 0) throw new Error('async body');\n"
            "  return value;\n"
            "}\n"
            "function deliver(value) { return worker(value); }\n"
            "function syncWorker(value) {\n"
            "  if (value === 0) throw new Error('sync body');\n"
            "  return value;\n"
            "}\n"
            "function deliverSync(value) { return syncWorker(value); }\n"
        )
        for extension in ("js", "ts"):
            with TemporaryDirectory(prefix="rqg-promise-call-bindings-") as directory:
                root = Path(directory)
                file = f"probe.{extension}"
                (root / file).write_text(source, encoding="utf-8")
                for caller in ("deliverSync", "deliver"):
                    yield None, (root, "flow-state"), {"file": file}
                    yield (
                        None,
                        (root, "calls"),
                        {"file": file, "direction": "outgoing", "target_fqn": caller},
                    )

    def get_output_data(self):
        """保持四个同步/Promise 场景的原独立期望，按公开查询分步。"""
        for extension in ("js", "ts"):
            for caller, target, asynchronous in (
                ("deliverSync", "syncWorker", False),
                ("deliver", "worker", True),
            ):
                observations = []
                yield "flow", None, observations
                yield "calls", (extension, caller, target, asynchronous), observations

    def equals(self, expected, actual):
        phase, contract, observations = expected
        if not isinstance(actual, GraphQueryResult):
            return False
        if phase == "flow":
            observations.append(actual)
            return True
        if len(observations) != 1:
            return False
        extension, caller_name, target_name, asynchronous = contract
        flow, outgoing = observations[0], actual
        procedures = {
            row["identity"]["source"]["declaration_segments"][-1]: row
            for row in flow.coverage["native_semantics"]["procedures"]
        }
        caller = procedures[caller_name]
        target = procedures[target_name]
        (call,) = caller["calls"]
        (candidate,) = call["dispatch"]["candidates"]
        if not (candidate["target"] == target["identity"]):
            return False
        if not (target["identity"]["snapshot_match"]):
            return False
        if not (target["identity"]["source"]["source_path"] == f"probe.{extension}"):
            return False
        if target["properties"]["is_async"] is not asynchronous:
            return False
        if not (target["properties"]["invocation"] == "immediate"):
            return False
        if not (call["invocation_mode"] == "ordinary"):
            return False
        if not (call["execution_timing"] == "same_evaluation"):
            return False
        if not (call["dispatch"]["coverage"] == "exhaustive"):
            return False
        if not (
            candidate["proof"] == "proven" and candidate["completeness"] == "complete"
        ):
            return False
        if not (not caller["deferred_async_result_uses"]):
            return False
        bindings = candidate["call_bindings"]
        (group,) = [
            row for row in bindings["bindings"] if row["kind"] == "argument_group"
        ]
        (mapping,) = group["mappings"]
        if not (mapping["proof"] == "proven" and mapping["completeness"] == "complete"):
            return False
        if not (mapping["actual"]["value_id"] == call["arguments"][0]["value_id"]):
            return False
        if not (mapping["formal"]["procedure"] == target["identity"]):
            return False
        if not (mapping["formal"]["port"] == {"kind": "parameter", "ordinal": 0}):
            return False
        kinds = {row["kind"] for row in bindings["bindings"]}
        witnesses = outgoing.coverage["return_sources"]
        if asynchronous:
            if not (bindings["coverage"] == "open"):
                return False
            return kinds == {"argument_group"} and not witnesses
        return (
            bindings["coverage"] == "exhaustive"
            and kinds == {"argument_group", "normal_return", "exceptional_return"}
            and len(witnesses) == 1
            and witnesses[0]["snapshot_match"]
            and witnesses[0]["port"] == "normal_return"
        )
