"""Public Graph evidence for async operands and explicit provider gaps."""

from __future__ import annotations

import textwrap
import tempfile
from pathlib import Path

from rqgtest import CaseConfig, TestCase

from runtime.src.evidence_lookup import query_graph


class ContractAsyncEvidenceCase(TestCase):
    """Distinguish local async observations from unsupported execution claims."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return query_graph

    def get_input_data(self):
        source = textwrap.dedent("""\nimport asyncio

        async def worker(value):
            return value

        async def direct(value):
            return await worker(value)

        async def created(value):
            pending = worker(value)
            return pending

        async def scheduled(value):
            task = asyncio.create_task(worker(value))
            return await task

        async def captured(value):
            async def inner():
                return value
            return await inner()

        async def cancelled(value):
            task = asyncio.create_task(worker(value))
            task.cancel()
            return await task
        """)
        with tempfile.TemporaryDirectory(prefix="rqg-async-evidence-") as directory:
            root = Path(directory)
            (root / "sample.py").write_bytes(source.encode())
            yield (
                (root, "flow-state"),
                {"file": "sample.py"},
            )

    def get_output_data(self):
        yield True

    def equals(self, expected, actual):
        native = actual.coverage["native_semantics"]
        if not (native["source_sha256"]):
            return False
        procedures = {
            tuple(row["identity"]["source"]["declaration_segments"]): row
            for row in native["procedures"]
        }
        if not (
            all((row["identity"]["snapshot_match"] for row in procedures.values()))
        ):
            return False
        direct = procedures[("sample.py", "direct")]
        created = procedures[("sample.py", "created")]
        scheduled = procedures[("sample.py", "scheduled")]
        parent = procedures[("sample.py", "captured")]
        inner = procedures[("sample.py", "captured", "inner")]
        cancelled = procedures[("sample.py", "cancelled")]
        if not (inner["lexical_parent_id"] == parent["identity"]["procedure_id"]):
            return False
        if not (inner["captures"] == []):
            return False
        if not (
            any(
                (
                    g["capability"] == "captures" and g["kind"] == "unsupported"
                    for g in inner["gaps"]
                )
            )
        ):
            return False
        suspend = [
            e for e in direct["execution_events"] if e["kind"] == "async_suspend"
        ]
        if not (len(suspend) == 1 and len(direct["calls"]) == 1):
            return False
        if (
            suspend[0]["detail"]["awaited_value_id"]
            not in direct["calls"][0]["normal_results"]
        ):
            return False
        resumes = [e for e in direct["execution_events"] if e["kind"] == "async_resume"]
        if not (
            {e["detail"]["resume_kind"] for e in resumes} == {"normal", "exceptional"}
        ):
            return False
        if not (
            all(
                (
                    e["detail"]["suspend_point_id"] == suspend[0]["point_id"]
                    for e in resumes
                )
            )
        ):
            return False
        if not (
            not any((e["kind"] == "async_suspend" for e in created["execution_events"]))
        ):
            return False
        if not (
            any(
                (
                    g["capability"] == "async_suspend_resume"
                    and g["kind"] == "unsupported"
                    for g in direct["gaps"]
                )
            )
        ):
            return False
        if not (native["capabilities"]["concurrent_spawn"] == "unsupported"):
            return False
        if not (
            any(
                (
                    b["kind"] == "external" and b["completeness"] == "partial"
                    for c in scheduled["calls"]
                    for b in c["dispatch"]["boundaries"]
                )
            )
        ):
            return False
        cancel_call = next(
            c
            for c in cancelled["calls"]
            if c["source"]["source_range"]["start_line"] == 25
        )
        if not (cancel_call["dispatch"]["outcome"] == "unproven"):
            return False
        if not (cancel_call["dispatch"]["coverage"] == "open"):
            return False
        return expected


class DeferredAsyncResultUseCase(TestCase):
    """Follow native async construction results to exact delivery points."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return query_graph

    def get_input_data(self):
        source = (
            "async def worker(value):\n    return value\n"
            "async def wait(value):\n    return await worker(value)\n"
            "async def pass_handle(value):\n    return receive(worker(value))\n"
            "async def give_handle(value):\n    return worker(value)\n"
            "def receive(pending):\n    return pending\n"
            "def worker_like(value):\n    return value\n"
            "def ordinary(value):\n    return receive(worker_like(value))\n"
        )
        with tempfile.TemporaryDirectory(
            prefix="rqg-deferred-async-uses-"
        ) as directory:
            root = Path(directory)
            (root / "sample.py").write_text(source, encoding="utf-8")
            yield ((root, "flow-state"), {"file": "sample.py"})

    def get_output_data(self):
        yield {
            "wait": ["await_operand"],
            "pass_handle": ["call_argument"],
            "give_handle": ["procedure_return"],
            "ordinary": [],
        }

    def equals(self, expected, actual):
        native = actual.coverage["native_semantics"]
        observed = {}
        for proc in native["procedures"]:
            name = proc["identity"]["source"]["declaration_segments"][-1]
            if name not in expected:
                continue
            results = proc.get("deferred_async_result_uses")
            if results is None:
                return False
            observed[name] = [
                use["kind"] for result in results for use in result["uses"]
            ]
            origins = {call["call_site_id"]: call for call in proc["calls"]}
            if not (len(results) == bool(expected[name])):
                return False
            for result in results:
                if (
                    result["value_id"]
                    not in origins[result["origin_call_site_id"]]["normal_results"]
                ):
                    return False
                if not (
                    result["body_execution"] == result["cancellation"] == "unknown"
                ):
                    return False
                for use in result["uses"]:
                    if not (isinstance(use["evidence_id"], int)):
                        return False
                    if not (isinstance(use["source_mapping_id"], int)):
                        return False
        return observed == expected


