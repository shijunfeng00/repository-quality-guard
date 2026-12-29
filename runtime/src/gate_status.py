from __future__ import annotations

from .config import is_test_path
from .model import Finding, ScanReport
from .report_schema import BASELINE_GATE_EXEMPT_CODES, SEVERITY_RANK

INTERFACE_APPROVAL_CAPABILITY = "interface-approval-required"
REPORT_GATE_EXIT_CODE = 3
REVIEW_REQUIRED_EXIT_CODE = 5

_ABSOLUTE_BLOCKERS = frozenset(
    {"QG149", "QG168", "QG179", "QG183", "QG186", "QG189", "QG190"}
)


def absolute_blocker_codes() -> frozenset[str]:
    """返回当前工作树存在即阻断的稳定规则集合。

    Returns:
        不允许被普通 Delta 或语义说明抵消的绝对阻断规则编码。
    """
    return _ABSOLUTE_BLOCKERS


def is_absolute_blocker_finding(
    finding: Finding,
    report: ScanReport,
    *,
    test_finding: bool = False,
) -> bool:
    """判断单条 Finding 是否按 code_status 的规则直接构成绝对阻断。

    Args:
        finding: 当前报告中的生产或测试 Finding。
        report: 包含项目 Profile 与完整 Finding 集合的扫描报告。
        test_finding: Finding 是否来自独立的 test_findings 集合。

    Returns:
        bool: 该 Finding 是否会通过绝对阻断路径使静态门禁 REJECT。
    """
    evidence = finding.evidence
    if test_finding:
        return (
            finding.code in {"QG241", "QG242", "QG243", "QG244", "QG245"}
            and evidence.get("absolute_blocker") is True
        )
    return evidence.get("absolute_blocker") is True or (
        finding.code in _ABSOLUTE_BLOCKERS
        and not is_test_path(finding.path, report.project_name)
    )


def finding_reference(finding: Finding, collection: str) -> dict[str, str | int]:
    """Identify a Finding across gate explanations and report collections.

    Args:
        finding: Finding already present in the current scan.
        collection: Production, test or interface contract collection.

    Returns:
        Stable fingerprint and exact location within the collection.
    """
    return {
        "collection": collection,
        "fingerprint": finding.fingerprint,
        "code": finding.code,
        "path": finding.path,
        "line": finding.line,
        "column": finding.column,
    }


def code_status(
    report: ScanReport,
    *,
    additions_reviewed: bool = False,
    reasons: list[dict[str, object]] | None = None,
) -> str:
    """按生产质量零回归和接口人工审查计算三态静态结论。

    Args:
        report: 包含当前发现、Git 质量基线和接口差分的扫描报告。
        additions_reviewed: 仅由完整且源证绑定有效的 Verify 确认普通新增义务已完成。
        reasons: 可选的有序裁决证据接收方。

    Returns:
        ``ACCEPT``、``REVIEW_REQUIRED`` 或 ``REJECT``。
    """
    interface_diff = report.interface_diff
    absolute_test_contract = [
        finding
        for finding in report.test_findings
        if is_absolute_blocker_finding(finding, report, test_finding=True)
    ]
    absolute_code = [
        finding
        for finding in report.findings
        if is_absolute_blocker_finding(finding, report)
    ]
    interface_errors = interface_diff.errors if interface_diff is not None else ()
    rejected = bool(
        report.baseline_error
        or absolute_test_contract
        or absolute_code
        or interface_errors
    )
    if reasons is not None:
        if report.baseline_error:
            reasons.append({"kind": "BASELINE_FAILED", "detail": report.baseline_error})
        for collection, findings in (
            ("test_findings", absolute_test_contract),
            ("findings", absolute_code),
        ):
            reasons.extend(
                {
                    "kind": "ABSOLUTE_BLOCKER",
                    "finding": finding_reference(finding, collection),
                }
                for finding in findings
            )
        reasons.extend(
            {"kind": "INTERFACE_ERROR", "detail": error} for error in interface_errors
        )
    elif rejected:
        return "REJECT"
    # 已审核的普通新增可以闭环；存量声明变化、权限提升、协议和实际
    # Profile 审批约束仍独立保留。无 Git 质量基线时不能使用新增闭环。
    allow_additions = (
        additions_reviewed
        and report.git_repository
        and report.baseline is not None
        and INTERFACE_APPROVAL_CAPABILITY not in report.profile_capabilities
    )
    review_changes = ()
    protocol_review = ()
    if interface_diff is not None:
        eligible_changes = (
            change
            for change in interface_diff.changes
            if not report.is_test_path(change.path)
            and change.change != "removed"
            and change.kind != "file"
        )
        review_changes = []
        for change in eligible_changes:
            promotion = change.details.get("interface_policy", {}).get(
                "visibility_promotion_from"
            )
            if allow_additions and change.change == "added" and not promotion:
                if reasons is not None:
                    reasons.append(
                        {"kind": "APPROVED_ADDITION", "interface": change.to_dict()}
                    )
            else:
                review_changes.append(change)
        protocol_review = tuple(
            finding
            for finding in interface_diff.contract_findings
            if finding.code == "QG182" and not report.is_test_path(finding.path)
        )
    # Native compilation/coverage belongs to build diagnostics, not the
    # repository's static code-quality verdict. Keep those observations in
    # the report without escalating ACCEPT to REVIEW_REQUIRED.
    has_review = bool(review_changes or protocol_review)
    current_quality = (
        [
            finding
            for finding in report.findings
            if all(
                (
                    finding.severity in SEVERITY_RANK,
                    not finding.code.startswith(("QG98", "QG99")),
                    finding.code not in BASELINE_GATE_EXEMPT_CODES,
                )
            )
        ]
        if report.baseline is None
        else []
    )
    if reasons is not None:
        reasons.extend(
            {"kind": "REVIEW_INTERFACE", "interface": change.to_dict()}
            for change in review_changes
        )
        reasons.extend(
            {
                "kind": "REVIEW_PROTOCOL",
                "finding": finding_reference(finding, "contract_findings"),
            }
            for finding in protocol_review
        )
        reasons.extend(
            {
                "kind": "QUALITY_WITHOUT_BASELINE",
                "finding": finding_reference(finding, "findings"),
            }
            for finding in current_quality
        )
    if rejected:
        return "REJECT"
    if current_quality:
        return "REVIEW_REQUIRED"
    return "REVIEW_REQUIRED" if has_review else "ACCEPT"


def final_gate_status(
    final_check: bool,
    report_contract_findings: list[Finding],
    tool_status: str,
    semantic_status: str,
) -> str:
    """合并报告、静态事实与模型结论，返回最终三态门禁。"""
    if (
        report_contract_findings
        or not final_check
        or "REJECT"
        in {
            tool_status,
            semantic_status,
        }
    ):
        return "REJECT"
    if "REVIEW_REQUIRED" in {tool_status, semantic_status}:
        return "REVIEW_REQUIRED"
    return "ACCEPT"


def final_exit_code(
    final_status: str,
    report_contract_findings: list[Finding],
    code_exit: int,
) -> int:
    """把最终三态和报告契约结果映射为稳定退出码。"""
    if report_contract_findings:
        return REPORT_GATE_EXIT_CODE
    if final_status == "REJECT":
        return 1
    if final_status == "REVIEW_REQUIRED":
        return REVIEW_REQUIRED_EXIT_CODE
    return code_exit
