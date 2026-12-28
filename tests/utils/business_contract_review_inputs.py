"""Prepare fixed review evidence and snapshots for the business contract cases."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import re
import subprocess

from runtime.src.compact_report import render_compact_report
from runtime.src.model import Finding, QualityBaseline, ScanReport
from runtime.src.semantic_review import annotate_semantic_review, semantic_review_key

SEM_PENDING = r"^\| SEM-[0-9a-f]{10} \| PENDING \|"
_REVIEW_TOKEN = re.compile(
    r"^\| (SEM-[0-9a-f]{10}) \| .* \| `(RQG-EVIDENCE-[0-9a-f]{64})` \|$",
    re.M,
)
_CONTRACTS = {
    "QG026": {
        "producer_output_contract": {
            "producer": "source.read",
            "observed_guard_fields": ["id"],
            "business_obligation": "UNKNOWN",
            "line": 3,
        }
    },
    "QG048": {
        "failure_consumer_contract": {
            "owner": "source.read",
            "outcomes": ["return"],
            "business_failure_obligation": "UNKNOWN",
            "line": 3,
        }
    },
    "QG168": {
        "helper_quality_contract": {
            "business_responsibility": "UNKNOWN",
            "members": [
                {
                    "symbol": "source.read",
                    "direct_callees": ["source.parse"],
                    "line": 3,
                }
            ],
        }
    },
    "QG247": {
        "quality_claim": "UNRESOLVED",
        "unproven_obligation": "核实默认值是否有外部消费者",
        "parameter": "value",
        "binding_owner": "source.read",
        "semantic_review_kind": "unused_default",
    },
}


def business_findings():
    """Provide the original annotated obligation and its revised business evidence."""
    for code, evidence in _CONTRACTS.items():
        finding = annotate_semantic_review(
            [
                Finding(
                    code,
                    "info",
                    "medium",
                    "source.py",
                    3,
                    1,
                    "固定需求观察",
                    "consume",
                    "核实业务合同",
                    evidence,
                )
            ]
        )[0]
        yield finding, _changed_finding(code, finding)


def _changed_finding(code, finding):
    """Change the same business evidence dimension used by the original fixture."""
    changed_evidence = dict(finding.evidence)
    if code == "QG026":
        changed_evidence["producer_output_contract"] = {
            **changed_evidence["producer_output_contract"],
            "observed_guard_fields": ["id", "other"],
        }
    elif code == "QG048":
        changed_evidence["failure_consumer_contract"] = {
            **changed_evidence["failure_consumer_contract"],
            "outcomes": ["propagate"],
        }
    elif code == "QG168":
        changed_evidence["helper_quality_contract"] = {
            **changed_evidence["helper_quality_contract"],
            "business_responsibility": "OBSERVED",
        }
    else:
        changed_evidence["parameter"] = "other"
    return replace(finding, evidence=changed_evidence)


def _report(root, finding):
    """Create the original one-file report with the supplied obligation."""
    return ScanReport(
        root=root,
        files_scanned=1,
        definitions=1,
        git_repository=False,
        findings=[finding],
    )


def _init_git(root):
    """Create the original Git input for the historical comparison."""
    for args in (
        ("init", "-q"),
        ("add", "source.py"),
        (
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "固定输入",
        ),
    ):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def rendering_inputs():
    """Yield historical and changed reports for actual rendering under normal mode."""
    for finding, changed in business_findings():
        with TemporaryDirectory(prefix="rqg-business-review-") as directory:
            root = Path(directory)
            (root / "source.py").write_text("value = 1\n", encoding="utf-8")
            _init_git(root)
            historic = _report(root, finding)
            historic.git_repository = True
            historic.baseline = QualityBaseline(
                revision="HEAD",
                files_scanned=1,
                definitions=1,
                documented_definitions=0,
                complete_docstrings=0,
                docstring_definitions=0,
                summary={"critical": 0, "error": 0, "warning": 0, "info": 1},
                by_rule={},
                by_file={},
                semantic_review_fingerprints={semantic_review_key(finding): 1},
            )
            yield (historic, "HEAD"), {}
            yield (replace(historic, findings=[changed]), "HEAD"), {}


def validation_inputs():
    """Prepare an original report draft, its bound answer and an invalid token."""
    for finding, _ in business_findings():
        with TemporaryDirectory(prefix="rqg-business-review-") as directory:
            root = Path(directory)
            (root / "source.py").write_text("value = 1\n", encoding="utf-8")
            report = _report(root, finding)
            text = render_compact_report(report, "HEAD", audit_mode="ignore-diff")
            item, token = _REVIEW_TOKEN.search(text).groups()
            pending = f"| {item} | PENDING | PENDING | PENDING | PENDING |"
            filled = text.replace(
                pending,
                f"| {item} | JUSTIFIED | 当前业务约束待核实 | 保留并核实 | {token} 源码证据 |",
            )
            invalid = filled.replace(
                token + " 源码证据", "RQG-EVIDENCE-" + "0" * 64 + " 源码证据"
            )
            for value in (text, filled, invalid):
                yield (value, report, "HEAD"), {"audit_mode": "ignore-diff"}
