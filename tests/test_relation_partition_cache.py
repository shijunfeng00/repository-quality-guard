"""Verify independent module work counts and complete relation parity."""

from rqgtest import CaseConfig, TestCase
from test_support.relation_partition_probe import exercise_partitions


class RelationPartitionCacheCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return exercise_partitions

    def get_input_data(self):
        yield (), {}

    def get_output_data(self):
        yield [
            (
                "initial",
                [
                    "child.py",
                    "client.py",
                    "direct.py",
                    "dynamic.py",
                    "lib.py",
                    "parent.py",
                    "public.py",
                    "unrelated.py",
                ],
                ["child", "client", "direct", "dynamic", "lib", "parent", "unrelated"],
                [],
                1,
            ),
            ("unchanged", [], [], [], 1),
            (
                "two_edits",
                ["lib.py", "parent.py"],
                ["child", "client", "direct", "lib", "parent"],
                ["direct.py"],
                0,
            ),
            ("removal", ["other.py"], ["child", "client", "direct", "other"], [], 0),
            ("reexport", ["public.py"], ["client"], [], 0),
            ("previously_missing", ["lib.py"], ["direct", "lib"], [], 0),
            ("shadow", ["client.py"], ["client"], [], 0),
        ]

    def equals(self, expected, actual):
        return actual == expected
