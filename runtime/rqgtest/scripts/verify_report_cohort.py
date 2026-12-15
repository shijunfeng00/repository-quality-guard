"""Verify real multi-language result/v1 reports against their source bytes.

Release-side verifier only: SDKs remain independent of Python and JSON Schema.
Accept only results produced by native executors, never synthetic language counts.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

import jsonschema


def reject_duplicate_json_keys(pairs: list[tuple[str, object]]) -> dict:
    """Reject ambiguous JSON object members before schema or identity checks."""
    result: dict = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON member: {key}")
        result[key] = value
    return result


def verify_reports(paths: tuple[Path, ...], schema_file: Path, languages: tuple[str, ...]) -> dict:
    """Validate reports, truthful ledgers and actual on-disk provenance."""
    schema = json.loads(schema_file.read_text(encoding="utf-8"))
    records = []
    observed = set()
    seen_reports: set[Path] = set()
    statuses = Counter()
    for path in paths:
        canonical_path = path.resolve(strict=True)
        if canonical_path in seen_reports:
            raise ValueError(f"duplicate report source: {path}")
        seen_reports.add(canonical_path)
        payload = json.loads(path.read_text(encoding="utf-8"),
                             object_pairs_hook=reject_duplicate_json_keys)
        jsonschema.validate(payload, schema)
        samples = payload["samples"]
        if not samples:
            raise ValueError(f"no executed rqgtest samples in {path}")
        actual = Counter(item["status"] for item in samples)
        if payload["total"] != len(samples) or payload["passed"] != actual["PASS"]:
            raise ValueError(f"inconsistent counts in {path}")
        success = len(samples) > 0 and actual["PASS"] == len(samples) and payload["invalid"] is None
        if payload["succeeded"] is not success:
            raise ValueError(f"incorrect succeeded flag in {path}")
        if not payload["case_sha256"]:
            raise ValueError(f"missing source provenance in {path}")
        for source_name, expected_hash in payload["case_sha256"].items():
            source = Path(source_name)
            if not source.is_file():
                raise ValueError(f"source missing for {path}: {source}")
            with source.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            if digest != expected_hash:
                raise ValueError(f"source hash mismatch for {path}: {source}")
        observed.add(payload["language"])
        statuses.update(actual)
        records.append({"report": str(path), "language": payload["language"],
                        "passed": payload["passed"], "total": payload["total"],
                        "succeeded": payload["succeeded"]})
    missing = set(languages) - observed
    if missing:
        raise ValueError("missing actual language reports: " + ",".join(sorted(missing)))
    return {"reports": records, "languages": sorted(observed), "statuses": dict(statuses)}


def main() -> int:
    """Run strict report validation for an explicitly selected language cohort."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--schema", type=Path, required=True)
    parser.add_argument("--expect-language", required=True, help="comma-delimited language IDs")
    parser.add_argument("--output", type=Path, help="optional verifier result JSON")
    parser.add_argument("reports", nargs="+", type=Path)
    args = parser.parse_args()
    result = verify_reports(tuple(args.reports), args.schema, tuple(args.expect_language.split(",")))
    if args.output is not None:
        args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"validated {len(result['reports'])} real reports for {','.join(result['languages'])}; statuses: {result['statuses']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
