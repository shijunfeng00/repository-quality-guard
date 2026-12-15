"""Real conformance checks against the independent 0.2.4 result ledger."""

import copy
import json
import unittest
from pathlib import Path

from rqgtest.core.result import BatchResult, SampleResult
from rqgtest.protocol import PROTOCOL_VERSION, to_result_v1, validate_result_v1


class ProtocolV1Tests(unittest.TestCase):
    def test_projection_does_not_mutate_old_result(self):
        old = BatchResult((SampleResult("x[1]", "PASS"), SampleResult("x[2]", "FAIL", "wrong")))
        prior = old.to_dict()
        v1 = to_result_v1(old, target="package/tests/test_x.py", case_sha256={"test_x.py": "a" * 64})
        self.assertEqual(v1["protocol_version"], PROTOCOL_VERSION)
        self.assertEqual((v1["passed"], v1["total"], v1["succeeded"]), (1, 2, False))
        self.assertEqual(old.to_dict(), prior)
        self.assertEqual(v1["samples"], prior["results"])

    def test_no_execution_is_not_success(self):
        data = to_result_v1(BatchResult(tuple(), "No samples executed"), target="x", case_sha256={})
        self.assertFalse(data["succeeded"])
        self.assertEqual(data["total"], 0)

    def test_partial_invalid_retained(self):
        ledger = BatchResult((SampleResult("x[1]", "PASS"), SampleResult("x", "INVALID", "broken oracle")), "broken oracle")
        data = to_result_v1(ledger, target="x", case_sha256={})
        self.assertEqual([s["status"] for s in data["samples"]], ["PASS", "INVALID"])

    def test_all_golden_fixtures_have_expected_verdict(self):
        fixtures = Path(__file__).resolve().parents[1] / "protocol" / "fixtures"
        for status, expect_valid in (("valid", True), ("invalid", False)):
            for path in sorted((fixtures / status).glob("*.json")):
                with self.subTest(file=path.name):
                    payload = json.loads(path.read_text(encoding="utf-8"))
                    if expect_valid:
                        validate_result_v1(payload)
                    else:
                        with self.assertRaises(ValueError):
                            validate_result_v1(payload)

    def test_non_string_status_and_language_rejected(self):
        data = to_result_v1(BatchResult((SampleResult("x", "PASS"),)), target="x", case_sha256={})
        for key, value in (("language", []), ("status", [])):
            bad = copy.deepcopy(data)
            if key == "status":
                bad["samples"][0]["status"] = value
            else:
                bad[key] = value
            with self.assertRaises(ValueError):
                validate_result_v1(bad)

    def test_invariant_rejects_silent_false_success(self):
        data = to_result_v1(BatchResult((SampleResult("x", "FAIL"),)), target="x", case_sha256={})
        bad = copy.deepcopy(data)
        bad["succeeded"] = True
        with self.assertRaisesRegex(ValueError, "succeeded"):
            validate_result_v1(bad)

class RealCLIConformanceTests(unittest.TestCase):
    def test_optional_v1_report_preserves_legacy_report(self):
        import os
        import subprocess
        import sys
        import tempfile
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix="rqgtest-protocol-") as temp:
            root = Path(temp)
            (root / "tests").mkdir()
            (root / "ops.py").write_text("def identity(x): return x\n", encoding="utf-8")
            (root / "tests/test_identity.py").write_text(
                "from rqgtest import TestCase, CaseConfig\n"
                "from ops import identity\n"
                "class IdentityCase(TestCase):\n"
                "    def __init__(self): super().__init__(config=CaseConfig(process='main'))\n"
                "    def get_enterpoint(self): return identity\n"
                "    def get_input_data(self): return ((3,), {})\n"
                "    def get_output_data(self): return 3\n"
                "    def equals(self, expected, actual): return expected == actual\n",
                encoding="utf-8",
            )
            env = os.environ.copy()
            env["PYTHONPATH"] = os.pathsep.join((str(repo / "src"), str(root)))
            done = subprocess.run(
                [sys.executable, "-m", "rqgtest.run", "--report", "legacy.json",
                 "--report-v1", "v1.json", "--case", "tests/test_identity.py::IdentityCase"],
                cwd=root, env=env, text=True, capture_output=True, timeout=15,
            )
            self.assertEqual(done.returncode, 0, done.stderr)
            legacy = json.loads((root / "legacy.json").read_text())
            result_v1 = json.loads((root / "v1.json").read_text())
            validate_result_v1(result_v1)
            self.assertEqual(legacy["results"], result_v1["samples"])
            self.assertEqual(legacy["case_sha256"], {"test_identity.py": next(iter(result_v1["case_sha256"].values()))})
            self.assertEqual(
                result_v1["case_sha256"],
                {str(root / "tests/test_identity.py"): legacy["case_sha256"]["test_identity.py"]},
            )
            self.assertEqual((legacy["passed"], legacy["total"], legacy["succeeded"]),
                             (result_v1["passed"], result_v1["total"], result_v1["succeeded"]))
