"""独立报告输入：已冻结源码、同位置候选与改变后的内容身份。"""

from pathlib import Path
from tempfile import TemporaryDirectory

from runtime.src.model import Finding, QualityBaseline, ScanReport
from runtime.src.compact_report import render_compact_report
import re
import subprocess


def prepare_review_obligations():
    """通过公开报告渲染/验证入口检查证据绑定，不模拟实际机器扫描。"""
    for scenario in ("correct", "wrong", "stale"):
        yield from _prepare_review_obligation(scenario)


def _prepare_review_obligation(scenario):
    """Keep the project and report alive through the production validation."""
    global _review_context
    with TemporaryDirectory(prefix="rqg-review-evidence-") as directory:
        root = Path(directory)
        (root / "sample.py").write_text("value = 1\n", encoding="utf-8")
        for args in (
            ("init", "-q"),
            ("add", "sample.py"),
            (
                "-c",
                "user.name=Report Fixture",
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
        report = ScanReport(
            root=Path(directory),
            files_scanned=1,
            definitions=1,
            git_repository=True,
            baseline=QualityBaseline(
                revision="HEAD",
                files_scanned=1,
                definitions=1,
                documented_definitions=0,
                complete_docstrings=0,
                docstring_definitions=0,
                summary={"critical": 0, "error": 0, "warning": 0, "info": 0},
                by_rule={},
                by_file={},
            ),
            findings=[
                Finding(
                    "QG025",
                    "warning",
                    "medium",
                    "sample.py",
                    2,
                    1,
                    "候选语义",
                    "consume",
                    "核实实际字段合同",
                    {
                        "semantic_review_required": True,
                        "semantic_review_kind": "fallback",
                        "semantic_review_question": "Q6",
                        "unproven_obligation": "调用方是否允许省略",
                    },
                )
            ],
        )
        text = render_compact_report(report, "HEAD")
        match = re.search(
            r"^\| (SEM-[0-9a-f]{10}) \| .* \| `(RQG-EVIDENCE-[0-9a-f]{64})` \|$",
            text,
            re.M,
        )
        if not match:
            raise AssertionError("semantic evidence missing")
        item, token = match.groups()
        answer = f"| {item} | JUSTIFIED | 调用方业务合同 | 保留 | {token} 源码证据 |"
        if scenario == "wrong":
            answer = answer.replace(token, "RQG-EVIDENCE-" + "0" * 64)
        filled = text.replace(
            f"| {item} | PENDING | PENDING | PENDING | PENDING |", answer
        )
        if scenario == "stale":
            report.findings[0].evidence["unproven_obligation"] = "新调用方义务"
            refreshed = render_compact_report(report, "HEAD", filled)
        else:
            refreshed = render_compact_report(report, "HEAD", filled)
        _review_context = (item, refreshed, text)
        yield ((filled, report, "HEAD"), {})


def review_context():
    """Return the current prepared input metadata for independent comparison."""
    return _review_context
