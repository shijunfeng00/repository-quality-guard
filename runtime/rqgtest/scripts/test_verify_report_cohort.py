"""Behavioral negative tests for the cross-language observable result verifier."""
from __future__ import annotations

import hashlib
import json
import tempfile

import jsonschema
import unittest
from pathlib import Path

from verify_report_cohort import verify_reports

SCHEMA = Path(__file__).resolve().parents[1] / "protocol" / "result-v1.schema.json"


class RealReportContract(unittest.TestCase):
    """Refuse forged success, invented source hashes and missing languages."""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="rqgtest-result-cohort-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "actual-source.py"
        self.source.write_text("def add(a,b): return a+b\n", encoding="utf-8")
        self.data = {
            "protocol_version": "rqgtest/result/v1", "executor": "rqgtest/python",
            "language": "python", "target": "add", "environment": {"runtime": "Python 3", "platform": "Linux"},
            "passed": 1, "total": 1, "succeeded": True, "invalid": None,
            "samples": [{"name": "add[1]", "status": "PASS", "detail": ""}],
            "case_sha256": {str(self.source): hashlib.sha256(self.source.read_bytes()).hexdigest()},
        }
        self.report = self.root / "real.json"
        self.write()

    def write(self) -> None:
        """Persist modified report bytes for independent verifier reads."""
        self.report.write_text(json.dumps(self.data), encoding="utf-8")

    def test_positive(self) -> None:
        summary = verify_reports((self.report,), SCHEMA, ("python",))
        self.assertEqual(summary["statuses"], {"PASS": 1})

    def test_same_report_repeated_cannot_inflate_cohort(self) -> None:
        with self.assertRaisesRegex(ValueError, "duplicate report source"):
            verify_reports((self.report, self.report), SCHEMA, ("python",))

    def test_distinct_reports_for_one_language_are_allowed(self) -> None:
        second = self.root / "second.json"
        second.write_bytes(self.report.read_bytes())
        summary = verify_reports((self.report, second), SCHEMA, ("python",))
        self.assertEqual(summary["statuses"], {"PASS": 2})

    def test_forged_success(self) -> None:
        self.data["samples"][0]["status"] = "FAIL"
        self.data["passed"] = 0
        self.write()
        with self.assertRaisesRegex(ValueError, "incorrect succeeded"):
            verify_reports((self.report,), SCHEMA, ("python",))

    def test_duplicate_root_member_rejected(self) -> None:
        """Duplicate status counters cannot overwrite evidence during parsing."""
        content = self.report.read_text(encoding="utf-8")
        self.report.write_text(content[:-1] + ', "succeeded": false}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "duplicate JSON member: succeeded"):
            verify_reports((self.report,), SCHEMA, ("python",))

    def test_duplicate_nested_member_rejected(self) -> None:
        """Duplicate sample fields cannot hide a failing native observation."""
        content = self.report.read_text(encoding="utf-8")
        content = content.replace('"status": "PASS"', '"status": "FAIL", "status": "PASS"')
        self.report.write_text(content, encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "duplicate JSON member: status"):
            verify_reports((self.report,), SCHEMA, ("python",))

    def test_duplicate_source_member_rejected(self) -> None:
        """Duplicate source identities are ambiguous even if the bytes exist."""
        encoded = json.dumps(str(self.source))
        hash_value = hashlib.sha256(self.source.read_bytes()).hexdigest()
        content = self.report.read_text(encoding="utf-8")
        content = content.replace(f'{encoded}: "{hash_value}"',
                                  f'{encoded}: "{hash_value}", {encoded}: "{hash_value}"')
        self.report.write_text(content, encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "duplicate JSON member"):
            verify_reports((self.report,), SCHEMA, ("python",))

    def test_report_hash_mismatch(self) -> None:
        self.source.write_text("def add(a,b): return a-b\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "source hash mismatch"):
            verify_reports((self.report,), SCHEMA, ("python",))

    def test_missing_language(self) -> None:
        with self.assertRaisesRegex(ValueError, "missing actual language reports"):
            verify_reports((self.report,), SCHEMA, ("python", "rust"))

    def test_no_executed_samples_cannot_satisfy_language_cohort(self) -> None:
        self.data.update({"samples": [], "passed": 0, "total": 0, "succeeded": False,
                          "invalid": "No matching Case"})
        self.write()
        with self.assertRaisesRegex(ValueError, "no executed rqgtest samples"):
            verify_reports((self.report,), SCHEMA, ("python",))

    def test_duplicate_and_unknown_sample_fields(self) -> None:
        self.data["samples"][0]["fabricated"] = True
        self.write()
        with self.assertRaises(jsonschema.ValidationError):
            verify_reports((self.report,), SCHEMA, ("python",))


if __name__ == "__main__":
    unittest.main()
