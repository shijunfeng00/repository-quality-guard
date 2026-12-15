"""Public native variable Evidence cases."""

from rqgtest import CaseConfig, TestCase
from test_support.variable_context_probe import (
    _rag_parameters,
    _rag_local,
    _rag_calls,
    _shadow_and_capture,
    _branch_alias,
    _call_branches,
)


class ContextParameterReadsCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return _rag_parameters

    def get_input_data(self):
        yield ((), {})

    def get_output_data(self):
        yield True

    def equals(self, expected, actual):
        return actual is expected


class ContextLocalOriginsCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return _rag_local

    def get_input_data(self):
        yield ((), {})

    def get_output_data(self):
        yield True

    def equals(self, expected, actual):
        return actual is expected


class ContextCallProducersCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return _rag_calls

    def get_input_data(self):
        yield ((), {})

    def get_output_data(self):
        yield True

    def equals(self, expected, actual):
        return actual is expected


class ContextOwnerIsolationCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return _shadow_and_capture

    def get_input_data(self):
        yield ((), {})

    def get_output_data(self):
        yield True

    def equals(self, expected, actual):
        return actual is expected


class ContextBranchAliasCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return _branch_alias

    def get_input_data(self):
        yield ((), {})

    def get_output_data(self):
        yield True

    def equals(self, expected, actual):
        return actual is expected


class ContextDynamicCallAndReturnBranchesCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return _call_branches

    def get_input_data(self):
        yield ((), {})

    def get_output_data(self):
        yield True

    def equals(self, expected, actual):
        return actual is expected
