"""Snapshot ownership and actual Graph operation contracts."""

import hashlib

from rqgtest import CaseConfig, TestCase
from test_support.audit_image_probe import (
    image_failure_observation,
    image_query_observation,
)


class AuditImageImportCase(TestCase):
    """Base, staged and live captures must each bind a different callee."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return image_query_observation

    def get_input_data(self):
        for mode in ("base", "index", "worktree"):
            yield (mode,), {}

    def get_output_data(self):
        yield from ("a", "b", "c")

    def equals(self, expected, actual):
        digest = hashlib.sha256(
            f"from {expected} import {expected}\n{expected}()\n".encode()
        ).hexdigest()
        return (
            len(actual) == 2
            and actual[0] == actual[1]
            and all(
                item["target"] == [expected + ".py"]
                and item["local"] == expected
                and item["digest"] == digest
                and item["same_query"]
                and item["same_source"]
                and item["same_process"]
                and item["complete"]
                and item["store"] == "persistent"
                and item["original"]
                and item["pids"] == 1
                and item["requests"] == 2
                and item["hits"] == 1
                and item["bytes"] == 74
                for item in actual
            )
        )


class AuditImageLifetimeCase(TestCase):
    """No-candidate, exception and cancellation paths are bounded."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return image_failure_observation

    def get_input_data(self):
        yield (), {}

    def get_output_data(self):
        yield True

    def equals(self, expected, actual):
        return actual is expected


class AuditScannerUnionCase(TestCase):
    """Production and test requests share a child and retain distinct results."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        from test_support.audit_image_probe import scanner_session_observation

        return scanner_session_observation

    def get_input_data(self):
        yield (), {}

    def get_output_data(self):
        yield [
            ("none", False, []),
            ("none", True, []),
            ("prod", False, [(1, 1, 0)]),
            ("prod", True, [(1, 1, 1)]),
            ("both", False, [(1, 1, 0)]),
            ("both", True, [(1, 2, 1)]),
        ]

    def equals(self, expected, actual):
        return expected == actual
