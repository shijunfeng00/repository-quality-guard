"""Bifrost and Tree-sitter agreement retains UNKNOWN for missing call coverage."""

from __future__ import annotations

from rqgtest import CaseConfig, TestCase

from runtime.src.call_chain_rules import single_use_chain_findings
from runtime.src.cpp_topology import native_certified_cpp_calls
from tests.utils.cpp_native_proof_support import (
    call_proof_projects,
    cpp_rule_inputs,
    cpp_snapshot_inputs,
)


class NativeCppCallProofCase(TestCase):
    """Exact single call, exact duplicate call and open implicit-call case."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return native_certified_cpp_calls

    def get_input_data(self):
        yield from cpp_snapshot_inputs(call_proof_projects())

    def get_output_data(self):
        yield 3
        yield 4
        yield None

    def equals(self, expected, actual):
        if actual is None:
            return expected is None
        _, receipt = actual
        return len(receipt["calls"]) == expected


class NativeCppCallProofRuleCase(TestCase):
    """Certified duplicate calls break the QG168 chain."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return single_use_chain_findings

    def get_input_data(self):
        yield from cpp_rule_inputs(call_proof_projects(include_unverified=False))

    def get_output_data(self):
        yield 1
        yield 0

    def equals(self, expected, actual):
        return len(actual) == expected
