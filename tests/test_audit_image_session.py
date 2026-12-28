"""Snapshot ownership and actual Graph operation contracts."""

import hashlib

from rqgtest import CaseConfig, StatefulTestCase, TestCase

from runtime.src.evidence_lookup import query_graph
from runtime.src.native_audit import CURRENT_IMAGE
from runtime.src.scanner import RepositoryScanner
from tests.utils.audit_image_probe import (
    image_lifetime_inputs,
    image_query_inputs,
    scanner_image_metrics,
    scanner_session_inputs,
)


class AuditImageImportCase(StatefulTestCase):
    """Base, staged and live captures must each bind a different callee."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return query_graph

    def get_input_data(self):
        yield from image_query_inputs()

    def get_output_data(self):
        for name in ("a", "b", "c"):
            observations = {}
            for attempt in range(2):
                yield "first", name, observations
                yield "duplicate", name, observations
                yield "declarations", name, observations
                if attempt:
                    yield RuntimeError
                    yield RuntimeError

    def equals(self, expected, actual):
        if expected is RuntimeError:
            return isinstance(actual, RuntimeError) and "snapshot changed" in str(
                actual
            )
        stage, name, observations = expected
        if stage == "first":
            observations["imports"] = actual
            record = actual.records[0]
            identity = actual.snapshot["sha256"]
            digest = hashlib.sha256(
                f"from {name} import {name}\n{name}()\n".encode()
            ).hexdigest()
            image = CURRENT_IMAGE.get()
            return (
                record["resolution"]["target_files"] == [name + ".py"]
                and record["local_name"] == name
                and record["source_sha256"] == digest
                and actual.snapshot["coverage"]["listing_complete"]
                and actual.provider_run["store"]["mode"] == "persistent"
                and actual.provider_run["store"]["root"] == str(image.origin)
                and identity == observations.setdefault("identity", identity)
            )
        imports = observations["imports"]
        if stage == "duplicate":
            return actual == imports
        image = CURRENT_IMAGE.get()
        return (
            imports.snapshot == actual.snapshot
            and image.starts == 1
            and image.requests == 2
            and image.hits == 1
            and image.bytes_written == 74
        )


class AuditImageLifetimeCase(TestCase):
    """No-candidate, exception and cancellation paths are bounded."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return query_graph

    def get_input_data(self):
        yield from image_lifetime_inputs()

    def get_output_data(self):
        yield True
        yield True

    def equals(self, expected, actual):
        return (not actual.query_failed) is expected


class AuditScannerUnionCase(TestCase):
    """Production and test requests share a child and retain distinct results."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return RepositoryScanner.scan

    def get_input_data(self):
        yield from scanner_session_inputs()

    def get_output_data(self):
        for production, combined in (
            ([], []),
            ([(1, 1, 0)], [(1, 1, 1)]),
            ([(1, 1, 0)], [(1, 2, 1)]),
        ):
            references = {}
            for include_tests in (False, True):
                yield include_tests, references, None
            yield False, references, production
            yield True, references, combined

    def equals(self, expected, actual):
        include_tests, references, metrics = expected
        observed = actual.to_dict()
        if metrics is None:
            references[include_tests] = observed
            return isinstance(observed, dict)
        return (
            observed == references[include_tests] and scanner_image_metrics() == metrics
        )
