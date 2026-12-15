"""实际参数在调用前被交付；被调完成性与这次观察分开验收。"""
import argparse
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase
from runtime.src.evidence_lookup import add_arguments, execute_query


class NativeArgumentObservationCase(TestCase):
    """正常与潜在不返回 callee 都不能撤销已发生的原生 actual/formal 交付。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return execute_query

    def get_input_data(self):
        cases = (
            ("def helper(value):\n    return value\n", "    helper(data)\n    return 0\n"),
            ("def helper(value):\n    return not value\n", "    helper(data)\n    return 0\n"),
            ("", "    callback(data)\n    return 0\n"),
            ("def helper():\n    return 1\n", "    helper()\n    return 0\n"),
        )
        for helper, body in cases:
            with TemporaryDirectory(prefix="rqg-call-observation-") as directory:
                source = (
                    "from typing import TypedDict\nclass Payload(TypedDict):\n    id: int\n"
                    "def produce() -> Payload:\n    return {\"id\": 1}\n" + helper
                    + "def consume(data: Payload, callback):\n" + body
                    + "def run(callback):\n    return consume(produce(), callback)\n"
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
        yield "NORMAL_DELIVERY"
        yield "DELIVERY_BEFORE_OPEN_CALLEE"
        yield "OPEN_DISPATCH"
        yield "UNRELATED_COMPLETE_CALL"

    def equals(self, expected, actual):
        if actual != 0:
            return False
        result = json.loads(sys.stdout.getvalue())
        closure = result["coverage"]["usage_closure"]
        certificates = [cert for scope in closure["consumer_scopes"] for cert in scope["certificates"]]
        if not certificates or any("call_completion" not in cert["control"] for cert in certificates):
            return False
        if closure["whole_program_unused"] != "NOT_PROVEN" or closure["all_path_must"] != "NOT_PROVEN":
            return False
        calls = [call for cert in certificates for call in cert["control"]["call_completion"]]
        bound = [row for inventory in closure["observation_inventories"] for row in inventory["observations"]
                 if row["kind"] == "CALL_ARGUMENT_BINDING"]
        if expected in ("NORMAL_DELIVERY", "DELIVERY_BEFORE_OPEN_CALLEE"):
            if not bound or any(row["phase"] != "BeforeEffects" for row in bound):
                return False
            public = [row for row in result["usage_witnesses"]
                      if row["boundary"]["kind"] == "CALL_ARGUMENT_OBSERVATION"]
            if len(public) != 1 or "parameter" in public[0]["boundary"]:
                return False
            identity = public[0]["boundary"]["observation"]
            if not identity["caller_procedure_id"] or not isinstance(identity["call_site_id"], int):
                return False
            if identity["native_basis"] != ["CallBindings", "IcfgProvider.call_transfers"]:
                return False
            if not all(cert["control"]["all_local_paths_must"] == "PROVEN" for cert in certificates):
                return False
            completion = "PROVEN" if expected == "NORMAL_DELIVERY" else "OPEN"
            return bool(calls) and all(call["normal_completion"] == completion for call in calls)
        if expected == "OPEN_DISPATCH":
            return not bound and all(cert["negative_certificate"]["status"] == "OPEN"
                                     and cert["control"]["all_local_paths_must"] != "PROVEN" for cert in certificates)
        return not bound and all(cert["negative_certificate"]["status"] == "CLOSED"
                                 and cert["observation"] == "UNUSED_IN_THIS_CONSUMER_INVOCATION" for cert in certificates)
