"""书面范围必须逐调用位置关联 plan，不能以同一 caller 或相同数量代替覆盖。"""
import argparse
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase
from runtime.src.evidence_lookup import add_arguments, execute_query


class WrittenInvocationClosureCase(TestCase):
    """同 caller 内第二条未知来源是独立 OPEN；两个实际 Producer 交付可以闭合。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return execute_query

    def get_input_data(self):
        for body in (
            "    return consume(produce())\n",
            "    consume(produce())\n    return consume(opaque)\n",
            "    consume(produce())\n    return consume(produce())\n",
        ):
            with TemporaryDirectory(prefix="rqg-written-contract-") as directory:
                source = (
                    "from typing import TypedDict\nclass Payload(TypedDict):\n    id: int\n"
                    "def produce() -> Payload:\n    return {\"id\": 1}\n"
                    "def consume(data: Payload):\n    return data\n"
                    "def run(opaque):\n" + body
                )
                (Path(directory) / "case.py").write_text(source, encoding="utf-8")
                parser = argparse.ArgumentParser()
                add_arguments(parser)
                args = parser.parse_args([
                    "--contract-evidence", "--repo", directory,
                    "--symbol", "case.consume", "--file", "case.py",
                ])
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    yield ((args,), {})

    def get_output_data(self):
        yield (1, "CLOSED")
        yield (2, "OPEN")
        yield (2, "CLOSED")

    def equals(self, expected, actual):
        if actual != 0:
            return False
        result = json.loads(sys.stdout.getvalue())
        closure = result["coverage"]["usage_closure"]
        written = closure.get("written_consumer_invocations")
        if not isinstance(written, dict):
            return False
        count, status = expected
        if written["status"] != status or not written["written_invocation_inventory_complete"]:
            return False
        rows = written["invocations"]
        identities = {(row["caller_procedure_id"], row["call_site_id"], row["target_procedure_id"])
                      for row in rows}
        if len(identities) != count or len(rows) != count:
            return False
        if written["external_runtime_entries"] != "OPEN" or closure["all_path_must"] != "NOT_PROVEN":
            return False
        if status == "CLOSED":
            return written["all_local_paths_must"] == "PROVEN" and all(
                row["status"] == "COVERED" and row["native_plan_fingerprints"] for row in rows
            ) and result["coverage"]["written_producer_value_flow"] == "complete_for_written_consumer_invocations"
        return any(row["status"] == "COVERED" for row in rows) and any(
            row["status"] == "OPEN" for row in rows
        ) and written["all_local_paths_must"] == "OPEN"
