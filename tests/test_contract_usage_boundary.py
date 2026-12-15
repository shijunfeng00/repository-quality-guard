"""Independent C07 generic Usage Boundary acceptance cases."""

from rqgtest import CaseConfig, TestCase
from runtime.src.evidence_lookup import execute_query
from test_support.contract_usage_fixture import (
    contract_usage_inputs,
    contract_usage_outputs,
    contract_query_observation,
    usage_boundary_matches,
)


class ContractCallArgumentBoundaryCase(TestCase):
    """C07-17: plain actual-to-formal delivery is sufficient Usage."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return execute_query

    def get_input_data(self):
        yield from contract_usage_inputs(("C07-17",))

    def get_output_data(self):
        yield from contract_usage_outputs(("C07-17",))

    def equals(self, expected, actual):
        actual = contract_query_observation(actual)
        return usage_boundary_matches(expected, actual)


class ContractFieldReadBoundaryCase(TestCase):
    """C07-18: a real field read is an observation before an arbitrary call."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return execute_query

    def get_input_data(self):
        yield from contract_usage_inputs(("C07-18",))

    def get_output_data(self):
        yield from contract_usage_outputs(("C07-18",))

    def equals(self, expected, actual):
        actual = contract_query_observation(actual)
        return usage_boundary_matches(expected, actual)
