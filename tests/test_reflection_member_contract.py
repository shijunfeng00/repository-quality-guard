"""以真实源身份和独立业务样本验证反射成员合同。"""

import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase

from test_support.audit_case_inputs import reflection_member_contract_inputs as inputs


class ReflectionMemberContractCase(TestCase):
    """正式启动器的独立业务对照。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        ROOT = Path(__file__).resolve().parents[1]

        for _, sources in inputs():
            with TemporaryDirectory(prefix="rqg-reflection-member-") as directory:
                work = Path(directory)
                project = work / "project"
                for relative, raw in sources.items():
                    source = project / relative
                    source.parent.mkdir(parents=True, exist_ok=True)
                    source.write_bytes(raw)
                yield (
                    (
                        [
                            sys.executable,
                            str(ROOT / "scripts/quality_guard.py"),
                            "audit",
                            str(project),
                            "--json-output",
                            str(work / "audit.json"),
                            "--report-output",
                            str(work / "audit.md"),
                        ],
                    ),
                    {
                        "env": dict(
                            os.environ, REPO_QUALITY_GUARD_CACHE_DIR=str(work / "cache")
                        ),
                        "capture_output": True,
                        "text": True,
                        "check": False,
                    },
                )

    def get_output_data(self):
        for label, _ in inputs():
            yield label

    def equals(self, expected, actual):
        def compare_report(label, document):
            """检查公开报告中的真实接收者、证据来源和反射边界。"""
            rows = [
                row
                for row in document["scan"]["findings"]
                if row["code"] in {"QG005", "QG006", "QG183", "QG184"}
            ]
            if label in {"real", "fixed"}:
                probes = [
                    row
                    for row in rows
                    if row["code"] == "QG005"
                    and row["evidence"].get("receiver") == "self.parser"
                ]
                if label == "fixed":
                    return not probes and any(
                        row["code"] == "QG006"
                        and row["evidence"].get("receiver") == "self.parser"
                        for row in rows
                    )
                return {row["evidence"]["selector"] for row in probes} == {
                    "os_index",
                    "embedder",
                } and all(
                    row["severity"] == "info"
                    and row["evidence"]["contract_ownership"] == "unknown"
                    and "member_owner=doc_parser.DocParser"
                    in row["evidence"]["ownership_evidence"]
                    and any(
                        e.startswith("constructor_call=run_server.main:run_server.py:")
                        for e in row["evidence"]["ownership_evidence"]
                    )
                    for row in probes
                )
            if any(row["symbol"] == "shadowed" for row in rows):
                return False

            def matches(code, line, severity):
                return [
                    row
                    for row in rows
                    if (row["code"], row["line"], row["severity"])
                    == (code, line, severity)
                ]

            return all(
                matches(code, line, severity)
                for code, line, severity in (
                    ("QG005", 18, "error"),
                    ("QG006", 18, "error"),
                    ("QG184", 18, "error"),
                    ("QG005", 14, "info"),
                    ("QG005", 21, "info"),
                    ("QG006", 21, "info"),
                    ("QG005", 28, "info"),
                    ("QG005", 31, "info"),
                    ("QG183", 42, "critical"),
                    ("QG183", 45, "info"),
                    ("QG183", 48, "critical"),
                )
            ) and any(
                "member_origin=undeclared_slot" in row["evidence"]["member_contract"]
                for row in matches("QG183", 42, "critical")
            )

        if actual.returncode not in {0, 3}:
            return False
        path = Path(actual.args[actual.args.index("--json-output") + 1])
        return compare_report(expected, json.loads(path.read_text()))
