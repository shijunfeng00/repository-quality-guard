"""从公开 Evidence 验收调用范围、返回全集与消费端完成性在同一流水线生效。"""

import argparse
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase

from runtime.src.evidence_lookup import add_arguments, execute_query


from test_support.contract_pipeline_fixture import CONTRACT_PIPELINE_SCENARIOS


class ContractPipelineIntegrationCase(TestCase):
    """独立源码语义要求有界正证书，外部入口始终不能升级为整程序证明。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """使用用户实际调用的公开 contract-evidence 命令。"""
        return execute_query

    def get_input_data(self):
        """普通返回、两个返回分支和额外反射入口共享同一消费语义。"""
        for source, _count in CONTRACT_PIPELINE_SCENARIOS:
            with TemporaryDirectory(prefix="rqg-contract-pipeline-") as directory:
                path = Path(directory) / "pipeline.py"
                path.write_text(source, encoding="utf-8")
                parser = argparse.ArgumentParser()
                add_arguments(parser)
                args = parser.parse_args(
                    [
                        "--contract-evidence",
                        "--repo",
                        directory,
                        "--file",
                        "pipeline.py",
                        "--symbol",
                        "pipeline.consume",
                    ]
                )
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    yield (args,), {}

    def get_output_data(self):
        """所有给定返回值交付后均先完成纯 helper，再被 consumer 返回观察。"""
        for source, count in CONTRACT_PIPELINE_SCENARIOS:
            yield count, hashlib.sha256(source.encode("utf-8")).hexdigest()

    def equals(self, expected, actual):
        """验证最终汇总确实消费三个原生证书，并核对一致的源码身份。"""
        return_count, source_sha256 = expected
        if actual != 0:
            return False
        document = json.loads(sys.stdout.getvalue())
        closure = document["coverage"]["usage_closure"]
        if not {
            "written_invocation_inventory",
            "producer_return_inventories",
            "selected_consumer_invocations",
        }.issubset(closure):
            return False
        if not (
            closure["source_snapshot_sha256"] == document["source_snapshot"]["sha256"]
        ):
            return False
        if not (
            closure["all_path_must"] == closure["whole_program_unused"] == "NOT_PROVEN"
        ):
            return False
        written = closure["written_invocation_inventory"]
        if not (written["status"] == "CLOSED"):
            return False
        if not (written["external_runtime_entries"] == "OPEN"):
            return False
        if written["invocation_count"] != 1:
            return False
        entries = closure["entry_coverage"]
        if not (
            entries and all((row["source_sha256"] == source_sha256 for row in entries))
        ):
            return False
        if not (all((row["entry_inventory"] == "open" for row in entries))):
            return False
        inventories = [
            row
            for row in closure["producer_return_inventories"]
            if row["producer"] == "pipeline.produce"
        ]
        if not (inventories):
            return False
        if not (all((row["status"] == "CLOSED" for row in inventories))):
            return False
        if not (
            all((row["native_return_count"] == return_count for row in inventories))
        ):
            return False
        if not (
            all((row["selected_return_count"] == return_count for row in inventories))
        ):
            return False
        scopes = closure["consumer_scopes"]
        if not (scopes):
            return False
        for scope in scopes:
            coverage = scope["producer_return_coverage"]
            if not (coverage["status"] == "CLOSED"):
                return False
            if not (coverage["return_inventory_complete"]):
                return False
            if not (coverage["dispatch_coverage_complete"]):
                return False
            if not (coverage["all_native_deliveries_proven"]):
                return False
            if not (coverage["all_local_paths_must"] == "PROVEN"):
                return False
            if not (
                coverage["unused_in_selected_consumer_invocations"] == "NOT_PROVEN"
            ):
                return False
            if not (len(coverage["source_ids"]) == return_count):
                return False
            if not (scope["certificates"]):
                return False
            for certificate in scope["certificates"]:
                control = certificate["control"]
                if not (control["all_local_paths_must"] == "PROVEN"):
                    return False
                calls = control["call_completion"]
                if not (
                    calls
                    and all((row["normal_completion"] == "PROVEN" for row in calls))
                ):
                    return False
                if not (
                    all(
                        (
                            row["caller_evaluation"] == "PROVEN_AT_CALL_POINT"
                            for row in calls
                        )
                    )
                ):
                    return False
        aggregate = closure["selected_consumer_invocations"]
        return (
            aggregate["status"] == "CLOSED"
            and aggregate["all_local_paths_must"] == "PROVEN"
        )
