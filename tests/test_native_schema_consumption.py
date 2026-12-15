"""Public Audit coverage of native schema identity and staged-source isolation."""

from __future__ import annotations

import json
import os

from rqgtest import CaseConfig, TestCase
from scripts.quality_guard import main


from test_support.native_schema_support import (
    _REQUIRED_SCHEMA,
    _OPTIONAL_SCHEMA,
    audit_workspace,
    audit_workspace_root,
    prepare_git,
)


class NativeSchemaConsumptionCase(TestCase):
    """All authored annotation spellings use one native identity in real QG reports."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return main

    def get_input_data(self):
        with audit_workspace() as root:
            project = root / "project"
            project.mkdir()
            (project / "schema.py").write_text(
                _REQUIRED_SCHEMA
                + "\ndef local(data: Payload):\n    return data.get('identifier')\n",
                encoding="utf-8",
            )
            (project / "other.py").write_text(_OPTIONAL_SCHEMA, encoding="utf-8")
            (project / "consumer.py").write_text(
                "from schema import Payload\nfrom schema import Payload as Record\n"
                "from other import Payload as OptionalRecord\n"
                "def direct(data: Payload):\n    return data.get('identifier', 0)\n"
                "def alias(data: Record):\n    return data.get('identifier')\n"
                "def optional(data: OptionalRecord):\n    return data.get('identifier', 0)\n"
                "def note(data: Payload):\n    return data.get('note', '')\n",
                encoding="utf-8",
            )
            yield (
                (
                    [
                        "audit",
                        str(project),
                        "--json-output",
                        str(root / "findings.json"),
                        "--report-output",
                        str(root / "findings.md"),
                    ],
                ),
                {},
            )

    def get_output_data(self):
        yield {
            ("schema.py", 7, "QG003", "Payload"),
            ("consumer.py", 5, "QG004", "Payload"),
            ("consumer.py", 7, "QG003", "Record"),
        }

    def equals(self, expected, actual):
        if actual not in {0, 3}:
            return False
        report = json.loads(
            (audit_workspace_root() / "findings.json").read_text(encoding="utf-8")
        )
        findings = [
            f for f in report["scan"]["findings"] if f["code"] in {"QG003", "QG004"}
        ]
        observed = set()
        targets = set()
        snapshots = set()
        for finding in findings:
            receipt = finding["evidence"]["native_schema_reference"]
            if not (receipt["proof"] == "proven"):
                return False
            if not (receipt["declaration_id"] and receipt["consumer_declaration_id"]):
                return False
            if not (
                receipt["source_snapshot_sha256"] and receipt["provider_run_sha256"]
            ):
                return False
            targets.add(receipt["declaration_id"])
            snapshots.add(receipt["source_snapshot_sha256"])
            source = (audit_workspace_root() / "project" / finding["path"]).read_bytes()
            annotation = source[receipt["start_byte"] : receipt["end_byte"]].decode()
            observed.add(
                (finding["path"], finding["line"], finding["code"], annotation)
            )
        return (
            observed == expected
            and len(findings) == len(expected)
            and len(targets) == len(snapshots) == 1
        )


class NativeSchemaIndexIsolationCase(TestCase):
    """A staged required field must not be replaced by the optional worktree field."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return main

    def get_input_data(self):
        with audit_workspace():
            project = audit_workspace_root() / "project"
            project.mkdir()

            prepare_git(project, "init", "--quiet")
            prepare_git(project, "config", "user.name", "RQG Corpus")
            prepare_git(project, "config", "user.email", "rqg-corpus@example.invalid")
            (project / "schema.py").write_text(_OPTIONAL_SCHEMA, encoding="utf-8")
            (project / "consumer.py").write_text(
                "import schema as contracts\ndef read(data: contracts.Payload):\n    return data.get('identifier', 0)\n",
                encoding="utf-8",
            )
            prepare_git(project, "add", ".")
            prepare_git(project, "commit", "--quiet", "-m", "optional baseline")
            (project / "schema.py").write_text(_REQUIRED_SCHEMA, encoding="utf-8")
            prepare_git(project, "add", "schema.py")
            (project / "schema.py").write_text(_OPTIONAL_SCHEMA, encoding="utf-8")
            original = os.environ.get("RQG_GRAPH_CLI")
            try:
                for staged, available in (
                    (True, True),
                    (False, True),
                    (True, False),
                    (True, True),
                    (True, True),
                ):
                    if available:
                        if original is None:
                            os.environ.pop("RQG_GRAPH_CLI", None)
                        else:
                            os.environ["RQG_GRAPH_CLI"] = original
                    else:
                        os.environ["RQG_GRAPH_CLI"] = str(project / "missing-rqg-graph")
                    arguments = ["audit", str(project), "--diff-base", "HEAD"]
                    if staged:
                        arguments.append("--staged")
                    yield (
                        (
                            arguments
                            + [
                                "--json-output",
                                str(audit_workspace_root() / "findings.json"),
                                "--report-output",
                                str(audit_workspace_root() / "findings.md"),
                            ],
                        ),
                        {},
                    )
            finally:
                if original is None:
                    os.environ.pop("RQG_GRAPH_CLI", None)
                else:
                    os.environ["RQG_GRAPH_CLI"] = original

    def get_output_data(self):
        yield (True, False)
        yield (False, False)
        yield (False, True)
        yield (True, False)
        yield (True, False)

    def equals(self, expected, actual):
        if actual not in {0, 3}:
            return False
        report = json.loads(
            (audit_workspace_root() / "findings.json").read_text(encoding="utf-8")
        )
        findings = [
            f for f in report["scan"]["findings"] if f["code"] in {"QG003", "QG004"}
        ]
        has_finding, missing_provider = expected
        unknown = any(
            "Native Graph CLI 不可用" in note and "UNKNOWN" in note
            for note in report["scan"]["scope_notes"]
        )
        if not (unknown == missing_provider):
            return False
        if not (len(findings) == int(has_finding)):
            return False
        if not has_finding:
            return True
        finding = findings[0]
        receipt = finding["evidence"]["native_schema_reference"]
        return (
            report["target"]["comparison_target"] == "STAGED"
            and finding["code"] == "QG004"
            and finding["path"] == "consumer.py"
            and finding["line"] == 3
            and receipt["proof"] == "proven"
            and bool(receipt["source_snapshot_sha256"])
        )
