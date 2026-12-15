"""None 消费合同。通过真实源码图和 SEM 验证两类证据。"""

from rqgtest import CaseConfig, TestCase
from test_support.none_consumer_inputs import examples, observe_guards


class NoneConsumerContractCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return observe_guards

    def get_input_data(self):
        for source, _ in examples():
            yield (source,), {}

    def get_output_data(self):
        for _, expected in examples():
            yield expected

    def equals(self, expected, actual):
        return expected == actual
