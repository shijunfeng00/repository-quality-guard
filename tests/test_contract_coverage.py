"""通过公开 Evidence 查询验证调用交付与覆盖结论的边界。"""

from __future__ import annotations

import argparse
import io
import json
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from rqgtest import CaseConfig, TestCase

from runtime.src import evidence_lookup


class RepeatedCallDeliveryBeforeRebindingCase(TestCase):
    """同一 Producer 的两次交付分别可见，形参重绑定不追溯抹去交付。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return evidence_lookup.execute_query

    def get_input_data(self):
        source = (
            "from typing import TypedDict\n"
            "\n"
            "class Payload(TypedDict):\n"
            "    id: int\n"
            "\n"
            'payload: Payload = {"id": 1}\n'
            "\n"
            "def consume(data: Payload):\n"
            '    data = {"id": 2}\n'
            '    return data["id"]\n'
            "\n"
            "def dispatch():\n"
            "    consume(payload)\n"
            "    consume(payload)\n"
        )
        with tempfile.TemporaryDirectory(prefix="rqg-coverage-repeated-") as root:
            (Path(root) / "sample.py").write_text(source, encoding="utf-8")
            parser = argparse.ArgumentParser()
            evidence_lookup.add_arguments(parser)
            parsed = parser.parse_args(
                [
                    "--contract-evidence",
                    "--repo",
                    root,
                    "--symbol",
                    "sample.consume",
                    "--file",
                    "sample.py",
                ]
            )
            # 生成器持有 CLI 输出上下文；只有 TestUnit 调用真实生产入口。
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                yield ((parsed,), {})

    def get_output_data(self):
        yield {
            "return_code": 0,
            "producer": "sample.payload",
            "consumer": "sample.consume",
            "call_lines": {13, 14},
        }

    def equals(self, expected, actual):
        if not (actual == expected["return_code"]):
            return False
        document = json.loads(sys.stdout.getvalue())
        if not (document["schema"] == "rqg.graph.contract_evidence.v1"):
            return False
        if not (document["provider"] == "bifrost-native"):
            return False
        closure = document["coverage"]["usage_closure"]
        if not (closure["scope"] == "EXPLICIT_VALUE_FLOW_ENDPOINTS"):
            return False
        if not (
            closure["source_snapshot_sha256"] == document["source_snapshot"]["sha256"]
        ):
            return False
        if not (
            closure["target_declaration_id"] == document["target"]["declaration_id"]
        ):
            return False
        if not (closure["observation_inventory"] == "OPEN"):
            return False
        if not (closure["all_path_must"] == "NOT_PROVEN"):
            return False
        if not (closure["whole_program_unused"] == "NOT_PROVEN"):
            return False
        if not (document["coverage"]["usage_observation"] == "SOURCE_BOUND_MAY"):
            return False

        delivered_lines = set()
        for witness in document["usage_witnesses"]:
            if not (witness["proof"] == "SOURCE_BOUND_MAY"):
                return False
            if not (witness["boundary"]["kind"] != "FIELD_READ"):
                return False
            if (
                witness["producer"] == expected["producer"]
                and witness["consumer"] == expected["consumer"]
                and witness["boundary"]["kind"] == "CALL_ARGUMENT_BINDING"
            ):
                for call in witness["boundary"]["call_sites"]:
                    if not (call["actual_argument"]["path"] == "sample.py"):
                        return False
                    delivered_lines.add(call["actual_argument"]["range"]["start_line"])
        if not (delivered_lines == expected["call_lines"]):
            return False

        observed_lines = set()
        if not (closure["native_queries"]):
            return False
        for query in closure["native_queries"]:
            if not (query["scope"] == "EXPLICIT_VALUE_FLOW_ENDPOINTS"):
                return False
            sources = {source["source_id"]: source for source in query["sources"]}
            for sink in query["sinks"]:
                outcome = sink["native_outcome"]
                if outcome not in {"REACHED", "NOT_REACHED", "INCONCLUSIVE"}:
                    return False
                if outcome == "NOT_REACHED":
                    if query["native_complete"] is not True:
                        return False
                    if not (sink["meetings"] == []):
                        return False
                for meeting in sink["meetings"]:
                    if not (outcome == "REACHED"):
                        return False
                    if meeting["source_id"] not in sources:
                        return False
                if (
                    sink["kind"] == "CALL_ARGUMENT_BINDING"
                    and outcome == "REACHED"
                    and any(
                        meeting["may_status"] == "Proven"
                        and sources[meeting["source_id"]]["producer"]
                        == expected["producer"]
                        for meeting in sink["meetings"]
                    )
                ):
                    if not (sink["phase"] == "BeforeEffects"):
                        return False
                    observed_lines.add(sink["source"]["range"]["start_line"])
        if not (expected["call_lines"] <= observed_lines):
            return False
        if not (document["effects"] == []):
            return False
        return True


class OpenCallBranchRetainsPositiveMayCase(TestCase):
    """一条分支存在实际交付，另一条未知回调分支仍要求开放覆盖。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return evidence_lookup.execute_query

    def get_input_data(self):
        source = (
            "from typing import TypedDict\n"
            "\n"
            "class Payload(TypedDict):\n"
            "    id: int\n"
            "\n"
            'payload: Payload = {"id": 1}\n'
            "\n"
            "def consume(data: Payload):\n"
            "    return None\n"
            "\n"
            "def dispatch(flag, callback):\n"
            "    if flag:\n"
            "        consume(payload)\n"
            "    else:\n"
            "        callback(payload)\n"
        )
        with tempfile.TemporaryDirectory(prefix="rqg-coverage-open-") as root:
            (Path(root) / "sample.py").write_text(source, encoding="utf-8")
            parser = argparse.ArgumentParser()
            evidence_lookup.add_arguments(parser)
            parsed = parser.parse_args(
                [
                    "--contract-evidence",
                    "--repo",
                    root,
                    "--symbol",
                    "sample.consume",
                    "--file",
                    "sample.py",
                ]
            )
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                yield ((parsed,), {})

    def get_output_data(self):
        yield {
            "return_code": 0,
            "producer": "sample.payload",
            "consumer": "sample.consume",
            "known_call_line": 13,
        }

    def equals(self, expected, actual):
        if not (actual == expected["return_code"]):
            return False
        document = json.loads(sys.stdout.getvalue())
        if not (document["schema"] == "rqg.graph.contract_evidence.v1"):
            return False
        if not (document["provider"] == "bifrost-native"):
            return False
        closure = document["coverage"]["usage_closure"]
        if not (closure["scope"] == "EXPLICIT_VALUE_FLOW_ENDPOINTS"):
            return False
        if not (
            closure["source_snapshot_sha256"] == document["source_snapshot"]["sha256"]
        ):
            return False
        if not (
            closure["target_declaration_id"] == document["target"]["declaration_id"]
        ):
            return False
        if not (closure["observation_inventory"] == "OPEN"):
            return False
        if not (closure["all_path_must"] == "NOT_PROVEN"):
            return False
        if not (closure["whole_program_unused"] == "NOT_PROVEN"):
            return False
        if not (closure["open_reasons"]):
            return False
        if not (document["coverage"]["usage_observation"] == "SOURCE_BOUND_MAY"):
            return False
        if not (
            any(
                (
                    witness["producer"] == expected["producer"]
                    and witness["consumer"] == expected["consumer"]
                    and (witness["boundary"]["kind"] == "CALL_ARGUMENT_BINDING")
                    and any(
                        (
                            call["call_site"]["range"]["start_line"]
                            == expected["known_call_line"]
                            for call in witness["boundary"]["call_sites"]
                        )
                    )
                    for witness in document["usage_witnesses"]
                )
            )
        ):
            return False
        if not (
            all(
                (
                    witness["proof"] == "SOURCE_BOUND_MAY"
                    for witness in document["usage_witnesses"]
                )
            )
        ):
            return False
        if not (closure["native_queries"]):
            return False
        for query in closure["native_queries"]:
            if not (query["scope"] == "EXPLICIT_VALUE_FLOW_ENDPOINTS"):
                return False
            sources = {source["source_id"] for source in query["sources"]}
            for sink in query["sinks"]:
                if sink["native_outcome"] not in {
                    "REACHED",
                    "NOT_REACHED",
                    "INCONCLUSIVE",
                }:
                    return False
                if sink["native_outcome"] == "NOT_REACHED":
                    if query["native_complete"] is not True:
                        return False
                    if not (sink["meetings"] == []):
                        return False
                for meeting in sink["meetings"]:
                    if meeting["source_id"] not in sources:
                        return False
                    # Unproven meeting 也表示原生到达，不能转换成未使用证据。
                    if not (sink["native_outcome"] == "REACHED"):
                        return False
        if not (document["effects"] == []):
            return False
        return True


