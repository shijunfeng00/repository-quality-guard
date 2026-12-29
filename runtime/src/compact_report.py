"""紧凑审计报告：机器填事实、关系影响，模型填写语义、测试契约、减法与整包提交说明。"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

from .behavior_families import family_rows
from .commit_policy import validate_commit_command
from .gate_explanation import (
    disposition_markdown,
    production_severities,
    static_explanation,
)
from .gate_status import (
    INTERFACE_APPROVAL_CAPABILITY,
    code_status,
    is_absolute_blocker_finding,
)
from .model import Finding, ScanReport
from .report_contract import ReportFacts, build_report_facts
from .report_schema import escape, front_matter
from .semantic_review import (
    is_unresolved_quality_candidate,
    semantic_review_candidates,
    semantic_review_key,
)
from .case_purpose_review import changed_case_purposes

REPORT_SCHEMA = "repository-quality-guard/audit-v18.0"
REPORT_FILENAME = "代码质量审计报告.md"
REPORT_TITLE = "# Repository Quality Guard 审计报告"
REQUIRED_SECTIONS = (
    "## 1. 审计元数据",
    "## 2. 变更事实",
    "## 3. 静态质量门禁",
    "## 4. 新增与接口必要性审判",
    "## 5. 语义审计账本",
    "## 6. 十一项架构拷问",
    "## 7. Reduction Pass",
    "## 8. 最终门禁",
    "## 9. 提交 Commit",
)
AUTO_BLOCK = re.compile(
    r"<!-- RQG:AUTO:BEGIN (?P<name>[a-z_]+) -->\n(?P<body>.*?)\n<!-- RQG:AUTO:END (?P=name) -->",
    re.DOTALL,
)
PLACEHOLDERS = (
    "PENDING",
    "待填写",
    "TODO",
    "TBD",
    "以后处理",
    "后续处理",
    "应该没问题",
)
_MANUAL_KEYS = (
    "行为需求",
    "可验证场景",
    "设计边界与唯一所有者",
    "本轮非目标",
    "检查范围",
    "可继续削减项",
    "已执行减法",
    "保留项证据",
    "Reduction结论",
)

_TABLE_HEADER_ROWS = 2

QUESTION_TITLES = (
    "Q1. 可观察需求、失败场景、边界和非目标是否清楚，修改是否只服务于已证明需求？",
    "Q2. 是否优先保持 accepted design baseline 的既有接口、参数、返回结构、协议与 owner；任何变化是否由本轮明确需求授权，并同步生产方、消费方、README、Prompt、配置与测试？",
    "Q3. 新增或新实现能力是否先检索 API 目录/BM25 Top10、阅读真实源码与调用方，并尝试删除、内联、合并、复用或 code-judo 方案；复杂度是否真正减少而不是搬到更多 helper/mode/layer？",
    "Q4. 每项职责是否位于唯一 canonical owner/layer；本轮是否让局部 feature knowledge 泄漏到 shared/controller/state/infra，或让依赖方向、耦合与状态传播变得更难局部推理？",
    "Q5. 是否存在重复实现、父类能力下沉、子类共性未上提、已有公共协作者未复用，或新增 wrapper/helper 只是转发/改名/搬运复杂度而没有赚回自身间接性？",
    "Q6. 本轮 fallback、宽松契约、suppression、动态属性、静默截断和返回结构漂移是否全部完成语义裁决？",
    "Q7. docstring、注释与接口说明是否准确反映实现和可验证契约，没有删除或弱化必要说明？",
    "Q8. 是否破坏缓存、append-only、session/loop、事务、并发、锁或资源生命周期顺序；相关状态更新是否保持必要原子性，独立步骤是否被无意义串行编排并制造额外中间态？",
    "Q9. Critical/Error/Warning 是否独立核算；新增债务是否为零，diff 文件内存量是否已修复或给出具体延期闭环，非 diff 存量是否仅作为 inventory，Reduction 是否真正减少复杂度而非重排？",
    "Q10. 是否存在未经授权的正则、关键词、词表、阈值或硬编码启发式替代协议、领域算法或语义模型判断？",
    "Q11. 公开接口的输入、输出、异常、状态及副作用是否由独立预期的正反行为 Cases 检查，并保留已确认的 Bug 防回归责任？是否避免测试锁定内部实现形状？",
)

_CASE_PURPOSE_ROW = re.compile(
    r"^\| (?P<id>CASE-PURPOSE-[0-9a-f]{12}) \| (?P<answer>YES|NO|PENDING) \|$",
    re.MULTILINE,
)
_CASE_CHANGE_ROW = re.compile(
    r"^\| (?P<id>CASE-PURPOSE-[0-9a-f]{12}) \| "
    r"(?P<change>[^|]*?) \| (?P<reason>[^|]*?) \| (?P<evidence>[^|]*?) \|$",
    re.MULTILINE,
)
_CHANGE_REFERENCE = re.compile(r"^CHANGE-[A-Za-z0-9][A-Za-z0-9._/-]{3,}$")


VALID_QUESTION_STATUS = frozenset({"PASS", "BLOCKING", "NOT_APPLICABLE"})
VALID_ADD_STATUS = frozenset({"JUSTIFIED", "BLOCKING"})
VALID_SEMANTIC_VERDICTS = frozenset(
    {
        "JUSTIFIED",
        "JUSTIFIED_EXTERNAL_COMPAT",
        "JUSTIFIED_USER_DEGRADATION",
        "JUSTIFIED_OPTIONAL_CAPABILITY",
        "JUSTIFIED_BEST_EFFORT_SIDE_EFFECT",
        "JUSTIFIED_PROTOCOL",
        "JUSTIFIED_EXPLICIT_UNION",
        "JUSTIFIED_NARROW_SUPPRESSION",
        "JUSTIFIED_DEPENDENCY_CONTRACT",
        "BLOCKING",
    }
)

_ADD_ROW = re.compile(
    r"^\| (?P<id>ADD-\d{3,}) \| `(?P<symbol>.*?)` \| (?P<reuse>.*?) \| "
    r"(?P<owner>.*?) \| (?P<necessity>.*?) \| (?P<evidence>.*?) \| (?P<status>[A-Z_]+) \|$",
    re.MULTILINE,
)
_SEM_ROW = re.compile(
    r"^\| (?P<id>SEM-[0-9a-f]{10}) \| (?P<verdict>[A-Z_]+) \| (?P<reason>.*?) \| "
    r"(?P<action>.*?) \| (?P<evidence>.*?) \|$",
    re.MULTILINE,
)
_DEBT_ROW = re.compile(
    r"^\| (?P<id>DEBT-[0-9a-f]{10}) \| (?P<decision>[A-Z_]+) \| "
    r"(?P<reason>.*?) \| (?P<impact>.*?) \| (?P<closure>.*?) \|$",
    re.MULTILINE,
)
VALID_TEST_CHANGE_KINDS = frozenset(
    {
        "REQUIREMENT_CHANGE",
        "BUG_FIX",
        "TEST_DEFECT",
        "TEST_REFACTOR",
        "STABLE_ARCHITECTURE_CONTRACT",
        "IMPLEMENTATION_COUPLED",
    }
)
VALID_TEST_CHANGE_STATUS = frozenset({"JUSTIFIED", "BLOCKING"})
_QUESTION_BLOCK = re.compile(
    r"^### (?P<title>Q\d+\..+?)\n\n- 状态：(?P<status>[A-Z_]+)\n"
    r"- 证据：(?P<evidence>.+?)\n- 结论：(?P<conclusion>.+?)(?=\n\n### Q|\n\n## 7\.)",
    re.MULTILINE | re.DOTALL,
)
_MANUAL_LINE = re.compile(
    r"^- (?P<key>行为需求|可验证场景|设计边界与唯一所有者|本轮非目标|检查范围|可继续削减项|已执行减法|保留项证据|Reduction结论)：(?P<value>.*)$",
    re.MULTILINE,
)
_COMMIT_BLOCK = re.compile(
    r'```bash\n(?P<command>git commit -m ".*?"\n?)```',
    re.DOTALL,
)
_PENDING_COMMIT_COMMAND = (
    'git commit -m "PENDING: 概括整个 patch\n\n- PENDING\n- PENDING"'
)


@dataclass(slots=True, frozen=True)
class SemanticItem:
    """
    绑定当前语义候选与稳定 SEM ID。

    Attributes:
        item_id: 稳定语义审计标识。
        finding: 原始静态 finding。
        delta: 是否为相对 Git baseline 新增的语义候选。
        touched_historical: 是否为本轮触及文件中的历史候选。
        current_without_baseline: 无基线时的当前语义责任，不属于 Delta。
    """

    item_id: str
    finding: Finding
    delta: bool
    touched_historical: bool
    current_without_baseline: bool = False

    @property
    def due(self) -> bool:
        """当前语义义务包含无 Git 基线的实仓当前输入，不将其冒充 Delta。"""
        return self.delta or self.touched_historical or self.current_without_baseline


@dataclass(slots=True, frozen=True)
class ReportValidation:
    """
    保存紧凑报告验证结果与语义状态。

    Attributes:
        issues: 报告契约或证据错误。
        semantic_status: 语义层最终状态。
    """

    issues: tuple[str, ...]
    semantic_status: str
    sections: tuple[tuple[str, int], ...] = ()
    changed_count: int | None = None
    review_pending: bool = False

    @property
    def passed(self) -> bool:
        """没有结构/证据问题时返回 True。"""
        return not self.issues


def _auto(name: str, lines: Iterable[str]) -> list[str]:
    """包装不可由模型修改的自动事实块。"""
    return [f"<!-- RQG:AUTO:BEGIN {name} -->", *lines, f"<!-- RQG:AUTO:END {name} -->"]


def _semantic_items(report: ScanReport, facts: ReportFacts) -> tuple[SemanticItem, ...]:
    """基于同一份报告事实构造语义候选，避免重复 Git/测试事实计算。"""
    baseline = report.baseline
    remaining = (
        Counter()
        if baseline is None
        else Counter(baseline.semantic_review_fingerprints)
    )
    changed_paths = {item.path for item in facts.changed_files}
    occurrences: defaultdict[str, int] = defaultdict(int)
    items: list[SemanticItem] = []
    for finding in semantic_review_candidates(list(report.findings)):
        key = semantic_review_key(finding)
        occurrences[key] += 1
        historical = remaining[key] > 0
        if historical:
            remaining[key] -= 1
        # Normal review is change-scoped: a stable untouched historical
        # candidate remains in the baseline inventory, not the edit ledger.
        # Compare baseline occurrences *before* filtering to preserve stable IDs.
        touched = historical and finding.path in changed_paths
        if baseline is not None and historical and not touched:
            continue
        items.append(
            SemanticItem(
                item_id="SEM-"
                + hashlib.sha256(f"{key}:{occurrences[key]}".encode()).hexdigest()[:10],
                finding=finding,
                delta=baseline is not None and not historical,
                touched_historical=touched,
                current_without_baseline=baseline is None,
            )
        )
    return tuple(sorted(items, key=lambda item: item.item_id))


def semantic_items(report: ScanReport) -> tuple[SemanticItem, ...]:
    """
    用 baseline 多重计数区分新增候选，避免单纯行号移动制造伪 Delta。

    Args:
        report: 当前完整生产扫描报告。

    Returns:
        带稳定 SEM ID、Delta 与 touched-historical 标记的语义候选。
    """
    revision = report.baseline.revision if report.baseline is not None else "HEAD"
    facts = build_report_facts(report, revision)
    return _semantic_items(report, facts)


def _manual_values(existing: str | None) -> dict[str, str]:
    """从旧报告读取固定人工字段；缺失字段统一显式初始化为 PENDING。"""
    result = dict.fromkeys(_MANUAL_KEYS, "PENDING")
    if existing is None:
        return result
    for match in _MANUAL_LINE.finditer(existing):
        result[match.group("key")] = match.group("value").strip()
    return result


def _existing_add_rows(
    existing: str | None,
) -> dict[str, tuple[str, str, str, str, str]]:
    """按 ADD ID 读取旧报告人工裁决。"""
    if not existing:
        return {}
    return {
        match.group("id"): (
            match.group("reuse"),
            match.group("owner"),
            match.group("necessity"),
            match.group("evidence"),
            match.group("status"),
        )
        for match in _ADD_ROW.finditer(existing)
    }


def _existing_sem_rows(existing: str | None) -> dict[str, tuple[str, str, str, str]]:
    """按 SEM ID 读取旧报告人工语义裁决。"""
    if not existing:
        return {}
    return {
        match.group("id"): (
            match.group("verdict"),
            match.group("reason"),
            match.group("action"),
            match.group("evidence"),
        )
        for match in _SEM_ROW.finditer(existing)
    }


def _existing_debt_rows(
    existing: str | None,
) -> dict[str, tuple[str, str, str, str]]:
    """Read stable touched-debt deferrals from a previous report."""
    if not existing:
        return {}
    return {
        match.group("id"): (
            match.group("decision"),
            match.group("reason"),
            match.group("impact"),
            match.group("closure"),
        )
        for match in _DEBT_ROW.finditer(existing)
    }


def _existing_questions(existing: str | None) -> dict[str, tuple[str, str, str]]:
    """按 Q 编号保留旧报告固定架构拷问答案。"""
    if not existing:
        return {}
    result: dict[str, tuple[str, str, str]] = {}
    for match in _QUESTION_BLOCK.finditer(existing):
        result[match.group("title").split(".", 1)[0]] = (
            match.group("status"),
            match.group("evidence"),
            match.group("conclusion"),
        )
    return result


def _report_digest(
    report: ScanReport, facts: ReportFacts, items: tuple[SemanticItem, ...]
) -> str:
    """绑定当前 Git/接口/质量/语义候选的报告事实摘要。"""
    # 只绑定实际读取的源内容、配置和Git依赖，避免将报告自身等非源码文件
    # 的新增枚举项当作业务源码变化。
    views = (report.source_manifest, report.source_manifest.get("base", {}))
    identities = [
        {
            "snapshot": view.get("snapshot"),
            "selection_policy": view.get("selection_policy"),
            "files": {
                path: row
                for path, row in view.get("files", {}).items()
                if row["sha256"] or row["git_object"]
            },
        }
        for view in views
    ]
    payload = "\n".join(
        [
            facts.digest,
            f"git_repository={report.git_repository}",
            code_status(report),
            json.dumps(
                [
                    report.project_name,
                    report.profile_source,
                    sorted(report.profile_capabilities),
                ],
                ensure_ascii=False,
            ),
            json.dumps(
                report.relation_graph.get("interface_impacts", ()),
                ensure_ascii=False,
                sort_keys=True,
            ),
            json.dumps(identities, ensure_ascii=False, sort_keys=True),
            json.dumps(
                [item.to_dict() for item in report.findings],
                ensure_ascii=False,
                sort_keys=True,
            ),
            json.dumps(
                [item.to_dict() for item in report.test_findings],
                ensure_ascii=False,
                sort_keys=True,
            ),
            *(
                f"{item.item_id}:{semantic_review_key(item.finding)}:{item.delta}"
                for item in items
            ),
        ]
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def _append_metadata_and_changes(
    lines: list[str],
    report: ScanReport,
    revision: str,
    manual: dict[str, str],
    facts: ReportFacts,
) -> None:
    """追加审计元数据与机器变更事实。"""
    counts = production_severities(report)
    lines.extend(
        [
            "## 1. 审计元数据",
            "",
            *_auto(
                "metadata",
                [
                    f"- Profile：`{report.project_name or '通用'}`",
                    f"- Profile 来源：`{report.profile_source or '未提供'}`",
                    "- 接口新增审批："
                    + (
                        "Profile 要求人工确认。"
                        if INTERFACE_APPROVAL_CAPABILITY in report.profile_capabilities
                        else "普通新增由源证 ADD 答卷及 Verify 闭环。"
                    ),
                    f"- Git 基线：`{revision or 'N/A'}`",
                    (
                        f"- Accepted design baseline：Git `{revision}`（设计权威来自冻结 revision，不来自 author/committer identity）。"
                        if report.baseline is not None
                        else "- Accepted design baseline：N/A（当前源码静态事实，不声称存在 Git 历史比较）。"
                    ),
                    f"- 比较目标：`{report.comparison_target}`",
                    f"- 静态事实门禁：**{code_status(report)}**",
                    f"- Critical / Error / Warning / Info：**{counts['critical']} / {counts['error']} / {counts['warning']} / {counts['info']}**",
                    *(
                        [
                            "- 多语言事实："
                            + ", ".join(
                                f"{language}={count}"
                                for language, count in report.multilang_summary[
                                    "files"
                                ].items()
                            )
                            + f"；multilang findings={report.multilang_summary['findings']}"
                            + f"；能力覆盖={report.multilang_summary.get('language_coverage_verdict', 'NOT_MEASURED')}"
                        ]
                        if report.multilang_summary
                        else []
                    ),
                ],
            ),
            "",
            *_auto(
                "language_coverage",
                [
                    "| 语言 | 生产文件 | 测试文件 | 实际 Provider | 可证明覆盖状态 |",
                    "|---|---:|---:|---|---|",
                    *(
                        f"| `{escape(str(row['language']))}` | {row['production_files']} | "
                        f"{row['test_files']} | `{escape(str(row['provider']))}` | "
                        f"`{escape(str(row['status']))}` |"
                        for row in report.multilang_summary.get("language_coverage", ())
                    ),
                    *(
                        ["| — | — | — | — | NOT_MEASURED |"]
                        if "language_coverage" not in report.multilang_summary
                        else ["| — | 0 | 0 | — | NO_SUPPORTED_SOURCE_OBSERVED |"]
                        if not report.multilang_summary["language_coverage"]
                        else []
                    ),
                ],
            ),
            "",
            *_auto(
                "gate_explanation", disposition_markdown(static_explanation(report))
            ),
            "",
            "### 审计输入与文件职责",
            "",
            *_auto("source_inputs", _source_input_rows(report)),
            "",
            f"- 行为需求：{manual['行为需求']}",
            f"- 可验证场景：{manual['可验证场景']}",
            f"- 设计边界与唯一所有者：{manual['设计边界与唯一所有者']}",
            f"- 本轮非目标：{manual['本轮非目标']}",
            "",
            "## 2. 变更事实",
            "",
        ]
    )
    file_rows = ["| 状态 | 文件 | + / - |", "|---|---|---:|"]
    file_rows.extend(
        f"| `{escape(item.status)}` | `{escape(item.path)}` | +{item.added}/-{item.removed} |"
        for item in facts.changed_files
    )
    if not report.git_repository:
        file_rows.append("| N/A | 当前目录源码审计 | N/A |")
    elif len(file_rows) == _TABLE_HEADER_ROWS:
        file_rows.append("| — | 无生产文件变化 | 0 |")
    lines.extend(_auto("changed_files", file_rows))
    change_rows = ["| Change | Kind | Symbol | Path |", "|---|---|---|---|"]
    if report.interface_diff is not None:
        change_rows.extend(
            f"| `{change.change}` | `{change.kind}` | `{escape(change.symbol)}` | `{escape(change.path)}` |"
            for change in report.interface_diff.changes
            if not report.is_test_path(change.path)
        )
    if not report.git_repository:
        change_rows.append("| N/A | — | — | — |")
    elif len(change_rows) == _TABLE_HEADER_ROWS:
        change_rows.append("| unchanged | — | — | — |")
    lines.extend(
        [
            "",
            "### Definition / API 变化",
            "",
            *_auto("definition_changes", change_rows),
            "",
        ]
    )
    test_rows = [
        "| Test file | Git status | Lines + / - | Current test findings |",
        "|---|---|---:|---|",
    ]
    for change in facts.test_changed_files:
        risks = sorted(
            {
                finding.code
                for finding in report.test_findings
                if finding.path == change.path
            }
        )
        test_rows.append(
            f"| `{escape(change.path)}` | `{escape(change.status)}` | "
            f"+{change.added} / -{change.removed} | "
            f"{', '.join(risks) if risks else '—'} |"
        )
    if not report.git_repository:
        test_rows.append("| — | N/A | N/A | 当前源码扫描 |")
    elif len(test_rows) == _TABLE_HEADER_ROWS:
        test_rows.append("| — | — | 0 | 无测试文件变化 |")
    test_summary = [
        f"- 变更测试文件：{len(facts.test_changed_files)}",
        f"- 测试接口声明变化：{len(facts.test_interface_changes)}",
        f"- 需要逐项回答目的审计的标准 TestCase：{sum(p.kind != 'REMOVED' for p in _test_case_purposes(report, revision))}",
        "- 尚未迁移的旧测试行为覆盖：未验证，不以接口声明数量推断 Case 数量。",
    ]
    if not report.git_repository:
        test_summary = ["- Git 测试变更：N/A（当前目录源码审计）"]
    lines.extend(
        [
            "### Tests 变化",
            "",
            *_auto("test_change_summary", test_summary),
            "",
            *_auto("test_changed_files", test_rows),
            "",
            "### 测试质量发现",
            "",
            *_auto("test_findings", _finding_rows(report.test_findings, "测试")),
            "",
        ]
    )


def _source_input_rows(report: ScanReport) -> list[str]:
    """从审计持有的清单列出来源和职责，不从报告路径重新猜测。"""
    manifest = report.source_manifest
    if not manifest:
        return ["- 当前手工报告未提供统一输入清单。"]
    rows = [
        f"- 源码根：`{escape(str(manifest['root']))}`；快照：`{escape(str(manifest['snapshot']))}`。",
        f"- 实际受支持源码：{len(manifest['source_paths'])}；语法候选：{len(manifest['syntax_candidate_paths'])}；完整语言语义未覆盖：{len(manifest['unsupported_paths'])}。",
        "- 下列为完整已枚举输入；排除子树和独立仓库只记录边界，未读取内容明确为 NOT_CAPTURED。",
        "| 文件 / 边界 | 语言 | 唯一角色 | 纳入 / 排除与角色证据 | 内容身份 |",
        "|---|---|---|---|---|",
    ]
    for path, item in manifest["files"].items():
        reason = "; ".join(
            [
                item["selection_reason"],
                item["role_reason"],
                *item["excluded_by"],
            ]
        )
        identity = item["sha256"] or item["git_object"] or "NOT_CAPTURED"
        rows.append(
            f"| `{escape(path)}` | `{escape(item['language'])}` | `{item['role']}` | "
            f"{escape(reason)} | `{identity}` |"
        )
    return rows


def _finding_rows(findings: list[Finding], domain: str) -> list[str]:
    """公开同一份扫描事实中的完整发现；保留领域分账与未知理由。"""
    counts = Counter(item.severity for item in findings)
    rows = [
        f"- {domain}发现："
        + "；".join(
            f"{level}={counts[level]}"
            for level in ("critical", "error", "warning", "info")
        ),
        "",
        "| Severity / Confidence | Rule | Source | Path | Symbol | Message | Suggestion | Evidence |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for finding in findings:
        values = (
            f"{finding.severity} / {finding.confidence}",
            finding.code,
            finding.source,
            f"{finding.path}:{finding.line}:{finding.column}",
            finding.symbol,
            finding.message,
            finding.suggestion,
            json.dumps(finding.evidence, ensure_ascii=False, sort_keys=True),
        )
        rows.append("| " + " | ".join(escape(value) for value in values) + " |")
    if not findings:
        rows.append(f"| — | — | — | — | — | 无{domain}质量发现 | — | — |")
    return rows


def _absolute_blocker_rows(report: ScanReport) -> list[str]:
    """渲染当前树绝对阻断，避免 compact report 只显示 Delta 而隐藏 REJECT 原因。"""
    rows = ["| Rule | Path | Symbol | Evidence path |", "|---|---|---|---|"]
    blocker_findings = [
        item for item in report.findings if is_absolute_blocker_finding(item, report)
    ]
    blocker_findings.extend(
        item
        for item in report.test_findings
        if is_absolute_blocker_finding(item, report, test_finding=True)
    )
    for finding in sorted(
        blocker_findings,
        key=lambda item: (item.code, item.path, item.line, item.symbol),
    ):
        relation_path = (
            finding.evidence["chain"]
            if finding.code == "QG168" and "chain" in finding.evidence
            else ()
        )
        if relation_path:
            path_text = " → ".join(str(item) for item in relation_path)
        elif (
            "profile_rule_level" in finding.evidence
            and finding.evidence["profile_rule_level"] == "blocker"
        ):
            path_text = "profile-rule=BLOCKER"
        else:
            path_text = "—"
        rows.append(
            f"| `{finding.code}` | `{escape(finding.path)}:{finding.line}` | `{escape(finding.symbol)}` | {escape(path_text)} |"
        )
    if len(rows) == _TABLE_HEADER_ROWS:
        rows.append("| — | 无当前绝对阻断 | — | — |")
    return rows


def _relation_rows(report: ScanReport) -> list[str]:
    """渲染 affected-tests、接口 blast radius 和可达性保留摘要。"""
    graph = report.relation_graph
    rows = ["| Relation fact | Subject | Evidence |", "|---|---|---|"]
    if not graph:
        rows.append("| — | 无 Git 关系图 | — |")
        return rows
    current = graph["current"]
    rows.append(
        "| graph | repository | "
        f"nodes={current['nodes']}, edges={current['edges']}, calls={current['calls']}, imports={current['imports']} |"
    )
    affected = graph["affected_tests"]
    affected_text = (
        ", ".join(f"`{escape(str(item))}`" for item in affected) if affected else "—"
    )
    rows.append(
        f"| affected-tests | changed production | count={graph['affected_test_count']}; {affected_text} |"
    )
    for item in graph["preserved_reachability"]:
        path = " → ".join(str(part) for part in item["path"])
        rows.append(
            f"| reachability-preserved | `{escape(str(item['source']))}` | {escape(path)} |"
        )
    for item in graph["interface_impacts"]:
        rows.append(
            f"| interface-impact | `{escape(str(item['path']))}:{escape(str(item['symbol']))}` | "
            f"static_direct={item['direct_caller_count']}, static_transitive={item['transitive_dependent_count']}, static_test_files={item['affected_test_file_count']}; "
            f"callers={escape(', '.join(item['direct_callers'])) or '未静态解析'} |"
        )
    for item in graph["suppressed_direct_edge_findings"]:
        path = " → ".join(str(part) for part in item["replacement_path"])
        rows.append(
            f"| direct-edge-false-positive-suppressed | `{escape(str(item['symbol']))}` | {escape(path)} |"
        )
    return rows


def _relation_resolution_rows(report: ScanReport) -> list[str]:
    """渲染旧版不确定、现由关系路径证明的 resolution gain。"""
    rows = [
        "| Resolution | Subject | Evidence |",
        "|---|---|---|",
    ]
    graph = report.relation_graph
    if not graph:
        rows.append("| — | 无 Git 关系图 | — |")
        return rows
    for item in graph["preserved_reachability"]:
        path = " → ".join(str(part) for part in item["path"])
        rows.append(
            f"| direct-edge-preserved | `{escape(str(item['source']))}` | {escape(path)} |"
        )
    for item in graph["suppressed_direct_edge_findings"]:
        path = " → ".join(str(part) for part in item["replacement_path"])
        rows.append(
            f"| legacy-false-positive-resolved | `{escape(str(item['symbol']))}` | {escape(path)} |"
        )
    if len(rows) == _TABLE_HEADER_ROWS:
        rows.append("| — | 本轮无可由关系图进一步确定的旧歧义 | — |")
    return rows


def _behavior_family_rows(report: ScanReport) -> list[str]:
    """Group existing official findings; do not generate extra defects."""
    rows = [
        "| 行为族 | QG Finding | 确定契约证据 | 条件性风险 | 证据不足 | 唯一位置 | 源码样本 |",
        "|---|---:|---:|---:|---:|---:|---|",
    ]
    for family, total, proven, conditional, unknown, distinct, samples in family_rows(
        report.findings
    ):
        rows.append(
            f"| {escape(family)} | {total} | {proven} | {conditional} | "
            f"{unknown} | {distinct} | {escape(samples)} |"
        )
    return rows


def _source_bound_witness_rows(report: ScanReport) -> list[str]:
    """Print the actual emitted source-bound QG evidence, excluding Graph-only facts."""
    rows = [
        "| Rule | Path | Source-bound QG evidence | Capability / limit |",
        "|---|---|---|---|",
    ]
    for finding in sorted(
        (
            item
            for item in report.findings
            if item.code
            in {"QG209", "QG210", "QG211", "QG213", "QG214", "QG215", "QG216"}
        ),
        key=lambda item: (item.code, item.path, item.line, item.column),
    ):
        evidence = dict(finding.evidence)
        capability = str(evidence.pop("capability", "OPEN_WORLD"))
        state = str(evidence.pop("status", "REVIEW_NOT_CONFIRMED"))
        witness = json.dumps(evidence, ensure_ascii=False, sort_keys=True)
        rows.append(
            f"| {finding.code} | `{escape(finding.path)}:{finding.line}` | "
            f"`{escape(witness)}` | `{escape(capability)}` / `{escape(state)}` |"
        )
    if len(rows) == _TABLE_HEADER_ROWS:
        rows.append("| — | — | 无新编号正式 QG Finding；Graph UNKNOWN 不计入 | — |")
    return rows


def _append_static_and_additions(
    lines: list[str], report: ScanReport, existing: str | None, facts: ReportFacts
) -> None:
    """追加静态门禁与新增接口必要性审判。"""
    counts = production_severities(report)
    baseline_summary = report.baseline.summary if report.baseline is not None else None
    static_rows = ["| Severity | Baseline | Current | Delta |", "|---|---:|---:|---:|"]
    for severity in ("critical", "error", "warning", "info"):
        before = (
            int(baseline_summary[severity]) if baseline_summary is not None else None
        )
        delta = f"{counts[severity] - before:+d}" if before is not None else "N/A"
        static_rows.append(
            f"| {severity.upper()} | {before if before is not None else 'N/A'} | {counts[severity]} | {delta} |"
        )
    delta_rows = ["| ID | Rule | Severity | Path | Symbol |", "|---|---|---|---|---|"]
    delta_rows.extend(
        f"| {delta.item_id} | `{delta.finding.code}` | `{delta.finding.severity.upper()}` | `{escape(delta.finding.path)}:{delta.finding.line}` | `{escape(delta.finding.symbol)}` |"
        for delta in facts.quality_deltas
    )
    if len(delta_rows) == _TABLE_HEADER_ROWS:
        delta_rows.append("| — | — | — | 无普通 C/E/W 增量 | — |")
    native_rows = [
        "| Kind | Source | Native command | Provider evidence |",
        "|---|---|---|---|",
    ]
    for field, capability in (
        ("cpp_native_unavailable_paths", "NATIVE_CPP_SYNTAX_NOT_MEASURED"),
        ("cpp_missing_build_paths", "MISSING_AUTHORITATIVE_CPP_TU_CONTRACT"),
    ):
        paths = report.multilang_summary.get(field, ())
        if paths:
            native_rows.append(
                f"| Coverage | `{escape(paths[0])}` | — | `{capability}` "
                f"{len(paths)} translation units, `NOT_MEASURED`, "
                f"sample={escape(', '.join(paths[:3]))} |"
            )
    for failure in report.multilang_summary.get("cpp_native_failures", ()):
        command = failure["command"]
        native_rows.append(
            f"| Compiler FAIL (not a QG Finding) | `{escape(str(failure['path']))}` | "
            f"`{escape(' '.join(str(arg) for arg in command)[:500])}` | "
            f"exit={failure['returncode']}; "
            f"`{escape(str(failure['stderr'])[:600])}` |"
        )
    for label, preparation in (
        ("目标快照", report.multilang_summary.get("cpp_build_preparation")),
        ("比较基线", report.multilang_summary.get("cpp_baseline_build_preparation")),
    ):
        if preparation is None:
            continue
        details = [str(preparation["status"])]
        for key in (
            "generator",
            "translation_units",
            "database_sha256",
            "reason",
            "returncode",
        ):
            if key in preparation:
                details.append(f"{key}={preparation[key]}")
        if "diagnostic" in preparation:
            details.append(str(preparation["diagnostic"]).replace("\r", "")[-1200:])
        native_rows.append(
            f"| CMake {label} | — | — | `{escape('; '.join(details))}` |"
        )
    if len(native_rows) == _TABLE_HEADER_ROWS:
        native_rows.append("| — | — | — | 没有原生编译失败或覆盖缺口记录 |")
    lines.extend(
        [
            "## 3. 静态质量门禁",
            "",
            *_auto("static_gate", static_rows),
            "",
            *_auto("quality_deltas", delta_rows),
            "",
            "### 生产发现明细（保持原严重级别与置信度）",
            "",
            *_auto("production_findings", _finding_rows(report.findings, "生产")),
            "",
            *_auto("current_absolute_blockers", _absolute_blocker_rows(report)),
            "",
            "### C/C++ 原生编译事实（仅来自 RQG 正式扫描）",
            "",
            *_auto("native_cpp_diagnostics", native_rows),
            "",
            "### 跨语言可复用行为族（仅对 Skill 已输出的 QG 分组）",
            "",
            "分组仅统计已输出的 Core QG，不推测私有 Profile 的规则含义；这是证据分层而非已训练的缺陷分类器。确定契约证据 ≠ 生产事故；条件性风险及证据不足不得计作 BUG。唯一位置不是去重后的 BUG 数。",
            "",
            *_auto("behavior_families", _behavior_family_rows(report)),
            "",
            "### 源码绑定规则见证（不是新增 BUG 数）",
            "",
            "仅列 Skill 自身正式生成的 QG209/QG210/QG211/QG213/QG214/QG215/QG216；确定的 Schema 违约和条件性风险分账，条件性风险不得升级为已证实生产故障；旧 QG 单独计数，不与这些见证叠加当成独立 BUG。",
            "",
            *_auto("source_bound_witnesses", _source_bound_witness_rows(report)),
            "",
            *_auto("relation_impact", _relation_rows(report)),
            "",
            "### RelationGraph 增量审计分账",
            "",
            "Legacy finding 继续由原 QG 规则与版本回放负责；以下只列 Graph 带来的确定性提升与新增召回，不用新增项掩盖旧 finding 消失。",
            "",
            *_auto("relation_resolution_gain", _relation_resolution_rows(report)),
            "",
            *_auto(
                "relation_new_recall",
                [
                    "| Rule | Kind | Path | Evidence |",
                    "|---|---|---|---|",
                    "| — | — | 本轮无已认证的新关系规则召回候选 | — |",
                ],
            ),
            "",
        ]
    )
    add_auto = ["| ADD | Kind | Symbol | Path |", "|---|---|---|---|"]
    add_auto.extend(
        f"| {item.item_id} | `{item.change.kind}` | `{escape(item.change.symbol)}` | `{escape(item.change.path)}` |"
        for item in facts.additions
    )
    if len(add_auto) == _TABLE_HEADER_ROWS:
        add_auto.append("| — | — | 无生产新增接口 | — |")
    lines.extend(["## 4. 新增与接口必要性审判", "", *_auto("additions", add_auto), ""])
    lines.extend(
        [
            "> `复用检索` 必须引用 doc-search ledger/Top10 与真实源码；`所有权` 覆盖 HEAD/父类/MRO/兄弟类/公共协作者；`必要性` 包含删除/内联/合并/复用减法结论。",
            "",
            "| ADD | Symbol | 复用检索 | 所有权 | 必要性/减法 | 源码/调用方证据 | 状态 |",
            "|---|---|---|---|---|---|---|",
        ]
    )
    previous = _existing_add_rows(existing)
    for item in facts.additions:
        row = previous.get(
            item.item_id, ("PENDING", "PENDING", "PENDING", "PENDING", "PENDING")
        )
        lines.append(
            f"| {item.item_id} | `{escape(item.change.symbol)}` | {row[0]} | {row[1]} | {row[2]} | {row[3]} | {row[4]} |"
        )
    if not facts.additions:
        lines.append(
            "| — | 无生产新增接口 | NOT_APPLICABLE | NOT_APPLICABLE | NOT_APPLICABLE | NOT_APPLICABLE | JUSTIFIED |"
        )
    lines.append("")


def _append_debt_accountability(
    lines: list[str], existing: str | None, facts: ReportFacts
) -> None:
    """Render debt responsibility while keeping untouched history machine-authored only."""
    touched = tuple(item for item in facts.historical_debt if item.scope == "TOUCHED")
    untouched = tuple(
        item for item in facts.historical_debt if item.scope == "UNTOUCHED"
    )
    selected = tuple(
        item for item in facts.historical_debt if item.scope == "SELECTED_SCOPE"
    )
    cleanup_required = facts.historical_debt if facts.debt_mode == "cleanup" else ()
    summary = [
        f"- 债务模式：`{facts.debt_mode}`",
        f"- Git 基线可用：{'YES' if facts.revision else 'NO'}",
        f"- 基线普通存量债务：{facts.legacy_debt_total}",
        f"- 当前普通 C/E/W 总数：{facts.current_ordinary_debt_total}",
        f"- 新增/恶化普通债务：{len(facts.quality_deltas)}",
        f"- 已删除/降级存量债务：{facts.legacy_debt_reduced}",
        f"- touched historical remaining：{len(touched)}",
        f"- untouched historical remaining：{len(untouched)}",
        f"- no-baseline selected-scope remaining：{len(selected)}",
        f"- cleanup-required remaining：{len(cleanup_required)}",
    ]
    lines.extend(["### 存量债务责任", "", *_auto("debt_summary", summary), ""])

    touched_rows = [
        "| DEBT | Rule | Severity | Location | Message |",
        "|---|---|---|---|---|",
    ]
    manual_items = touched if facts.debt_mode == "progressive" else ()
    touched_rows.extend(
        f"| {item.item_id} | `{item.finding.code}` | `{item.finding.severity.upper()}` | "
        f"`{escape(item.finding.path)}:{item.finding.line}` | {escape(item.finding.message)} |"
        for item in manual_items
    )
    if len(touched_rows) == _TABLE_HEADER_ROWS:
        touched_rows.append(
            "| — | — | — | — | 无需人工延期的 touched historical debt |"
        )
    lines.extend([*_auto("touched_historical_debt", touched_rows), ""])

    previous = _existing_debt_rows(existing)
    lines.extend(
        [
            "> Progressive 模式下，仍存在于 diff 文件中的历史普通 C/E/W 必须逐项说明为什么本轮不能安全消除；"
            "已经修复的 finding 会自然从 DEBT 表消失。仅写‘历史债务/超出范围’不是充分理由。",
            "",
            "| DEBT | Decision | Concrete reason | Scope impact | Closure condition |",
            "|---|---|---|---|---|",
        ]
    )
    for item in manual_items:
        row = previous.get(item.item_id, ("PENDING", "PENDING", "PENDING", "PENDING"))
        lines.append(f"| {item.item_id} | {row[0]} | {row[1]} | {row[2]} | {row[3]} |")
    if not manual_items:
        lines.append(
            "| — | NOT_APPLICABLE | NOT_APPLICABLE | NOT_APPLICABLE | NOT_APPLICABLE |"
        )
    lines.append("")

    inventory = [
        "| Rule | Severity | Location | Message |",
        "|---|---|---|---|",
    ]
    inventory_items = (
        (*untouched, *selected) if facts.debt_mode == "progressive" else ()
    )
    inventory.extend(
        f"| `{item.finding.code}` | `{item.finding.severity.upper()}` | "
        f"`{escape(item.finding.path)}:{item.finding.line}` | {escape(item.finding.message)} |"
        for item in inventory_items
    )
    if len(inventory) == _TABLE_HEADER_ROWS:
        inventory.append("| — | — | — | 无非责任范围存量债务 |")
    lines.extend(
        [
            "### 非 diff 存量债务 inventory",
            "",
            *_auto("untouched_historical_debt", inventory),
            "",
        ]
    )

    if cleanup_required:
        cleanup_rows = [
            "| DEBT | Rule | Severity | Location | Message |",
            "|---|---|---|---|---|",
            *(
                f"| {item.item_id} | `{item.finding.code}` | `{item.finding.severity.upper()}` | "
                f"`{escape(item.finding.path)}:{item.finding.line}` | {escape(item.finding.message)} |"
                for item in cleanup_required
            ),
        ]
        lines.extend(
            [
                "### Cleanup 阻断债务",
                "",
                *_auto("cleanup_required_debt", cleanup_rows),
                "",
                "> cleanup 模式不接受普通质量债务延期；无 Git 源码快照默认不进入 cleanup。",
                "",
            ]
        )


def _test_case_purposes(report: ScanReport, revision: str):
    """No obligations without a Git comparison; staged reads the Git index."""
    if report.baseline is None:
        return ()
    staged = "staged" in report.comparison_mode.lower()
    return changed_case_purposes(report.root, revision, staged=staged)


def _case_purpose_issues(text: str, purposes) -> list[str]:
    """Missing/YES/foreign answers reject; NO is an accountable declaration."""
    active = [item for item in purposes if item.kind != "REMOVED"]
    expected = {item.item_id for item in active}
    matches = list(_CASE_PURPOSE_ROW.finditer(text))
    rows = {match.group("id"): match.group("answer") for match in matches}
    issues = []
    if len(matches) != len(rows) or set(rows) != expected:
        issues.append(
            "TestCase 目的审计条目缺失、重复或指纹已失效，须重新 audit 并逐项回答。"
        )
    for item in active:
        response = rows.get(item.item_id)
        if response == "YES":
            issues.append(
                f"{item.item_id} 确认维护已删除功能的不存在状态：删除该 Case 后重新审计。"
            )
        elif response != "NO":
            issues.append(f"{item.item_id} 缺少明确 NO 回答：verify REJECT。")
    return issues


def _case_change_issues(text: str, purposes) -> list[str]:
    """Require independently authored change references for old Case mutations."""
    required = {item.item_id for item in purposes if item.kind != "ADDED"}
    rows = list(_CASE_CHANGE_ROW.finditer(text))
    observed = {row.group("id") for row in rows}
    issues = []
    if observed != required or len(rows) != len(observed):
        issues.append("旧 TestCase 修改/删除合同登记缺失、重复或过期，须重新 audit。")
    for row in rows:
        item_id = row.group("id")
        reference = row.group("change").strip()
        reason = row.group("reason").strip()
        evidence = row.group("evidence").strip()
        if not _CHANGE_REFERENCE.fullmatch(reference):
            issues.append(f"{item_id} 必须引用独立 CHANGE-* 合同变更 ID。")
        if (
            _has_placeholder(reason)
            or _has_placeholder(evidence)
            or not reason
            or not evidence
        ):
            issues.append(f"{item_id} 缺少独立合同变更的理由或可核查证据。")
    return issues


def _append_case_purpose(
    lines: list[str], report: ScanReport, revision: str, existing: str | None
) -> None:
    """Generate one independently bound YES/NO declaration per changed Case."""
    purposes = _test_case_purposes(report, revision)
    if not purposes:
        return
    active = [item for item in purposes if item.kind != "REMOVED"]
    changed = [item for item in purposes if item.kind != "ADDED"]
    lines.extend(
        [
            "### 新增、修改及删除 TestCase 的独立合同审查",
            "",
            "该 Case 是否为了确保某个已经删除的功能、规则或内部实现继续保持不存在而编写或保留？YES 必须删除；NO 仅表示本项通过。",
            "",
            *_auto(
                "changed_case_purpose_scope",
                [
                    "| Case | File | Concrete type | Change | AST SHA256 |",
                    "|---|---|---|---|---|",
                    *(
                        f"| {item.item_id} | `{escape(item.path)}` | `{escape(item.case_name)}` | {item.kind} | `{item.source_sha256}` |"
                        for item in purposes
                    ),
                ],
            ),
            "",
            "| Case | Answer (YES/NO) |",
            "|---|---|",
        ]
    )
    previous = {
        m.group("id"): m.group("answer")
        for m in _CASE_PURPOSE_ROW.finditer(existing or "")
    }
    for item in active:
        lines.append(f"| {item.item_id} | {previous.get(item.item_id, 'PENDING')} |")
    lines.append("")
    if changed:
        lines.extend(
            [
                "已存在的 Case 被修改或删除，必须引用独立、可审查的合同变更登记。CHANGE-* 不能以 Case 指纹替代；同一需求变更可关联多个 Case。",
                "",
                "| Case | Independent change ID | Reason | Evidence |",
                "|---|---|---|---|",
            ]
        )
        previous_changes = {
            match.group("id"): (
                match.group("change"),
                match.group("reason"),
                match.group("evidence"),
            )
            for match in _CASE_CHANGE_ROW.finditer(existing or "")
        }
        for item in changed:
            reference, reason, evidence = previous_changes.get(
                item.item_id, ("PENDING", "PENDING", "PENDING")
            )
            lines.append(f"| {item.item_id} | {reference} | {reason} | {evidence} |")
        lines.append("")


def _append_semantic_and_questions(
    lines: list[str],
    report: ScanReport,
    revision: str,
    existing: str | None,
    manual: dict[str, str],
    facts: ReportFacts,
    items: tuple[SemanticItem, ...],
) -> None:
    """Append semantic deltas, debt responsibility, test changes and architecture questions."""
    due_items = [item for item in items if item.due]
    delta_items = [item for item in due_items if item.delta]
    delta_rows = [
        "| SEM | Rule | Severity | Kind | Question | Location | Relation | Message |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for item in due_items:
        finding = item.finding
        message = finding.message
        if is_unresolved_quality_candidate(finding):
            message += " 未决义务：" + str(finding.evidence["unproven_obligation"])
        relation = (
            ", ".join(
                f"{label}={finding.evidence[key]}"
                for key, label in (
                    ("relation_direct_caller_count", "callers"),
                    ("relation_callee_count", "callees"),
                    ("relation_affected_test_count", "affected_tests"),
                )
                if key in finding.evidence
            )
            or "—"
        )
        delta_rows.append(
            f"| {item.item_id} | `{finding.code}` | `{finding.severity.upper()}` | `{finding.evidence['semantic_review_kind']}` | "
            f"`{finding.evidence['semantic_review_question']}` | `{escape(finding.path)}:{finding.line}` | "
            f"{escape(relation)} | {escape(message)} |"
        )
    if len(delta_rows) == _TABLE_HEADER_ROWS:
        delta_rows.append("| — | — | — | — | — | — | — | 无本轮相关语义候选 |")
    summary = [
        f"- 本轮语义责任项：{len(due_items)}",
        f"- 本轮 Delta：{len(delta_items) if report.baseline is not None else 'N/A'}",
        f"- 触及文件的历史语义项：{sum(item.touched_historical for item in due_items)}",
        "- 未触及的历史语义项不在本轮审计账本中展示，也不要求填写；普通 C/E/W 存量责任由 DEBT 账本单独管理。",
    ]
    lines.extend(
        [
            "## 5. 语义审计账本",
            "",
            *_auto("semantic_delta", delta_rows),
            "",
            *_auto("semantic_summary", summary),
            "",
            "> Release/version identity 候选不得按 token 形态直接定罪。先判断 identity owner 与用途：依赖、外部 API、协议、schema、数据迁移/兼容、内容寻址/完整性和密码学测试向量可以 JUSTIFIED；只有证据证明项目自身 release/tag/SHA 正在决定当前实现行为、测试真值或长期 fixture 身份时才 BLOCKING。",
            "",
        ]
    )

    _append_debt_accountability(lines, existing, facts)

    lines.extend(
        [
            "| SEM | Verdict | Reason | Action | Evidence |",
            "|---|---|---|---|---|",
        ]
    )
    previous_sem = _existing_sem_rows(existing)
    for item in due_items:
        row = previous_sem.get(
            item.item_id, ("PENDING", "PENDING", "PENDING", "PENDING")
        )
        lines.append(f"| {item.item_id} | {row[0]} | {row[1]} | {row[2]} | {row[3]} |")
    if not due_items:
        lines.append(
            "| — | JUSTIFIED | NOT_APPLICABLE | NOT_APPLICABLE | NOT_APPLICABLE |"
        )
    _append_case_purpose(lines, report, revision, existing)
    lines.extend(["", "## 6. 十一项架构拷问", ""])
    previous_questions = _existing_questions(existing)
    for index, title in enumerate(QUESTION_TITLES, 1):
        status, evidence, conclusion = previous_questions.get(
            f"Q{index}", ("PENDING", "PENDING", "PENDING")
        )
        lines.extend(
            [
                f"### {title}",
                "",
                f"- 状态：{status}",
                f"- 证据：{evidence}",
                f"- 结论：{conclusion}",
                "",
            ]
        )


def _append_reduction_and_final(
    lines: list[str],
    report: ScanReport,
    manual: dict[str, str],
    facts: ReportFacts,
    items: tuple[SemanticItem, ...],
) -> None:
    """追加 Reduction Pass 与只读最终门禁说明。"""
    counts = production_severities(report)
    delta_count = sum(item.delta for item in items)
    reduction = [
        f"- 当前 Warning：{counts['warning']}",
        f"- 当前语义 Delta：{delta_count if report.baseline is not None else 'N/A'}",
        f"- 当前新增接口：{len(facts.additions)}",
        f"- 存量三档债务已减少：{facts.legacy_debt_reduced}",
        f"- touched historical remaining：{sum(item.scope == 'TOUCHED' for item in facts.historical_debt)}",
        f"- untouched historical remaining：{sum(item.scope == 'UNTOUCHED' for item in facts.historical_debt)}",
    ]
    lines.extend(["## 7. Reduction Pass", "", *_auto("reduction_facts", reduction), ""])
    lines.extend(
        [
            f"- 检查范围：{manual['检查范围']}",
            f"- 可继续削减项：{manual['可继续削减项']}",
            f"- 已执行减法：{manual['已执行减法']}",
            f"- 保留项证据：{manual['保留项证据']}",
            f"- Reduction结论：{manual['Reduction结论']}",
            "",
            "## 8. 最终门禁",
            "",
            *_auto(
                "final_gate",
                [
                    "- 报告状态：`PENDING_VERIFY`",
                    "- 最终 ACCEPT / REVIEW_REQUIRED / REJECT 只能由 `verify` 基于最新源码重新计算。",
                    "- `verify` 只读，不补报告、不修改代码、不把 BLOCKING 自动改成 JUSTIFIED。",
                ],
            ),
            "",
        ]
    )


def _append_commit(
    lines: list[str],
    report: ScanReport,
    revision: str,
    existing: str | None,
    facts: ReportFacts,
    items: tuple[SemanticItem, ...],
) -> None:
    """追加必须概括整个 patch 的可执行提交命令。"""
    if not report.git_repository:
        lines.extend(
            [
                "## 9. 提交 Commit",
                "",
                *_auto("commit_scope", ["- Git diff：N/A", "- Commit：N/A"]),
                "",
            ]
        )
        return
    full_patch_files = (
        *facts.changed_files,
        *facts.test_changed_files,
        *facts.artifact_changed_files,
    )
    added = sum(item.added for item in full_patch_files)
    removed = sum(item.removed for item in full_patch_files)
    semantic_delta = sum(item.delta for item in items)
    current_digest = _report_digest(report, facts, items)
    command = _PENDING_COMMIT_COMMAND
    if existing:
        metadata = front_matter(existing)
        matches = list(_COMMIT_BLOCK.finditer(existing))
        if metadata.get("change_digest") == current_digest and len(matches) == 1:
            command = matches[0].group("command").rstrip("\n")
    scope = [
        f"- 完整 patch：`{revision} → {report.comparison_target}`",
        f"- 文件变化：{len(full_patch_files)} 个（+{added} / -{removed}）",
        f"- 生产定义接口：新增 {facts.interface_added_definitions} / 删除 {facts.interface_removed_definitions} / 净变化 {facts.interface_definition_net}",
        f"- 普通 C/E/W Delta：{len(facts.quality_deltas)}",
        f"- 语义 Delta：{semantic_delta}",
    ]
    lines.extend(
        [
            "## 9. 提交 Commit",
            "",
            *_auto("commit_scope", scope),
            "",
            "> 下方命令必须概括上述整个 patch，不得只描述某个文件、单条 finding 或最后一次局部修复；主题与摘要应反映最终 Reduction Pass 后的整体交付。",
            "",
            "```bash",
            *command.splitlines(),
            "```",
            "",
        ]
    )


def _review_binding(digest: str, item_id: str) -> str:
    """为当前快照的单项裁决生成可核验的证据身份。"""
    return "RQG-EVIDENCE-" + hashlib.sha256(f"{digest}:{item_id}".encode()).hexdigest()


def _review_evidence_rows(
    report: ScanReport, facts: ReportFacts, items: tuple[SemanticItem, ...], digest: str
) -> list[str]:
    """披露 ADD 与 SEM 的完整机器证据及逐项快照绑定，不执行额外查询。"""
    rows = ["| Item | Current evidence | Evidence binding |", "|---|---|---|"]
    impacts = {
        (row["path"], row["kind"], row["symbol"]): row
        for row in report.relation_graph.get("interface_impacts", ())
        if row["change"] == "added"
    }
    for item in facts.additions:
        change = item.change
        evidence = json.dumps(
            {
                "interface": change.to_dict(),
                "static_impact": impacts.get((change.path, change.kind, change.symbol)),
                "dynamic_or_external_callers": "UNKNOWN",
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        rows.append(
            f"| {item.item_id} | {escape(evidence)} | `{_review_binding(digest, item.item_id)}` |"
        )
    for item in items:
        if item.due:
            evidence = json.dumps(
                item.finding.to_dict(), ensure_ascii=False, sort_keys=True
            )
            rows.append(
                f"| {item.item_id} | {escape(evidence)} | `{_review_binding(digest, item.item_id)}` |"
            )
    return (
        rows
        if len(rows) > _TABLE_HEADER_ROWS
        else [*rows, "| — | 无本轮绑定义务 | — |"]
    )


def _render_compact_report(
    report: ScanReport,
    revision: str,
    existing: str | None,
    facts: ReportFacts,
    items: tuple[SemanticItem, ...],
) -> str:
    """使用同一份不可变事实快照渲染报告。"""
    digest = _report_digest(report, facts, items)
    if existing and front_matter(existing).get("change_digest") != digest:
        existing = None
    manual = _manual_values(existing)
    lines = [
        "---",
        f"report_schema: {REPORT_SCHEMA}",
        f"baseline_revision: {revision or 'N/A'}",
        f"change_digest: {digest}",
        f"tool_status: {code_status(report)}",
        "final_status: PENDING_VERIFY",
        "---",
        "",
        REPORT_TITLE,
        "",
    ]
    _append_metadata_and_changes(lines, report, revision, manual, facts)
    _append_static_and_additions(lines, report, existing, facts)
    lines.extend(
        [
            "### 当前证据与裁决绑定",
            "",
            "在 ADD/SEM 的证据栏引用对应的完整 RQG-EVIDENCE 标识，并说明真实源码及调用关系。标识只证明所引用的机器证据版本，不证明自然语言裁决正确。静态调用方为已解析样本，动态、外部及未解析入口仍为 UNKNOWN；零条静态边不证明无真实消费者。",
            "",
            *_auto(
                "review_evidence", _review_evidence_rows(report, facts, items, digest)
            ),
            "",
        ]
    )
    _append_semantic_and_questions(
        lines, report, revision, existing, manual, facts, items
    )
    _append_reduction_and_final(lines, report, manual, facts, items)
    _append_commit(lines, report, revision, existing, facts, items)
    return "\n".join(lines)


def render_compact_report(
    report: ScanReport,
    revision: str,
    existing: str | None = None,
    debt_mode: str = "progressive",
    audit_mode: str = "normal",
) -> str:
    """
    生成固定九段紧凑报告，并保留仍存在对象的人工裁决与有效 commit。

    Args:
        report: 当前完整生产扫描报告。
        revision: 绑定报告的 Git baseline revision。
        existing: 可选旧报告，用于保留仍有效的人工字段。
        debt_mode: 存量债务责任策略。
        audit_mode: 显式请求的审计模式；默认 normal。

    Returns:
        固定九段 schema 的 Markdown 审计报告。
    """
    facts = build_report_facts(report, revision, debt_mode=debt_mode)
    items = _semantic_items(report, facts)
    rendered = _render_compact_report(report, revision, existing, facts, items)
    label = {
        "normal": "正常模式",
        "ignore-diff": "忽略diff模式",
        "cleanup": "强制清零模式",
    }[audit_mode]
    return rendered.replace(
        "final_status: PENDING_VERIFY",
        f"audit_mode: {audit_mode} # {label}\nfinal_status: PENDING_VERIFY",
        1,
    )


def reuse_semantic_review(previous: str, current: str) -> str:
    """按完整发现证据复用旧报告中的人工说明，跨快照保留待复核状态。

    Args:
        previous: 项目本地的上一次报告。
        current: 本轮重新生成的报告。
    Returns:
        仅补入人工列的报告。旧快照的证据绑定和放行结论不会转移。
    """
    old = front_matter(previous)
    new = front_matter(current)
    digest = old.get("change_digest", "")
    if (
        not digest
        or digest == new["change_digest"]
        or old.get("report_schema") != REPORT_SCHEMA
        or old.get("audit_mode") != new["audit_mode"]
    ):
        return current
    before = {m["name"]: m["body"] for m in AUTO_BLOCK.finditer(previous)}
    after = {m["name"]: m["body"] for m in AUTO_BLOCK.finditer(current)}

    def context(blocks: dict[str, str]) -> list[str]:
        """提取项目及策略标识，允许发现数量变化。

        Args:
            blocks: 报告的自动事实区块。
        Returns:
            项目路径、快照类型、策略来源及接口审批要求。
        """
        return [
            line
            for section in ("metadata", "source_inputs")
            for line in blocks.get(section, "").splitlines()
            if line.startswith(("- Profile", "- 接口新增审批", "- 源码根"))
        ]

    if not context(before) or context(before) != context(after):
        return current
    evidence = {
        line.rpartition(" | `")[0]
        for line in before.get("review_evidence", "").splitlines()
    }
    comparable = {
        line.split(" | ", 1)[0][2:]
        for line in after["review_evidence"].splitlines()
        if line.startswith("| SEM-") and line.rpartition(" | `")[0] in evidence
    }
    answers = _existing_sem_rows(previous)

    def restore(row: re.Match[str]) -> str:
        """恢复有旧证据绑定的说明，保留当前待复核状态。

        Args:
            row: 当前语义裁决表中的一行匹配结果。
        Returns:
            预填旧说明的待审行，证据不匹配时保留原行。
        """
        key = row["id"]
        if key not in comparable or key not in answers or row["verdict"] != "PENDING":
            return row[0]
        verdict, reason, action, proof = answers[key]
        token = _review_binding(digest, key)
        if verdict not in VALID_SEMANTIC_VERDICTS or token not in proof.split():
            return row[0]
        proof = proof.replace(token, "").strip()
        return f"| {key} | PENDING | 上次 {verdict}，待复核：{reason} | {action} | {proof} |"

    return _SEM_ROW.sub(restore, current)


def _has_placeholder(value: str) -> bool:
    """判断模型字段是否仍是占位或空话，避免误伤合法标识符与说明文本。"""
    normalized = value.strip()
    if not normalized:
        return True
    if re.search(
        r"(?<![A-Za-z0-9_])(?:PENDING(?:_VERIFY)?|TODO|TBD)(?![A-Za-z0-9_])",
        normalized,
    ):
        return True
    return any(
        marker in normalized
        for marker in PLACEHOLDERS
        if marker not in {"PENDING", "TODO", "TBD"}
    )


def _semantic_verdict_issues(item: SemanticItem, verdict: str) -> list[str]:
    """按候选类型限制可用 verdict，避免万能 JUSTIFIED。"""
    finding = item.finding
    if verdict not in VALID_SEMANTIC_VERDICTS:
        return [f"{item.item_id} verdict 非法：{verdict}"]
    if finding.code == "QG178" and verdict != "BLOCKING":
        return [f"{item.item_id} 是未命中 Profile 精确豁免的 QG178，只能 BLOCKING。"]
    allowed = {
        "QG020": {"JUSTIFIED_NARROW_SUPPRESSION", "BLOCKING"},
        "QG128": {"JUSTIFIED_DEPENDENCY_CONTRACT", "JUSTIFIED_PROTOCOL", "BLOCKING"},
        "QG144": {"JUSTIFIED_EXPLICIT_UNION", "JUSTIFIED_PROTOCOL", "BLOCKING"},
        "QG191": {"JUSTIFIED_PROTOCOL", "BLOCKING"},
    }
    if finding.code not in allowed or verdict in allowed[finding.code]:
        return []
    return [f"{item.item_id} {finding.code} verdict 与该规则契约不匹配。"]


def _header_and_auto_issues(
    text: str,
    report: ScanReport,
    revision: str,
    facts: ReportFacts,
    items: tuple[SemanticItem, ...],
) -> list[str]:
    """返回报告身份、源码 digest 与机器事实区块问题。"""
    issues: list[str] = []
    headings = tuple(line for line in text.splitlines() if line.startswith("## "))
    if text.count(REPORT_TITLE) != 1 or headings != REQUIRED_SECTIONS:
        issues.append("审计报告必须且只能包含固定九个二级章节，并保持名称与顺序不变。")
    metadata = front_matter(text)
    expected = {
        "report_schema": REPORT_SCHEMA,
        "baseline_revision": revision or "N/A",
        "change_digest": _report_digest(report, facts, items),
        "tool_status": code_status(report),
    }
    labels = {
        "report_schema": "报告 schema 不匹配。",
        "baseline_revision": "报告 Git baseline 已过期。",
        "change_digest": "报告 change_digest 与当前代码事实不一致，必须重新 audit。",
        "tool_status": "报告静态门禁与当前源码不一致。",
    }
    for key, value in expected.items():
        if key not in metadata or metadata[key] != value:
            issues.append(labels[key])
    regenerated = _render_compact_report(report, revision, text, facts, items)
    current_matches = list(AUTO_BLOCK.finditer(text))
    current_auto = {
        match.group("name"): match.group("body") for match in current_matches
    }
    regenerated_auto = {
        match.group("name"): match.group("body")
        for match in AUTO_BLOCK.finditer(regenerated)
    }
    if len(current_matches) != len(current_auto) or current_auto != regenerated_auto:
        issues.append("机器自动事实区块被修改或已过期，必须重新 audit。")
    return issues


def _addition_issues(text: str, facts: ReportFacts, digest: str) -> list[str]:
    """返回新增接口复用、所有权、减法和证据问题。"""
    issues: list[str] = []
    rows = _existing_add_rows(text)
    matches = tuple(_ADD_ROW.finditer(text))
    expected = {item.item_id: escape(item.change.symbol) for item in facts.additions}
    if (
        set(rows) != set(expected)
        or len(matches) != len(expected)
        or any(
            match.group("symbol") != expected.get(match.group("id"))
            for match in matches
        )
    ):
        issues.append("ADD 裁决必须唯一且准确覆盖当前新增接口及符号。")
    for item in facts.additions:
        if item.item_id not in rows:
            issues.append(f"缺少 {item.item_id} 新增接口审判。")
            continue
        reuse, owner, necessity, evidence, status = rows[item.item_id]
        if _review_binding(digest, item.item_id) not in evidence.split():
            issues.append(f"{item.item_id} 缺少当前快照的证据绑定。")
        if status == "BLOCKING":
            issues.append(f"{item.item_id} 接口必要性尚未通过。")
        if status not in VALID_ADD_STATUS:
            issues.append(f"{item.item_id} 状态必须为 JUSTIFIED 或 BLOCKING。")
        values = (
            ("复用检索", reuse),
            ("所有权", owner),
            ("必要性", necessity),
            ("证据", evidence),
        )
        issues.extend(
            f"{item.item_id} {label}未完成。"
            for label, value in values
            if _has_placeholder(value)
        )
    return issues


def _semantic_issues(
    text: str,
    items: tuple[SemanticItem, ...],
    digest: str,
    report: ScanReport,
    deferred: frozenset[str],
) -> tuple[list[str], bool]:
    """验证语义义务，识别本次 Verify 提交的待审低置信度说明项。"""
    issues: list[str] = []
    rows = _existing_sem_rows(text)
    due = tuple(item for item in items if item.due)
    expected = {item.item_id for item in due}
    if set(rows) != expected or len(tuple(_SEM_ROW.finditer(text))) != len(expected):
        issues.append(
            "SEM 裁决表必须恰好覆盖本轮新增、触及文件的历史语义项或无基线当前语义项。"
        )
    issues.extend(
        f"延期项不在当前报告范围：{key}" for key in sorted(deferred - expected)
    )
    blocking = False
    for item in due:
        if item.item_id not in rows:
            issues.append(f"缺少 {item.item_id} 语义裁决。")
            continue
        verdict, reason, action, evidence = rows[item.item_id]
        if item.item_id in deferred:
            finding = item.finding
            if (
                verdict == "PENDING"
                and finding.confidence == "low"
                and finding.severity == "info"
                and not is_absolute_blocker_finding(finding, report)
            ):
                continue
            issues.append(f"{item.item_id} 不符合低置信度待审说明项的延期条件。")
        if _review_binding(digest, item.item_id) not in evidence.split():
            issues.append(f"{item.item_id} 缺少当前快照的证据绑定。")
        issues.extend(_semantic_verdict_issues(item, verdict))
        blocking = blocking or verdict == "BLOCKING"
        values = (("Reason", reason), ("Action", action), ("Evidence", evidence))
        issues.extend(
            f"{item.item_id} {label} 未完成。"
            for label, value in values
            if _has_placeholder(value)
        )
    return issues, blocking


def _debt_issues(text: str, facts: ReportFacts) -> list[str]:
    """Validate touched-history deferrals and strict cleanup responsibility."""
    rows = _existing_debt_rows(text)
    touched = tuple(item for item in facts.historical_debt if item.scope == "TOUCHED")
    expected = (
        {item.item_id for item in touched}
        if facts.debt_mode == "progressive"
        else set()
    )
    issues: list[str] = []
    if set(rows) != expected or len(rows) != len(expected):
        issues.append(
            "DEBT 延期表必须逐项且唯一覆盖全部 touched historical 普通 C/E/W。"
        )
    generic = {
        "历史债务",
        "历史问题",
        "超出范围",
        "不在本次范围",
        "out of scope",
        "historical debt",
    }
    for item_id in sorted(expected):
        row = rows.get(item_id)
        if row is None:
            continue
        decision, reason, impact, closure = row
        if decision != "DEFERRED":
            issues.append(
                f"{item_id} 仍存在于当前代码，只能标记 DEFERRED；修复后应从报告中消失。"
            )
        for label, value, minimum in (
            ("Concrete reason", reason, 16),
            ("Scope impact", impact, 16),
            ("Closure condition", closure, 12),
        ):
            normalized = value.strip()
            if _has_placeholder(normalized) or len(normalized) < minimum:
                issues.append(f"{item_id} {label} 必须给出具体、可验证的延期事实。")
        if reason.strip().lower().strip("。.!！ ") in generic:
            issues.append(f"{item_id} 不能仅用‘历史债务/超出范围’作为延期理由。")
    cleanup_required = facts.historical_debt if facts.debt_mode == "cleanup" else ()
    if cleanup_required:
        mode = "cleanup 模式"
        issues.append(
            f"{mode} 仍有 {len(cleanup_required)} 项历史普通 C/E/W；必须清零后才能通过。"
        )
    return issues


def _question_issues(
    text: str,
    facts: ReportFacts,
    items: tuple[SemanticItem, ...],
) -> tuple[list[str], bool]:
    """返回固定架构拷问问题及与语义/测试/关系事实的关联阻断状态。"""
    issues: list[str] = []
    questions = _existing_questions(text)
    blocking = False
    for index in range(1, len(QUESTION_TITLES) + 1):
        key = f"Q{index}"
        if key not in questions:
            issues.append(f"缺少 {key} 架构拷问。")
            continue
        status, evidence, conclusion = questions[key]
        if status not in VALID_QUESTION_STATUS:
            issues.append(f"{key} 状态非法：{status}")
        blocking = blocking or status == "BLOCKING"
        if _has_placeholder(evidence) or _has_placeholder(conclusion):
            issues.append(f"{key} 证据或结论未完成。")
    due_items = [item for item in items if item.due]
    rules = {item.finding.code for item in due_items}
    q6_required = any(
        "Q6" in str(item.finding.evidence["semantic_review_question"])
        for item in due_items
    )
    has_production_interface_changes = any(
        (
            facts.additions,
            facts.parameter_interface_changes,
            facts.interface_removed_definitions,
            facts.protocol_findings,
        )
    )
    q11_required = any(
        (facts.test_audits, has_production_interface_changes, facts.changed_files)
    )
    obligations = (
        (
            has_production_interface_changes,
            "Q2",
            "存在生产接口/协议变化时 Q2 不得 NOT_APPLICABLE；必须以 accepted design baseline 为默认契约，给出本轮明确需求授权与兼容性证据。",
        ),
        (bool(facts.additions), "Q3", "存在 ADD 时 Q3 不得 NOT_APPLICABLE。"),
        (q6_required, "Q6", "存在 Q6 语义候选时 Q6 不得 NOT_APPLICABLE。"),
        ("QG178" in rules, "Q10", "存在 QG178 时 Q10 不得 NOT_APPLICABLE。"),
        ("QG191" in rules, "Q3", "存在 QG191 手工协议构造时 Q3 不得 NOT_APPLICABLE。"),
        (
            q11_required,
            "Q11",
            "存在生产契约变化时 Q11 不得 NOT_APPLICABLE；必须给出以接口可观察行为为对象的独立 Oracle 和正反 Case 证据，不得以历史测试实现形状作为证明。",
        ),
    )
    for required, key, message in obligations:
        if required and key in questions and questions[key][0] == "NOT_APPLICABLE":
            issues.append(message)
    return issues, blocking


def _commit_issues(text: str, report: ScanReport) -> list[str]:
    """Validate the commit section structurally and against Profile policy."""
    if not report.git_repository:
        return []
    matches = list(_COMMIT_BLOCK.finditer(text))
    if len(matches) != 1:
        return ["QG984：提交章节必须且只能包含一条可执行的 `git commit -m` 命令。"]
    command = matches[0].group("command").rstrip("\n")
    if _has_placeholder(command):
        return [
            "QG984：提交命令仍是占位内容；必须在最终 patch 冻结后重新概括整个 patch。"
        ]
    return [
        f"QG984：{issue}"
        for issue in validate_commit_command(command, report.commit_policy)
    ]


def validate_compact_report(
    text: str,
    report: ScanReport,
    revision: str,
    debt_mode: str = "progressive",
    audit_mode: str = "normal",
    *,
    deferred_semantics: frozenset[str] = frozenset(),
) -> ReportValidation:
    """
    验证机器事实、ADD/SEM/十一问和 Reduction Pass 均与最新源码一致。

    Args:
        text: 待验证的完整 Markdown 报告。
        report: 当前最新生产扫描报告。
        revision: 当前报告必须绑定的 Git baseline revision。
        debt_mode: `progressive` 或 `cleanup` 存量债务责任策略。
        audit_mode: 显式请求的审计模式；用于识别报告身份不匹配。
        deferred_semantics: 本次 Verify 已绑定当前快照的明确审批项目。

    Returns:
        报告契约问题与语义 PASS/REVIEW_REQUIRED/REJECT 状态。
    """
    facts = build_report_facts(report, revision, debt_mode=debt_mode)
    items = _semantic_items(report, facts)
    issues = _header_and_auto_issues(text, report, revision, facts, items)
    expected_mode = (
        f"{audit_mode} # "
        + {
            "normal": "正常模式",
            "ignore-diff": "忽略diff模式",
            "cleanup": "强制清零模式",
        }[audit_mode]
    )
    if front_matter(text).get("audit_mode") != expected_mode:
        issues.append("审计模式与 audit/verify 请求不一致。")
    if deferred_semantics and audit_mode != "ignore-diff":
        issues.append("延期确认仅用于全量 ignore-diff Verify。")
        deferred_semantics = frozenset()
    report_identity_valid = not issues
    manual = _manual_values(text)
    metadata_keys = ("行为需求", "可验证场景", "设计边界与唯一所有者", "本轮非目标")
    for key in metadata_keys:
        if _has_placeholder(manual[key]):
            issues.append(f"审计元数据人工字段未完成：{key}")
    sections = [("报告", len(issues))]
    digest = _report_digest(report, facts, items)
    issues.extend(_addition_issues(text, facts, digest))
    sections.append(("ADD", len(issues)))
    semantic_issues, semantic_blocking = _semantic_issues(
        text, items, digest, report, deferred_semantics
    )
    issues.extend(semantic_issues)
    sections.append(("SEM", len(issues)))
    issues.extend(_debt_issues(text, facts))
    sections.append(("历史债务", len(issues)))
    purposes = _test_case_purposes(report, revision)
    issues.extend(_case_purpose_issues(text, purposes))
    issues.extend(_case_change_issues(text, purposes))
    sections.append(("测试契约", len(issues)))
    question_issues, question_blocking = _question_issues(text, facts, items)
    issues.extend(question_issues)
    sections.append(("架构", len(issues)))
    manual = _manual_values(text)
    for key in ("检查范围", "可继续削减项", "已执行减法", "保留项证据"):
        if _has_placeholder(manual[key]):
            issues.append(f"Reduction Pass 未完成：{key}")
    if not manual["Reduction结论"].startswith("COMPLETE"):
        issues.append("Reduction Pass 结论必须以 COMPLETE 开头；报告填写不是流程终点。")
    sections.append(("Reduction", len(issues)))
    issues.extend(_commit_issues(text, report))
    sections.append(("Commit", len(issues)))
    status = "PASS"
    if deferred_semantics and not issues:
        status = "REVIEW_REQUIRED"
    if semantic_blocking or question_blocking:
        status = "REJECT"
    changed = (
        len(facts.changed_files)
        + len(facts.test_changed_files)
        + len(facts.artifact_changed_files)
        if report.baseline is not None
        else None
    )
    adds = _existing_add_rows(text)
    semantic = _existing_sem_rows(text)
    pending = report_identity_valid and bool(
        any(_has_placeholder(value) for value in manual.values())
        or any(
            item.item_id not in adds or adds[item.item_id][-1] == "PENDING"
            for item in facts.additions
        )
        or any(
            item.due
            and (item.item_id not in semantic or semantic[item.item_id][0] == "PENDING")
            for item in items
        )
    )
    return ReportValidation(tuple(issues), status, tuple(sections), changed, pending)
