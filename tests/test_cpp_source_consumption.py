"""无编译数据库的简单链，以及引用逃逸、重载、条件编译反例。"""

from rqgtest import CaseConfig, TestCase

from runtime.src.call_chain_rules import single_use_chain_findings
from runtime.src.cpp_topology import native_certified_cpp_calls
from tests.utils.cpp_native_proof_support import (
    cpp_rule_inputs,
    cpp_snapshot_inputs,
    source_consumption_projects,
)


class SourceConsumptionCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return native_certified_cpp_calls

    def get_input_data(self):
        yield from cpp_snapshot_inputs(source_consumption_projects())

    def get_output_data(self):
        yield 3
        for _ in range(4):
            yield None

    def equals(self, expected, actual):
        if actual is None:
            return expected is None
        _, receipt = actual
        return len(receipt["calls"]) == expected


class SourceConsumptionRuleCase(TestCase):
    """A single certified chain produces one QG168 finding."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return single_use_chain_findings

    def get_input_data(self):
        yield from cpp_rule_inputs(
            source_consumption_projects(include_unverified=False)
        )

    def get_output_data(self):
        yield 1

    def equals(self, expected, actual):
        return len(actual) == expected