class DeferredAsyncAliasUseCase(TestCase):
    """Certify the same deferred handle before delivery through a local read."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return query_graph

    def get_input_data(self):
        samples = {
            "sample.py": """
                async def worker():
                    return 1

                async def awaited():
                    pending = worker()
                    alias = pending
                    return await alias

                def delivered():
                    pending = worker()
                    return consume(pending)

                def returned():
                    pending = worker()
                    return pending

                async def rebound(replacement):
                    pending = worker()
                    pending = replacement
                    return await pending

                async def ambiguous(replacement, flag):
                    pending = worker()
                    if flag:
                        pending = replacement
                    return await pending

                def discarded():
                    worker()

                def consume(value):
                    return value
            """,
            "sample.rs": """
                async fn worker() -> i32 { 1 }

                async fn awaited() -> i32 {
                    let pending = worker();
                    pending.await
                }

                async fn rebound() -> i32 {
                    let pending = worker();
                    let pending = std::future::ready(2);
                    pending.await
                }

                fn discarded() {
                    let _ = worker();
                }
            """,
        }
        for file, source in samples.items():
            with tempfile.TemporaryDirectory(prefix="rqg-deferred-alias-") as directory:
                root = Path(directory)
                (root / file).write_text(textwrap.dedent(source), encoding="utf-8")
                yield ((root, "flow-state"), {"file": file})

    def get_output_data(self):
        yield {
            "awaited": ["await_operand"],
            "delivered": ["call_argument"],
            "returned": ["procedure_return"],
            "rebound": [],
            "ambiguous": [],
            "discarded": [],
        }
        yield {"awaited": ["await_operand"], "rebound": [], "discarded": []}

    def equals(self, expected, actual):
        observed = {}
        for procedure in actual.coverage["native_semantics"]["procedures"]:
            name = procedure["identity"]["source"]["declaration_segments"][-1]
            if name not in expected:
                continue
            (result,) = procedure["deferred_async_result_uses"]
            if not (result["body_execution"] == result["cancellation"] == "unknown"):
                return False
            observed[name] = [use["kind"] for use in result["uses"]]
        if not (observed == expected):
            return False
        return True
