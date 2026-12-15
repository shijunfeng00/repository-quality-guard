"""完成性只受原生入口可达调用约束；保留死代码的源码账目不能污染证书。"""
import argparse
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase
from runtime.src.evidence_lookup import add_arguments, execute_query


class ReachableCallCompletionCase(TestCase):
    """同一个未解析调用位于 return 前后，公开完成性必须有不同裁决。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return execute_query

    def get_input_data(self):
        fixtures = Path(__file__).resolve().parents[1] / "test_support/fixtures/contract_reachable_completion"
        for filename in ("unreachable_call.txt", "reachable_call.txt"):
            with TemporaryDirectory(prefix="rqg-reachable-completion-") as directory:
                (Path(directory) / "case.py").write_bytes((fixtures / filename).read_bytes())
                parser = argparse.ArgumentParser()
                add_arguments(parser)
                args = parser.parse_args([
                    "--contract-evidence", "--repo", directory,
                    "--symbol", "case.consume", "--file", "case.py",
                ])
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    yield ((args,), {})

    def get_output_data(self):
        yield "UNREACHABLE_CALL"
        yield "REACHABLE_CALL"

    def equals(self, expected, actual):
        if actual != 0:
            return False
        result = json.loads(sys.stdout.getvalue())
        closure = result["coverage"]["usage_closure"]
        if closure["whole_program_unused"] != "NOT_PROVEN" or closure["all_path_must"] != "NOT_PROVEN":
            return False
        certificates = [cert for scope in closure["consumer_scopes"] for cert in scope["certificates"]]
        if not certificates or any(cert.get("formal_delivery") != "PROVEN" for cert in certificates):
            return False
        controls = [cert["control"] for cert in certificates]
        calls = [call for control in controls for call in control.get("call_completion", [])]
        if not calls or any(call["caller_evaluation"] != "PROVEN_AT_CALL_POINT" for call in calls):
            return False
        selected = closure["selected_consumer_invocations"]
        if expected == "UNREACHABLE_CALL":
            return (all(call["normal_completion"] == "PROVEN" for call in calls)
                    and all(control["all_local_paths_must"] == "PROVEN" for control in controls)
                    and selected["status"] == "CLOSED"
                    and selected["all_local_paths_must"] == "PROVEN")
        return (all(call["normal_completion"] == "OPEN" for call in calls)
                and all(control["all_local_paths_must"] != "PROVEN" for control in controls)
                and selected["all_local_paths_must"] != "PROVEN")
