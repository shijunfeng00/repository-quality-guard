"""Native Python observable Case example for the multi-language protocol gate."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from rqgtest import TestCase, TestUnit, BatchResult
from rqgtest.protocol import to_result_v1
from calculator import add


class AddCase(TestCase):
    """Compare independent expected sums against the real calculator API."""

    def get_enterpoint(self):
        """Return the actual public production function."""
        return add

    def get_input_data(self):
        """Return independent production invocation tuples."""
        return [((1, 1), {}), ((2, 1), {}), ((3, 1), {})]

    def get_output_data(self):
        """Return expected outcomes independent of the production function."""
        return [2, 3, 5]

    def equals(self, expected, actual):
        """Compare observable values."""
        return expected == actual


def main():
    """Execute a real Case and emit the result protocol to standard output."""
    source = Path(add.__code__.co_filename).resolve()
    samples = TestUnit.run(AddCase(), "add")
    report = to_result_v1(BatchResult(tuple(samples)), target="calculator.add",
                          case_sha256={str(source): hashlib.sha256(source.read_bytes()).hexdigest()})
    print(json.dumps(report))


if __name__ == "__main__":
    main()
