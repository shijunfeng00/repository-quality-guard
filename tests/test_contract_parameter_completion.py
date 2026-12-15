"""An ordinary parameter read can preserve a synchronous body completion proof."""

import argparse
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase

from runtime.src.evidence_lookup import add_arguments, execute_query


class ContractParameterCompletionCase(TestCase):
    """Separate an inert formal read from runtime truth dispatch on that formal."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return execute_query

    def get_input_data(self):
        for returned in ("x", "not x"):
            with TemporaryDirectory(
                prefix="rqg-callee-parameter-completion-"
            ) as directory:
                (Path(directory) / "case.py").write_text(
                    "from typing import TypedDict\n"
                    "class Payload(TypedDict):\n    id: int\n"
                    'def produce() -> Payload:\n    return {"id": 1}\n'
                    f"def helper(x):\n    return {returned}\n"
                    "def consume(data: Payload):\n    helper(data)\n    return data\n"
                    "def run():\n    return consume(produce())\n",
                    encoding="utf-8",
                )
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
                        "case.consume",
                    ]
                )
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    yield (args,), {}

    def get_output_data(self):
        yield True
        yield False

    def equals(self, expected, actual):
        if not (actual == 0):
            return False
        document = json.loads(sys.stdout.getvalue())
        closure = document["coverage"]["usage_closure"]
        if not (closure["all_path_must"] == "NOT_PROVEN"):
            return False
        (control,) = [
            cert["control"]
            for scope in closure["consumer_scopes"]
            for cert in scope["certificates"]
        ]
        # 两个输入都在调用前把 data 交付给 helper；body 完成性仍按原 Oracle 区分。
        if not (control["all_local_paths_must"] == "PROVEN"):
            return False
        if not (not control["pre_observation_call_completion_open"]):
            return False
        if not (not control["pre_observation_runtime_execution_open"]):
            return False
        if not (
            any(
                (
                    row["kind"] == "CALL_ARGUMENT_BINDING"
                    and row["phase"] == "BeforeEffects"
                    and (
                        row["source"]["native_basis"]
                        == ["CallBindings", "IcfgProvider.call_transfers"]
                    )
                    for inventory in closure["observation_inventories"]
                    for row in inventory["observations"]
                )
            )
        ):
            return False
        if not (
            any(
                (
                    row["boundary"]["kind"] == "CALL_ARGUMENT_OBSERVATION"
                    for row in document["usage_witnesses"]
                )
            )
        ):
            return False
        completion = control["callee_body_completion"]
        normal = [
            row
            for row in control["matched_return_edges"]
            if row["kind"] == "NORMAL_RETURN"
        ]
        if not expected:
            return not completion and not normal
        if not (len(completion) == 1):
            return False
        if not (len(normal) == 1):
            return False
        (body,) = completion
        (edge,) = normal
        return (
            body["callee_body_normal_completion"] == "PROVEN"
            and body["scope"] == "CALLEE_BODY_AFTER_ENTRY_ONLY"
            and body["caller_evaluation_and_exceptional_continuation"] == "OPEN"
            and edge["callee"] == body["callee"]
            and edge["call_site_id"] == body["call_site_id"]
            and edge["proof"] == "PROVEN_COMPLETE_MATCHED_RETURN"
            and edge["scope"] == "IF_EXACT_CALLEE_ENTERED"
            and edge["caller_evaluation"] == "PROVEN_AT_CALL_POINT"
            and edge["caller_exceptional_continuation"]
            == "UNREACHABLE_AFTER_THIS_CALL_POINT"
            and edge["caller_evaluation_scope"]
            == "ONLY_THIS_CALL_POINT_NOT_ITS_PRECEDING_EVALUATIONS"
            and edge["callee_exit"]["source_sha256"]
            == edge["call_point"]["source_sha256"]
        )
