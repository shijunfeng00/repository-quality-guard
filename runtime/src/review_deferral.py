"""Load explicit Verify-only authorization to defer selected semantic review."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path


def load_review_deferral(path: Path, root: Path, report: str) -> frozenset[str]:
    """Bind a local approval to the clean Git HEAD and exact report text.

    Args:
        path: Explicitly selected JSON authorization outside the audited repo.
        root: Git root of the full repository under review.
        report: UTF-8 report text with normalized line endings.

    Returns:
        Exact SEM identifiers submitted for this invocation's eligibility check.
    """
    path = path.expanduser().resolve(strict=True)
    if path.is_relative_to(root):
        raise ValueError("延期确认文件必须位于被审计仓库外")
    approval = json.loads(path.read_text(encoding="utf-8"))
    fields = {"schema", "commit", "report_sha256", "approver", "reason", "items"}
    if not isinstance(approval, dict) or set(approval) != fields:
        raise ValueError("延期确认文件字段与协议不符")
    if approval["schema"] != "rqg-review-deferral-v1":
        raise ValueError("延期确认文件版本不支持")
    for field in ("approver", "reason"):
        value = approval[field]
        if not isinstance(value, str) or not value.strip() or not value.isprintable():
            raise ValueError(f"延期确认文件缺少有效的 {field}")
    if approval["report_sha256"] != hashlib.sha256(report.encode("utf-8")).hexdigest():
        raise ValueError("延期确认与当前审计报告不匹配")
    items = approval["items"]
    if (
        not isinstance(items, list)
        or not items
        or any(
            not isinstance(item, str) or not re.fullmatch(r"SEM-[0-9a-f]{10}", item)
            for item in items
        )
    ):
        raise ValueError("延期确认需要有效的 SEM 标识列表")
    approved = frozenset(items)
    if len(approved) != len(items):
        raise ValueError("延期确认包含重复的 SEM 标识")
    try:
        head = subprocess.check_output(
            ["git", "rev-parse", "--verify", "HEAD^{commit}"],
            cwd=root,
            text=True,
            timeout=15,
        ).strip()
        tracked_changes = subprocess.check_output(
            ["git", "status", "--porcelain", "--untracked-files=no"],
            cwd=root,
            text=True,
            timeout=15,
        )
    except subprocess.SubprocessError as error:
        raise ValueError("无法确认延期范围的 Git 身份") from error
    if head != approval["commit"] or tracked_changes:
        raise ValueError("延期确认要求干净的工作树和完全匹配的 Git HEAD")
    return approved
