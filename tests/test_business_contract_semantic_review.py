"""公开报告中的业务合同裁决、基线与当前快照证据绑定需求。"""

import re
import subprocess
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase

from runtime.src.compact_report import render_compact_report, validate_compact_report
from runtime.src.model import Finding, QualityBaseline, ScanReport
from runtime.src.semantic_review import annotate_semantic_review, semantic_review_key


class BusinessContractSemanticReviewCase(TestCase):
    """各业务证据族复用同一 SEM 报告与 Verify 校验合同。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        def check_review(code):
            """独立报告边界样本：当前义务必填、错绑拒绝、位置移动不制造新增。"""
            contracts = {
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
            with TemporaryDirectory(prefix="rqg-business-review-") as directory:
                root = Path(directory)
                (root / "source.py").write_text("value = 1\n", encoding="utf-8")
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
                            contracts[code],
                        )
                    ]
                )[0]
                report = ScanReport(
                    root=root,
                    files_scanned=1,
                    definitions=1,
                    git_repository=False,
                    findings=[finding],
                )
                text = render_compact_report(report, "HEAD", audit_mode="ignore-diff")
                match = re.search(
                    r"^\| (SEM-[0-9a-f]{10}) \| .* \| `(RQG-EVIDENCE-[0-9a-f]{64})` \|$",
                    text,
                    re.M,
                )
                if not match:
                    return (False,) * 6
                item, token = match.groups()
                pending = f"| {item} | PENDING | PENDING | PENDING | PENDING |"
                filled = text.replace(
                    pending,
                    f"| {item} | JUSTIFIED | 当前业务约束待核实 | 保留并核实 | {token} 源码证据 |",
                )
                invalid = filled.replace(
                    token + " 源码证据", "RQG-EVIDENCE-" + "0" * 64 + " 源码证据"
                )

                def issues(value):
                    return validate_compact_report(
                        value, report, "HEAD", audit_mode="ignore-diff"
                    ).issues

                def sem_issues(value):
                    return [
                        issue
                        for issue in issues(value)
                        if item in issue or "SEM 裁决表" in issue
                    ]

                pending_required = bool(sem_issues(text))
                valid_binding = not sem_issues(filled)
                wrong_binding = any(
                    "证据绑定" in issue for issue in sem_issues(invalid)
                )
                key = semantic_review_key(finding)
                moved = replace(finding, line=19)
                stable = key == semantic_review_key(moved)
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
                    subprocess.run(
                        ["git", *args], cwd=root, check=True, capture_output=True
                    )
                report.git_repository = True
                report.baseline = QualityBaseline(
                    revision="HEAD",
                    files_scanned=1,
                    definitions=1,
                    documented_definitions=0,
                    complete_docstrings=0,
                    docstring_definitions=0,
                    summary={"critical": 0, "error": 0, "warning": 0, "info": 1},
                    by_rule={},
                    by_file={},
                    semantic_review_fingerprints={key: 1},
                )
                historical = render_compact_report(report, "HEAD")
                historical_not_due = not re.search(
                    r"^\| SEM-[0-9a-f]{10} \| PENDING \|", historical, re.M
                )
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
                report.findings = [replace(finding, evidence=changed_evidence)]
                changed = render_compact_report(report, "HEAD")
                changed_due = bool(
                    re.search(r"^\| SEM-[0-9a-f]{10} \| PENDING \|", changed, re.M)
                )
                return (
                    pending_required,
                    valid_binding,
                    wrong_binding,
                    stable,
                    historical_not_due,
                    changed_due,
                )

        return check_review

    def get_input_data(self):
        for code in ("QG026", "QG048", "QG168", "QG247"):
            yield ((code,), {})

    def get_output_data(self):
        for _ in range(4):
            yield (True,) * 6

    def equals(self, expected, actual):
        return expected == actual
