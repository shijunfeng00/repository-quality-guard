"""公开 Audit 区分必需键默认值、合法可缺变更与真实缓存填充。"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase


class MappingMutationContractCase(TestCase):
    """复用真实映射规则入口，核对具体键及 Guard 证据而非仅核对告警数量。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        root = Path(__file__).resolve().parents[1]
        fixtures = root / "test_support/fixtures/mapping_mutation"
        origin = json.loads((fixtures / "source.json").read_text(encoding="utf-8"))
        for fixture, relative in (
            ("contracts.py.txt", "sample.py"),
            (origin["fixture"], origin["path"]),
        ):
            source = (fixtures / fixture).read_bytes()
            if fixture == origin["fixture"] and (
                hashlib.sha256(source).hexdigest() != origin["sha256"]
            ):
                raise ValueError("真实资源缓存源码身份不一致")
            with TemporaryDirectory(prefix="rqg-mapping-mutation-") as directory:
                work = Path(directory)
                project = work / "project"
                path = project / relative
                path.parent.mkdir(parents=True)
                path.write_bytes(source)
                environment = dict(
                    os.environ, REPO_QUALITY_GUARD_CACHE_DIR=str(work / "cache")
                )
                yield (
                    (
                        [
                            sys.executable,
                            str(root / "scripts/quality_guard.py"),
                            "audit",
                            str(project),
                            "--json-output",
                            str(work / "audit.json"),
                            "--report-output",
                            str(work / "audit.md"),
                        ],
                    ),
                    {
                        "env": environment,
                        "capture_output": True,
                        "text": True,
                        "check": False,
                    },
                )

    def get_output_data(self):
        yield {
            ("required_insert", "QG012"): (
                "REQUIRED",
                "amount",
                "REDUNDANT_UNDER_DECLARED_SCHEMA",
            ),
            ("required_remove", "QG025"): (
                "REQUIRED",
                "amount",
                "REDUNDANT_UNDER_DECLARED_SCHEMA",
            ),
            ("guarded_insert", "QG012"): (
                "UNKNOWN",
                "amount",
                "REDUNDANT_ON_GUARDED_PATH",
            ),
            ("rebound", "QG012"): ("UNKNOWN", "amount", "UNRESOLVED"),
            ("unknown_remove", "QG025"): ("UNKNOWN", "", "UNRESOLVED"),
        }
        yield {
            ("AgentResources.__setitem__", "QG012"): ("UNKNOWN", "", "UNRESOLVED"),
        }

    def equals(self, expected, actual):
        if actual.returncode not in {0, 3}:
            return False
        report = Path(actual.args[actual.args.index("--json-output") + 1])
        scan = json.loads(report.read_text(encoding="utf-8"))["scan"]
        findings = [
            row for row in scan["findings"] if row["code"] in {"QG012", "QG025"}
        ]
        observed = {
            (row["symbol"], row["code"]): (
                row["evidence"]["requiredness"],
                row["evidence"]["selector"],
                row["evidence"]["default_role"],
            )
            for row in findings
        }
        return (
            len(findings) == len(expected)
            and observed == expected
            and all(
                row["evidence"]["quality_claim"] == "UNRESOLVED"
                and row["evidence"]["semantic_review_required"] is True
                for row in findings
            )
        )
