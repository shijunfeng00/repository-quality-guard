"""公开 Audit 的字段投影、实际读取、所有权与动态形状合同。"""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase


class ProjectionContractCase(TestCase):
    """固定独立需求对照和真实 RAG 投影，核对具体报告证据。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        root = Path(__file__).resolve().parents[1]
        fixtures = root / "test_support/fixtures/projection_contract"
        origin = json.loads((fixtures / "source.json").read_text(encoding="utf-8"))
        for fixture, relative in (
            ("contracts.py.txt", "sample.py"),
            (origin["fixture"], origin["path"]),
        ):
            source = (fixtures / fixture).read_bytes()
            if (
                fixture == origin["fixture"]
                and hashlib.sha256(source).hexdigest() != origin["sha256"]
            ):
                raise ValueError("真实投影源码身份不一致")
            with TemporaryDirectory(prefix="rqg-projection-") as directory:
                work = Path(directory)
                project = work / "project"
                path = project / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(source)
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
                        "env": dict(
                            os.environ, REPO_QUALITY_GUARD_CACHE_DIR=str(work / "cache")
                        ),
                        "capture_output": True,
                        "text": True,
                        "check": False,
                    },
                )

    def get_output_data(self):
        yield {
            "redundant": {
                "projection_role": "EXACT_LOCAL_COPY_CANDIDATE",
                "consumer_fields": ["a", "b", "c"],
                "replacement_scope": "IF_STATIC_TARGET_AND_AUTHORED_BODY_EXECUTE",
            },
            "whitelist": {
                "projection_role": "DECLARED_FIELD_WHITELIST",
                "excluded_declared_fields": ["secret"],
            },
            "preserve_ownership": {
                "projection_role": "UNRESOLVED",
                "consumer_symbol": "sample._identity",
            },
            "preserve_shape": {
                "projection_role": "UNRESOLVED",
                "consumer_symbol": "sample._consume",
            },
            "transformed": {
                "projection_role": "MIXED_TRANSFORMATION",
                "derived_fields": ["label"],
            },
            "open_keys": {"projection_role": "UNRESOLVED", "output_keys_closed": False},
            "changed_owner": {"projection_role": "UNRESOLVED"},
        }
        yield {
            "FileQuery._evidence_from_plan": {
                "projection_role": "MIXED_TRANSFORMATION",
                "derived_fields": [
                    "content",
                    "heading_path",
                    "heading_text",
                    "labels",
                    "passage_route",
                    "routes",
                    "score",
                    "segment_id",
                ],
                "replacement_scope": "NOT_PROVEN",
            }
        }

    def equals(self, expected, actual):
        if actual.returncode not in {0, 3}:
            return False
        path = Path(actual.args[actual.args.index("--json-output") + 1])
        findings = json.loads(path.read_text(encoding="utf-8"))["scan"]["findings"]
        projections = [row for row in findings if row["code"] == "QG153"]
        if {row["symbol"] for row in projections} != set(expected) or len(
            projections
        ) != len(expected):
            return False
        return all(
            row["severity"] == "warning"
            and row["evidence"]["quality_claim"] == "UNRESOLVED"
            and row["evidence"]["semantic_review_required"] is True
            and all(
                row["evidence"][key] == value
                for key, value in expected[row["symbol"]].items()
            )
            for row in projections
        )
