"""Versioned, execution-independent rqgtest result protocol.

This module only projects an already-executed BatchResult. It never invokes a
production function, changes the Python TestUnit, or performs static QG audit.
Other language SDKs may produce the same wire contract without importing Python.
"""

from __future__ import annotations

import platform
import re
import sys
from typing import Mapping

from .core.result import BatchResult

PROTOCOL_VERSION = "rqgtest/result/v1"
_LANGUAGES = frozenset(
    ("python", "c", "cpp", "java", "typescript", "javascript", "go", "rust")
)
_STATUSES = frozenset(("PASS", "FAIL", "INVALID"))
_HASH = re.compile(r"[0-9a-f]{64}\Z")


def to_result_v1(
    report: BatchResult,
    *,
    target: str,
    case_sha256: Mapping[str, str],
    language: str = "python",
    executor: str = "rqgtest",
    runtime: str | None = None,
    platform_id: str | None = None,
) -> dict:
    """Project an execution report into the versioned cross-language format.
    Args:
        report: Completed sample ledger produced by rqgtest.
        target: Repository-relative identity of the audited production target.
        case_sha256: Source hashes keyed by discovered Case path.
        language: Target language identifier supported by protocol v1.
        executor: Name of the runner that produced the report.
        runtime: Optional runtime identity; defaults to the active Python version.
        platform_id: Optional platform identity; defaults to the current host.

    Returns:
        A protocol-v1 mapping containing environment and per-sample evidence.

    Raises:
        ValueError: The projected payload violates protocol-v1 invariants.
    """
    payload = {
        "protocol_version": PROTOCOL_VERSION,
        "executor": executor,
        "language": language,
        "target": target,
        "environment": {
            "runtime": runtime or f"{platform.python_implementation()} {sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
            "platform": platform_id or f"{sys.platform}/{platform.machine()}",
        },
        "passed": report.passed,
        "total": len(report.samples),
        "succeeded": report.succeeded,
        "invalid": report.invalid,
        "samples": [sample.to_dict() for sample in report.samples],
        "case_sha256": dict(case_sha256),
    }
    validate_result_v1(payload)
    return payload


def validate_result_v1(payload: object) -> None:
    """Validate protocol-v1 fields plus cross-field ledger invariants.
    Zero dependencies for a Python consumer. The JSON Schema under protocol/
    is the cross-language structural contract; this enforces its semantic
    invariants without requiring a network-accessible schema resolver.

    Args:
        payload: Decoded object expected to follow the protocol-v1 schema.

    Returns:
        None when every structural and semantic invariant is satisfied.

    Raises:
        ValueError: A field, type, hash, or ledger invariant is invalid.
    """
    def fail(reason: str) -> None:
        """Raise the protocol's consistent validation exception.
        Args:
            reason: Description of the failed structural or semantic check.

        Returns:
            Never returns normally. Validation stops with ValueError.

        Raises:
            ValueError: Always, with the protocol identifier and reason.
        """
        raise ValueError(f"Invalid rqgtest/result/v1: {reason}")

    if not isinstance(payload, dict):
        fail("root must be object")
    required = {
        "protocol_version", "executor", "language", "target", "environment",
        "passed", "total", "succeeded", "invalid", "samples", "case_sha256",
    }
    if set(payload) != required:
        fail(f"fields differ from v1 contract: {sorted(set(payload) ^ required)}")
    if payload["protocol_version"] != PROTOCOL_VERSION:
        fail("unsupported protocol version")
    if not isinstance(payload["language"], str) or payload["language"] not in _LANGUAGES:
        fail("unsupported language")
    for key in ("executor", "target"):
        if not isinstance(payload[key], str) or not payload[key]:
            fail(f"{key} must be nonempty string")
    env = payload["environment"]
    if not isinstance(env, dict) or not {"runtime", "platform"} <= set(env) or set(env) - {"runtime", "platform", "compiler"}:
        fail("invalid environment fields")
    for key in ("runtime", "platform"):
        if not isinstance(env[key], str) or not env[key]:
            fail(f"invalid environment.{key}")
    if "compiler" in env and not isinstance(env["compiler"], str):
        fail("invalid environment.compiler")
    if type(payload["total"]) is not int or type(payload["passed"]) is not int:
        fail("total and passed must be integers")
    if min(payload["total"], payload["passed"]) < 0:
        fail("negative counts")
    if type(payload["succeeded"]) is not bool:
        fail("succeeded must be boolean")
    if payload["invalid"] is not None and not isinstance(payload["invalid"], str):
        fail("invalid must be string or null")
    samples = payload["samples"]
    if not isinstance(samples, list):
        fail("samples must be array")
    passed = 0
    for index, sample in enumerate(samples):
        if not isinstance(sample, dict) or set(sample) != {"name", "status", "detail"}:
            fail(f"sample {index} fields")
        if not isinstance(sample["name"], str) or not sample["name"]:
            fail(f"sample {index} name")
        if not isinstance(sample["status"], str) or sample["status"] not in _STATUSES or not isinstance(sample["detail"], str):
            fail(f"sample {index} status or detail")
        passed += sample["status"] == "PASS"
    if len(samples) != payload["total"] or passed != payload["passed"]:
        fail("ledger count mismatch")
    success = bool(samples) and passed == len(samples) and payload["invalid"] is None
    if payload["succeeded"] != success:
        fail("succeeded inconsistent with ledger")
    hashes = payload["case_sha256"]
    if not isinstance(hashes, dict) or any(
        not isinstance(k, str) or not k or not isinstance(v, str) or _HASH.fullmatch(v) is None
        for k, v in hashes.items()
    ):
        fail("invalid test-source hashes")
