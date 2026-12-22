"""Inputs that exercise approval identity and review eligibility."""

import hashlib
import json
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from runtime.src.compact_report import (
    render_compact_report,
    semantic_items,
    validate_compact_report,
)
from runtime.src.model import Finding, ScanReport
from runtime.src.review_deferral import load_review_deferral


def check_review_deferral_identity(scenario: str) -> bool:
    """Check whether the real loader accepts the selected Git and report state."""
    with TemporaryDirectory() as directory:
        root = Path(directory) / "repo"
        root.mkdir()
        source = root / "sample.py"
        source.write_text("number = 1\n")
        for args in (
            ["init", "-q"],
            ["add", "sample.py"],
            [
                "-c",
                "user.name=fixture",
                "-c",
                "user.email=fixture@example.invalid",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "-qm",
                "source",
            ],
        ):
            subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)
        head = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=root, text=True
        ).strip()
        approval_path = Path(directory) / "approval.json"
        report = "Generated report"
        approval = {
            "schema": "rqg-review-deferral-v1",
            "commit": head,
            "report_sha256": hashlib.sha256(report.encode()).hexdigest(),
            "approver": "Maintainer",
            "reason": "Retain advisory observations for later review.",
            "items": ["SEM-1234567890"],
        }
        if scenario == "wrong-commit":
            approval["commit"] = "0" * 40
        if scenario == "wrong-report":
            report = "New report"
        if scenario == "dirty-source":
            source.write_text("number = 2\n")
        if scenario == "inside-source":
            approval_path = root / approval_path.name
        if scenario == "duplicate-items":
            approval["items"] *= 2
        approval_path.write_text(json.dumps(approval))
        try:
            return load_review_deferral(approval_path, root, report) == {
                "SEM-1234567890"
            }
        except ValueError:
            return False


def check_review_deferral_scope(scenario: str) -> tuple[bool, str]:
    """Exercise the report validator using the same semantic rules as Verify."""
    with TemporaryDirectory() as directory:
        finding = Finding(
            code="QG026",
            severity="warning" if scenario == "warning" else "info",
            confidence="medium" if scenario == "medium" else "low",
            path="sample.py",
            line=1,
            column=1,
            message="Optional field contract",
            evidence={
                "semantic_review_kind": "contract-ownership",
                "semantic_review_question": "Q6",
                "semantic_review_required": True,
                "absolute_blocker": scenario == "absolute",
            },
        )
        report = ScanReport(
            root=Path(directory),
            files_scanned=1,
            definitions=1,
            git_repository=False,
            findings=[finding],
        )
        item = semantic_items(report)[0].item_id
        text = render_compact_report(report, "", audit_mode="ignore-diff")
        text = text.replace("- 状态：PENDING", "- 状态：PASS")
        text = text.replace(
            "- Reduction结论：PENDING", "- Reduction结论：COMPLETE 单一夹具"
        )
        text = re.sub(
            r"^(- [^：\n]+：)PENDING$",
            r"\1单一夹具只验证语义审批的证据约束。",
            text,
            flags=re.M,
        )
        if scenario == "already-blocked":
            text = text.replace(f"| {item} | PENDING |", f"| {item} | BLOCKING |")
        deferred = "" if scenario == "no-approval" else item
        if scenario == "unknown-id":
            deferred = "SEM-0000000000"
        validated = validate_compact_report(
            text,
            report,
            "",
            audit_mode="ignore-diff",
            deferred_semantics=frozenset([deferred]) if deferred else frozenset(),
        )
        semantic_start = next(end for name, end in validated.sections if name == "ADD")
        semantic_end = next(end for name, end in validated.sections if name == "SEM")
        return semantic_start == semantic_end, validated.semantic_status
