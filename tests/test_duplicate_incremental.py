"""Check unchanged, changed, renamed and retired QG021 buckets."""

from rqgtest import CaseConfig, TestCase
from runtime.src.scanner import RepositoryScanner
from tests.utils.duplicate_incremental_probe import (
    compare_duplicate_scan,
    prepare_duplicate_scans,
)


class DuplicateBucketCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return RepositoryScanner.scan

    def get_input_data(self):
        yield from prepare_duplicate_scans()

    def get_output_data(self):
        for label, visits, calls, paths in [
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
        ]:
            yield "incremental", label, visits, calls, paths
            yield "cold", label, None, None, None

    def equals(self, expected, actual):
        return compare_duplicate_scan(expected, actual)
