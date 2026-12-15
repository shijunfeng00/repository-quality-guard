"""Consume the official rqgtest/result/v1 protocol with checked source identity."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping

from rqgtest.protocol import validate_result_v1


def consume_result_v1(
    record: Mapping[str, object],
    source_bytes: Mapping[str, bytes],
    language: str,
    target: str,
) -> dict[str, object]:
    """Validate one authentic test ledger against actual source bytes.

    Args:
        record: Canonical rqgtest/result/v1 record produced by the SDK.
        source_bytes: Actual test-source bytes keyed by the producer's source identity.
        language: Expected language, independent of filename heuristics.
        target: Expected execution target, independent of display sample names.

    Returns:
        Bounded observed counts and verified source identities. Successful tests
        are observations, not proof of exhaustive behavioral coverage.

    Raises:
        ValueError: Protocol, count, expected identity, or source mismatch.
    """
    validate_result_v1(record)
    if record["language"] != language or record["target"] != target:
        raise ValueError("rqgtest result target or language mismatch")
    expected_hashes = record["case_sha256"]
    if not expected_hashes or not isinstance(source_bytes, Mapping):
        raise ValueError("rqgtest result requires real source identities")
    if set(source_bytes) != set(expected_hashes):
        raise ValueError("rqgtest test-source identity set mismatch")
    for path, expected_hash in expected_hashes.items():
        data = source_bytes[path]
        if type(data) is not bytes or hashlib.sha256(data).hexdigest() != expected_hash:
            raise ValueError(f"rqgtest test-source SHA256 mismatch: {path}")
    samples = record["samples"]
    return {
        "language": language,
        "target": target,
        "case_sha256": dict(expected_hashes),
        "observed": {
            "total": record["total"],
            "passed": record["passed"],
            "failed": sum(sample["status"] == "FAIL" for sample in samples),
            "invalid_samples": sum(sample["status"] == "INVALID" for sample in samples),
        },
        "succeeded": record["succeeded"],
        "coverage": "OBSERVED_ONLY",
    }
