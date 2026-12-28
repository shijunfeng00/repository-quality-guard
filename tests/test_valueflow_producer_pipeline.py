"""原生同值来源、跨过程值域和真实存储 Producer 的独立需求合同。"""

import ast

from rqgtest import CaseConfig, TestCase

from runtime.src.evidence_lookup import query_graph
from runtime.src.evidence_parameters import local_default_contract_findings
from runtime.src.native_value_origins import NativeScalarOrigins
from runtime.src.protocol_producer_contract import protocol_output_contracts
from tests.utils.valueflow_producer_inputs import (
    forwarding_inputs,
    native_lookup_inputs,
    native_query_inputs,
    storage_producer_inputs,
)


class SourceForwardingPipelineCase(TestCase):
    """调用间真实值域的冷暖一致。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return local_default_contract_findings

    def get_input_data(self):
        yield from forwarding_inputs()

    def get_output_data(self):
        observations = {}
        yield (
            "initial",
            observations,
            [
                ("mixed.consume", "unused_default"),
                ("owner.consume", "unreachable_none_guard"),
                ("owner.consume", "unused_default"),
            ],
        )
        yield "initial", observations, None
        yield (
            "changed",
            observations,
            [
                ("mixed.consume", "unused_default"),
                ("owner.consume", "unused_default"),
            ],
        )
        yield "changed", observations, None

    def equals(self, expected, actual):
        phase, observations, keys = expected
        if keys is None:
            return actual == observations[phase]
        observations[phase] = actual
        return keys == sorted(
            (row.symbol, row.evidence["semantic_review_kind"])
            for row in actual
            if row.code == "QG247"
        )


class NativeScalarOriginQueryCase(TestCase):
    """真实 flow-state 查询包含原生同值来源。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return query_graph

    def get_input_data(self):
        yield from native_query_inputs()

    def get_output_data(self):
        yield True, True

    def equals(self, expected, actual):
        return expected == (
            not actual.query_failed,
            any("scalar_value_origins" in row for row in actual.records),
        )


class NativeScalarOriginPipelineCase(TestCase):
    """新编译的原生 provider 区分复制与重绑。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return NativeScalarOrigins.lookup

    def get_input_data(self):
        yield from native_lookup_inputs()

    def get_output_data(self):
        yield "ok"
        yield None

    def equals(self, expected, actual):
        if expected is None:
            return actual is None
        return bool(
            actual
            and isinstance(actual[0], ast.Constant)
            and actual[0].value == expected
            and actual[1]["witness_events"]
        )


class StorageProducerPipelineCase(TestCase):
    """原始语料和独立变化对照，保留外部协议开放边界。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return protocol_output_contracts

    def get_input_data(self):
        yield from storage_producer_inputs()

    def get_output_data(self):
        observations = {}
        yield (
            "initial",
            observations,
            (
                1,
                ["chunk_id", "doc_id", "doc_type"],
                2,
                "-1",
                ["did and cid >= 0"],
                "UNKNOWN_EXTERNAL_DATA_AND_EFFECTS",
            ),
        )
        yield "warm", observations, True
        yield "index", observations, True
        yield "cold", observations, True
        yield "projection", observations, True

    def equals(self, expected, actual):
        phase, observations, value = expected
        if phase == "initial":
            observations["initial"] = actual
            row = actual[("engine/knowledge_graph_query.py", 631, 31, "ts", "chunk_id")]
            return value == (
                len(actual),
                row["projected_writer_common_fields"],
                len(row["producer_writes"]),
                row["default_expression"],
                [item["condition"] for item in row["consumer_conditions"]],
                row["business_obligation"],
            )
        if phase == "warm":
            return (actual == observations["initial"]) is value
        if phase == "index":
            observations["index"] = actual
        if phase == "cold":
            return (actual == observations["index"]) is value
        return (not actual) is value
