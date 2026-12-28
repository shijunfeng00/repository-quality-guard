"""Public native variable Evidence cases."""

import subprocess

from rqgtest import CaseConfig, TestCase
from tests.utils.variable_context_probe import (
    check_branch_alias,
    check_call_branches,
    check_owner_isolation,
    check_rag_calls,
    check_rag_local,
    check_rag_parameters,
    variable_document,
    variable_query_inputs,
)


class ContextParameterReadsCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        yield from variable_query_inputs("parameters")

    def get_output_data(self):
        yield True

    def equals(self, expected, actual):
        return check_rag_parameters(variable_document(actual)) is expected


class ContextLocalOriginsCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        yield from variable_query_inputs("local")

    def get_output_data(self):
        yield True

    def equals(self, expected, actual):
        return check_rag_local(variable_document(actual)) is expected


class ContextCallProducersCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        yield from variable_query_inputs("calls")

    def get_output_data(self):
        yield True

    def equals(self, expected, actual):
        return check_rag_calls(variable_document(actual)) is expected


class ContextOwnerIsolationCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        yield from variable_query_inputs("owners")

    def get_output_data(self):
        observed = {}
        for symbol in ("owner", "owner.shadow", "owner.capture"):
            yield True, symbol, observed

    def equals(self, expected, actual):
        accepted, symbol, observed = expected
        return (
            check_owner_isolation(variable_document(actual), symbol, observed)
            is accepted
        )


class ContextBranchAliasCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        yield from variable_query_inputs("branch")

    def get_output_data(self):
        yield True

    def equals(self, expected, actual):
        return check_branch_alias(variable_document(actual)) is expected


class ContextDynamicCallAndReturnBranchesCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        yield from variable_query_inputs("call_branches")

    def get_output_data(self):
        yield True

    def equals(self, expected, actual):
        return check_call_branches(variable_document(actual)) is expected
