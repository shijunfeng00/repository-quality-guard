"""None 消费合同。通过真实源码图和 SEM 验证两类证据。"""

from rqgtest import CaseConfig, TestCase
from runtime.src.evidence_parameters import local_default_contract_findings
from tests.utils.none_consumer_inputs import (
    examples,
    guard_graph_input,
    observed_guards,
)


class NoneConsumerContractCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return local_default_contract_findings

    def get_input_data(self):
        for source, _ in examples():
            yield from guard_graph_input(source)

    def get_output_data(self):
        for _, expected in examples():
            yield expected

    def equals(self, expected, actual):
        return expected == observed_guards(actual)
