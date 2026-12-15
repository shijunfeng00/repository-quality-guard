"""Check unchanged, changed, renamed and retired QG021 buckets."""

from rqgtest import CaseConfig, TestCase
from test_support.duplicate_incremental_probe import duplicate_observations


class DuplicateBucketCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return duplicate_observations

    def get_input_data(self):
        yield (), {}

    def get_output_data(self):
        yield [
            (
                "first",
                ["a.py", "b.py", "c.py", "d.py", "e.py", "f.py"],
                [["a.py", "b.py"], ["e.py", "f.py"]],
                ["b.py", "f.py"],
            ),
            ("warm", [], [], ["b.py", "f.py"]),
            ("edits", ["a.py", "c.py"], [["a.py", "d.py"]], ["d.py", "f.py"]),
            ("renamed", ["z.py"], [["d.py", "z.py"]], ["f.py", "z.py"]),
            ("removed", [], [], ["f.py"]),
        ]

    def equals(self, expected, actual):
        return expected == actual
