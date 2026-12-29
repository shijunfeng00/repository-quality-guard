"""End-to-end checks for the RQG 0.23 gate explanation."""

import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, StatefulTestCase, TestCase
from runtime.src.native_async_usage import deferred_async_usage_facts
from runtime.src.native_audit import AnalysisIncomplete
from tests.utils.async_projection_failure_fixture import async_projection_failure_input
from tests.utils.report_ai_inputs import _prepare_report_ai_case
from tests.utils.gate_explanation_inputs import _cpp_command, _verify_command
from tests.utils.quality_claim_inputs import (
    quality_claim_command,
    quality_claim_project,
)


class GateExplanationCLICase(TestCase):
    """The same real findings keep their identities across output and gate stages."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        with TemporaryDirectory(prefix="rqg-gate-cpp-") as directory:
            yield _cpp_command(Path(directory))
        with quality_claim_project("required") as (root, _source, _after):
            yield quality_claim_command(root, "audit")
            yield _verify_command(root, "pending")
            report = root / "audit.md"
            text = report.read_text(encoding="utf-8")
            marker = "<!-- RQG:AUTO:BEGIN gate_explanation -->"
            if marker not in text:
                raise AssertionError(
                    "Audit did not publish its protected gate explanation"
                )
            report.write_text(
                text.replace(marker, marker + "\nTAMPER", 1), encoding="utf-8"
            )
            yield _verify_command(root, "tampered")
        with quality_claim_project("required") as (root, _source, _after):
            profile = root / "profile"
            profile.mkdir()
            (profile / "profile.json").write_text(
                json.dumps(
                    {
                        "schema": "repository-quality-guard/profile-v1",
                        "name": "explanation-severity-fixture",
                        "version": "1",
                        "rules": {"levels": {"QG157": "WARNING"}},
                    }
                ),
                encoding="utf-8",
            )
            (arguments,), keywords = quality_claim_command(root, "audit")
            arguments.extend(["--profile", str(profile)])
            yield (arguments,), keywords

    def get_output_data(self):
        yield "cpp"
        yield "regression"
        yield "pending"
        yield "tampered"
        yield "mapped"

    def equals(self, expected, actual):
        if actual.returncode != 3:
            return False
        arguments = actual.args
        json_path = Path(arguments[arguments.index("--json-output") + 1])
        if not json_path.is_file():
            return False
        document = json.loads(json_path.read_text(encoding="utf-8"))
        decision = document["assessment"]
        if (
            decision["execution"] != "SUCCEEDED"
            or decision["final"] is not None
            or decision["exit_code"] != 3
        ):
            return False
        if expected == "cpp":
            cpp = next(
                (
                    row
                    for row in decision["coverage"]["languages"]
                    if row["language"] == "cpp"
                ),
                None,
            )
            return (
                decision["static"] == "ACCEPT"
                and decision["review"] == "PENDING"
                and cpp is not None
                and cpp["status"] == "UNKNOWN_NO_BUILD_CONTRACT"
                and not document["scan"]["findings"]
            )
        if expected == "pending":
            return (
                decision["static"] == "REJECT"
                and decision["review"] == "PENDING"
                and decision["report_status"] == "PENDING_COMPLETION"
                and "verify REJECT" in actual.stderr
            )
        if expected == "tampered":
            return (
                decision["static"] == "REJECT"
                and decision["review"] == "INVALID"
                and any(
                    "机器自动事实区块" in item for item in decision["report_issues"]
                )
            )
        finding = next(
            (row for row in document["scan"]["findings"] if row["code"] == "QG157"),
            None,
        )
        regression = next(
            (row for row in document["scan"]["findings"] if row["code"] == "QG179"),
            None,
        )
        if finding is None or regression is None or decision["static"] != "REJECT":
            return False
        row = next(
            (
                item
                for item in decision["findings"]
                if item["collection"] == "findings"
                and item["fingerprint"] == finding["fingerprint"]
                and item["line"] == finding["line"]
                and item["column"] == finding["column"]
            ),
            None,
        )
        blocker = next(
            (
                reason
                for reason in decision["static_reasons"]
                if reason["kind"] == "ABSOLUTE_BLOCKER"
                and reason["finding"]["fingerprint"] == regression["fingerprint"]
            ),
            None,
        )
        markdown = Path(arguments[arguments.index("--report-output") + 1]).read_text(
            encoding="utf-8"
        )
        if row is None or blocker is None or finding["fingerprint"] not in markdown:
            return False
        if (
            row["disposition"] != "BLOCKS_VIA_QG179"
            or row["baseline_relation"] != "INTRODUCED"
        ):
            return False
        if expected == "mapped":
            return (
                finding["severity"] == "warning"
                and row["original_severity"] == "critical"
                and row["effective_severity"] == "warning"
                and row["profile_level"] == "warning"
                and bool(row["profile_source"])
            )
        return (
            row["original_severity"] == "critical"
            and row["effective_severity"] == "critical"
            and row["profile_level"] is None
        )


class CompletedGateExplanationCase(TestCase):
    """Completed production Verify exposes the same conclusion and process exit."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        for scenario in ("valid", "compatibility"):
            for (arguments,), keywords in _prepare_report_ai_case(scenario):
                report = Path(arguments[arguments.index("--report-output") + 1])
                arguments.extend(
                    ["--json-output", str(report.with_suffix(".verify.json"))]
                )
                yield (arguments,), keywords

    def get_output_data(self):
        yield 0, "ACCEPT"
        yield 5, "REVIEW_REQUIRED"

    def equals(self, expected, actual):
        code, final = expected
        if actual.returncode != code or f"verify {final}" not in actual.stdout:
            return False
        arguments = actual.args
        path = Path(arguments[arguments.index("--json-output") + 1])
        if not path.is_file():
            return False
        decision = json.loads(path.read_text(encoding="utf-8"))["assessment"]
        return (
            decision["execution"] == "SUCCEEDED"
            and decision["report_status"] == "VALID"
            and decision["review"] == "PASS"
            and decision["final"] == final
            and decision["static"] == final
            and decision["exit_code"] == code
        )


class NativeAuditTerminationCase(StatefulTestCase):
    """Preserve the provider interruption after projection and worker cleanup."""

    def __init__(self):
        """Share the fixture transport and production consumer within TestUnit."""
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """Use the shared async audit consumer used by the real topology path."""
        return deferred_async_usage_facts

    def get_input_data(self):
        """Reuse existing frozen budget and execution-failure receipts."""
        with async_projection_failure_input("binding", "exceeded_budget") as arguments:
            yield None, arguments, {}
        with async_projection_failure_input("dispatch", "error") as arguments:
            yield None, arguments, {}

    def get_output_data(self):
        """An interruption and an execution failure have distinct exception types."""
        yield AnalysisIncomplete
        yield RuntimeError

    def equals(self, expected, actual):
        """Check exact exception identity after the complete async audit call."""
        return type(actual) is expected and "无法取得原生异步交付证据" in str(actual)
