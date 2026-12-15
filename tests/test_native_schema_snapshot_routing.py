"""Public Audit: native package identity, open coverage, and provider failure."""

from __future__ import annotations

import json
import os
import sys

from rqgtest import CaseConfig, TestCase
from scripts.quality_guard import main
from test_support.native_schema_support import (
    _OPTIONAL_SCHEMA,
    _REQUIRED_SCHEMA,
    audit_workspace,
    audit_workspace_root,
)


class NativeSchemaPackageRoutingCase(TestCase):
    """Package root spelling is not identity; proven and unknown rows coexist."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return main

    def get_input_data(self):
        with audit_workspace() as root:
            project = root / "project"
            pkg = project / "service" / "pkg"
            pkg.mkdir(parents=True)
            (pkg / "__init__.py").write_text("", encoding="utf-8")
            (pkg / "schema.py").write_text(_REQUIRED_SCHEMA, encoding="utf-8")
            (pkg / "other.py").write_text(_OPTIONAL_SCHEMA, encoding="utf-8")
            (pkg / "consumer.py").write_text(
                "from . import schema as contracts\n"
                "from . import other\n"
                "import missing_external_schema as external\n"
                "def required(data: contracts.Payload):\n"
                "    return data.get('identifier', 0)\n"
                "def optional(data: other.Payload):\n"
                "    return data.get('identifier', 0)\n"
                "def unknown(data: external.Payload):\n"
                "    return data.get('identifier', 0)\n",
                encoding="utf-8",
            )
            args = [
                "audit",
                str(project),
                "--json-output",
                str(root / "findings.json"),
                "--report-output",
                str(root / "findings.md"),
            ]
            yield ((args,), {})
            # Change actual source bytes; the same annotation now denotes an optional field.
            (pkg / "schema.py").write_text(_OPTIONAL_SCHEMA, encoding="utf-8")
            yield ((args,), {})

    def get_output_data(self):
        yield {("service/pkg/consumer.py", 5, "QG004")}
        yield set()

    def equals(self, expected, actual):
        if actual not in {0, 3}:
            return False
        report = json.loads((audit_workspace_root() / "findings.json").read_text())
        scan = report["scan"]
        findings = [f for f in scan["findings"] if f["code"] in {"QG003", "QG004"}]
        if not (any(("UNKNOWN coverage" in n for n in scan["scope_notes"]))):
            return False
        for finding in findings:
            evidence = finding["evidence"]["native_schema_reference"]
            if not (evidence["proof"] == "proven"):
                return False
            if not (evidence["declaration_id"] and evidence["consumer_declaration_id"]):
                return False
            if not (
                evidence["source_snapshot_sha256"] and evidence["provider_run_sha256"]
            ):
                return False
            source = (audit_workspace_root() / "project" / finding["path"]).read_bytes()
            if not (
                source[evidence["start_byte"] : evidence["end_byte"]] == b"Payload"
            ):
                return False
        return {
            (f["path"], f["line"], f["code"]) for f in findings
        } == expected and len(findings) == len(expected)


class NativeSchemaFailedProviderCase(TestCase):
    """An executable which cannot speak Graph is a failure, not empty evidence."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return main

    def get_input_data(self):
        with audit_workspace() as root:
            project = root / "project"
            project.mkdir()
            (project / "schema.py").write_text(_REQUIRED_SCHEMA, encoding="utf-8")
            (project / "consumer.py").write_text(
                "import schema as contracts\ndef read(data: contracts.Payload):\n    return data.get('identifier', 0)\n",
                encoding="utf-8",
            )
            args = [
                "audit",
                str(project),
                "--json-output",
                str(root / "findings.json"),
                "--report-output",
                str(root / "findings.md"),
            ]
            original = os.environ.get("RQG_GRAPH_CLI")
            try:
                os.environ["RQG_GRAPH_CLI"] = sys.executable
                yield ((args,), {})
            finally:
                if original is None:
                    os.environ.pop("RQG_GRAPH_CLI", None)
                else:
                    os.environ["RQG_GRAPH_CLI"] = original
            yield ((args,), {})

    def get_output_data(self):
        yield False
        yield True

    def equals(self, expected, actual):
        report_path = audit_workspace_root() / "findings.json"
        if not expected:
            return actual not in {0, 3} and not report_path.exists()
        if actual not in {0, 3}:
            return False
        findings = json.loads(report_path.read_text())["scan"]["findings"]
        return (
            len(
                [
                    f
                    for f in findings
                    if f["code"] == "QG004"
                    and f["evidence"].get("native_schema_reference", {}).get("proof")
                    == "proven"
                ]
            )
            == 1
        )
