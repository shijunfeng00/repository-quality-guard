"""Explanations projected from the existing quality gate and scan evidence."""

from __future__ import annotations

from typing import Any

from .gate_status import code_status, finding_reference
from .model import Finding, QualityBaseline, ScanReport, native_cpp_baseline_unknown
from .report_schema import BASELINE_GATE_EXEMPT_CODES
from .semantic_review import is_unresolved_quality_candidate


def production_severities(report: ScanReport) -> dict[str, int]:
    """Count each production Finding once at its effective quality severity.

    Args:
        report: Scan after the existing Profile policy.

    Returns:
        Counts excluding QG98 report-contract diagnostics.
    """
    counts = dict.fromkeys(("critical", "error", "warning", "info"), 0)
    for finding in report.findings:
        if not finding.code.startswith("QG98"):
            counts[finding.severity] += 1
    return counts


def _baseline_relation(
    finding: Finding,
    baseline: QualityBaseline | None,
    prior: str | None,
    regression: str | None,
) -> str:
    """Describe observed baseline evidence without deciding a new regression."""
    if baseline is None:
        return "N/A"
    if regression is not None:
        return regression
    if prior is not None:
        return "EXISTING"
    if native_cpp_baseline_unknown(finding, baseline):
        return "UNKNOWN"
    return "NO_MATCHING_BASELINE_RECORD"


def _finding_disposition(
    finding: Finding, collection: str, static_reason: str | None, relation: str
) -> str:
    """Explain the existing gate or why a displayed observation didn't block."""
    if static_reason is not None:
        return static_reason
    if relation in {"INTRODUCED", "WORSENED"}:
        return "BLOCKS_VIA_QG179"
    if collection == "test_findings":
        return "NONBLOCKING_TEST"
    if (
        finding.code in BASELINE_GATE_EXEMPT_CODES
        or finding.evidence.get("qg179_exempt") is True
    ):
        return "DIFF_EXEMPT"
    if is_unresolved_quality_candidate(finding):
        return "SEMANTIC_CANDIDATE"
    if relation == "UNKNOWN":
        return "BASELINE_EVIDENCE_INCOMPLETE"
    return "OBSERVED"


def _finding_dispositions(
    report: ScanReport,
    static_reasons: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Join reported findings to existing gate evidence using collection and position."""
    regressions = {
        row["fingerprint"]: group.upper()
        for finding in report.findings
        if finding.code == "QG179"
        for group in ("introduced", "worsened")
        for row in finding.evidence.get(group, ())
    }
    references = {
        (ref["collection"], ref["fingerprint"], ref["line"], ref["column"]): reason[
            "kind"
        ]
        for reason in reversed(static_reasons)
        if (ref := reason.get("finding")) is not None
    }
    contracts = report.interface_diff.contract_findings if report.interface_diff else ()
    rows = []
    for collection, findings, baseline in (
        ("findings", report.findings, report.baseline),
        ("test_findings", report.test_findings, report.test_baseline),
        ("contract_findings", contracts, report.baseline),
    ):
        baseline_severities = baseline.finding_severities if baseline else {}
        qg179_entries = regressions if collection == "findings" else {}
        for item in findings:
            ref = finding_reference(item, collection)
            fingerprint = ref["fingerprint"]
            key = (collection, fingerprint, item.line, item.column)
            level = item.evidence.get("profile_rule_level")
            prior = baseline_severities.get(fingerprint)
            relation = _baseline_relation(
                item, baseline, prior, qg179_entries.get(fingerprint)
            )
            rows.append(
                {
                    **ref,
                    "original_severity": report.policy_severities.get(
                        key, item.severity
                    ),
                    "effective_severity": item.severity,
                    "profile_level": level,
                    "profile_source": report.profile_source
                    if level is not None
                    else None,
                    "baseline_relation": relation,
                    "baseline_severity": prior,
                    "disposition": _finding_disposition(
                        item, collection, references.get(key), relation
                    ),
                }
            )
    return rows


def static_explanation(
    report: ScanReport, *, additions_reviewed: bool = False
) -> dict[str, Any]:
    """Expose the existing gate and provider observations with separate ownership.

    Args:
        report: Current completed scan.
        additions_reviewed: Whether Verify accepted the current ADD obligations.

    Returns:
        Static status, ordered reasons, Profile dispositions and coverage facts.
    """
    reasons = []
    status = code_status(report, additions_reviewed=additions_reviewed, reasons=reasons)
    provider = report.multilang_summary
    return {
        "static": status,
        "static_reasons": reasons,
        "profile_source": report.profile_source or None,
        "comparison_mode": report.comparison_mode,
        "findings": _finding_dispositions(report, reasons),
        "severity_totals": production_severities(report),
        "policy_exclusions": report.policy_exclusions,
        "coverage": {
            "status": provider.get("language_coverage_verdict", "NOT_MEASURED"),
            "languages": provider.get("language_coverage", []),
            "cpp_build_discovery": provider.get("cpp_build_discovery_state"),
            "cpp_native_failures": provider.get("cpp_native_failures", []),
            "scope_notes": list(report.scope_notes),
        },
    }


def gate_summary(decision: dict[str, Any]) -> str:
    """Render the stage fields shared by CLI summaries and JSON consumers.

    Args:
        decision: Assessment for one Audit or Verify execution.

    Returns:
        Compact single-line status derived exclusively from the execution result.
    """
    return (
        f"execution={decision['execution']} static={decision['static'] or 'N/A'} "
        f"review={decision['review']} final={decision['final'] or 'PENDING_VERIFY'} "
        f"exit={decision['exit_code']}"
    )


def disposition_markdown(explanation: dict[str, Any]) -> list[str]:
    """Render the same static decisions and finding identities as the JSON report.

    Args:
        explanation: Projection for the current scan before manual review.

    Returns:
        Markdown lines suitable for a protected report block.
    """
    from .report_schema import escape

    lines = ["### 静态裁决理由", ""]
    for reason in explanation["static_reasons"]:
        finding = reason.get("finding")
        interface = reason.get("interface")
        detail = reason.get("detail", "")
        if finding:
            detail = f"{finding['code']} {finding['path']}:{finding['line']}:{finding['column']}"
        elif interface:
            detail = (
                f"{interface['path']} · {interface['symbol']} · {interface['change']}"
            )
        lines.append(f"- {reason['kind']} · {escape(detail)}")
    if not explanation["static_reasons"]:
        lines.append("- 无静态阻断或静态待审原因。")
    lines.extend(
        [
            "",
            f"- 分析覆盖：{escape(explanation['coverage']['status'])}",
            "- 最终裁决由 Verify 产生。",
            "",
            "| Finding / 位置 | 原始级别 | 生效级别 | Profile 策略 | 基线关系 | 处置 |",
            "|---|---|---|---|---|---|",
        ]
    )
    for row in explanation["findings"]:
        location = (
            f"{row['collection']} / {row['path']}:{row['line']}:{row['column']} / "
            f"{row['fingerprint']}"
        )
        policy = (
            f"{row['profile_level']} ({row['profile_source']})"
            if row["profile_level"]
            else "DEFAULT"
        )
        lines.append(
            f"| {escape(location)} | {row['original_severity']} | "
            f"{row['effective_severity']} | {escape(policy)} | "
            f"{row['baseline_relation']} | {row['disposition']} |"
        )
    if explanation["policy_exclusions"]:
        lines.extend(["", "### 已匹配的排除策略", ""])
        for row in explanation["policy_exclusions"]:
            lines.append(
                f"- {row['reason']} · {row['code']} {escape(row['path'])}:{row['line']}"
            )
    return lines