class MissingUsageEvidenceRemainsUnknownCase(TestCase):
    """没有已绑定 Producer 或没有调用路径都不足以证明全程序未使用。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return evidence_lookup.execute_query

    def get_input_data(self):
        sources = (
            (
                "from typing import TypedDict\n"
                "\n"
                "class Payload(TypedDict):\n"
                "    id: int\n"
                "\n"
                "def consume(data: Payload):\n"
                '    return data["id"]\n'
                "\n"
                "def dispatch(incoming: Payload):\n"
                "    consume(incoming)\n"
            ),
            (
                "from typing import TypedDict\n"
                "\n"
                "class Payload(TypedDict):\n"
                "    id: int\n"
                "\n"
                'payload: Payload = {"id": 1}\n'
                "\n"
                "def consume(data: Payload):\n"
                "    return None\n"
            ),
        )
        for source in sources:
            with tempfile.TemporaryDirectory(prefix="rqg-coverage-unknown-") as root:
                (Path(root) / "sample.py").write_text(source, encoding="utf-8")
                parser = argparse.ArgumentParser()
                evidence_lookup.add_arguments(parser)
                parsed = parser.parse_args(
                    [
                        "--contract-evidence",
                        "--repo",
                        root,
                        "--symbol",
                        "sample.consume",
                        "--file",
                        "sample.py",
                    ]
                )
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    yield ((parsed,), {})

    def get_output_data(self):
        yield {"return_code": 0, "usage_observation": "UNKNOWN"}
        yield {"return_code": 0, "usage_observation": "UNKNOWN"}

    def equals(self, expected, actual):
        if not (actual == expected["return_code"]):
            return False
        document = json.loads(sys.stdout.getvalue())
        if not (document["schema"] == "rqg.graph.contract_evidence.v1"):
            return False
        if not (document["provider"] == "bifrost-native"):
            return False
        if not (document["usage_witnesses"] == []):
            return False
        if not (
            document["coverage"]["usage_observation"] == expected["usage_observation"]
        ):
            return False
        closure = document["coverage"]["usage_closure"]
        if not (closure["scope"] == "EXPLICIT_VALUE_FLOW_ENDPOINTS"):
            return False
        if not (
            closure["source_snapshot_sha256"] == document["source_snapshot"]["sha256"]
        ):
            return False
        if not (
            closure["target_declaration_id"] == document["target"]["declaration_id"]
        ):
            return False
        if not (closure["caller_inventory"] == "OPEN"):
            return False
        if not (closure["observation_inventory"] == "OPEN"):
            return False
        if not (closure["all_path_must"] == "NOT_PROVEN"):
            return False
        if not (closure["whole_program_unused"] == "NOT_PROVEN"):
            return False
        if not (closure["open_reasons"]):
            return False
        for query in closure["native_queries"]:
            for sink in query["sinks"]:
                if sink["native_outcome"] == "NOT_REACHED":
                    if query["native_complete"] is not True:
                        return False
                    if not (sink["meetings"] == []):
                        return False
        if not (document["effects"] == []):
            return False
        return True
