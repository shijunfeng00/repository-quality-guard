"""离线批量查询 RULES.md 中的规则定义与修复方向；不执行质量审计。"""

from __future__ import annotations

import json
import re
from pathlib import Path

RULES_PATH = Path(__file__).resolve().parents[2] / "references" / "RULES.md"
PURPOSES_PATH = Path(__file__).resolve().parents[1] / "contracts" / "rule_purposes.json"
RULE_INPUT = re.compile(r"-?(QG\d{3}|RUF:FORMAT)\Z", re.IGNORECASE)
RULE_ROW = re.compile(r"^\| `(QG\d{3}|RUF:FORMAT)` \| (.*) \|$")
RULE_SECTION = re.compile(r"^### (QG\d{3}(?: / QG\d{3})*) · (.+)$")
RULE_SPAN = re.compile(r"`QG(\d{3})`(?:[–-]`QG(\d{3})`)?")


def requested_codes(args: list[str]) -> list[str]:
    """解析有序且去重的规则编号，拒绝未知 CLI 形式。

    Args:
        args: 用户输入的编号列表，形如 QG003 或 -QG003。

    Returns:
        只包含有效唯一规则编号的字符串列表。
    """
    if not args:
        raise ValueError(
            "用法: python scripts/quality_guard.py evidence --rule QG123 --rule QG153"
        )
    codes: list[str] = []
    for argument in args:
        match = RULE_INPUT.fullmatch(argument)
        if match is None:
            raise ValueError(f"无效规则编号: {argument!r}；格式为 -QG123")
        code = match.group(1).upper()
        if code not in codes:
            codes.append(code)
    return codes


def render_rule_cards(codes: list[str], rules_text: str) -> str:
    """从当前规则字典及有来源的目的资产生成可区分现状与目标的修复卡。

    Args:
        codes: 已解析去重且保持用户输入顺序的规则编号。
        rules_text: 完整的 references/RULES.md 原文。

    Returns:
        包含当前公开合同、质量目的、候选、关系前提、合法边界及版本差异的
        Markdown；历史源码盘点和目标分析方案分别标识，不代替实际验收。

    Raises:
        ValueError: 规则不存在、重复声明或修复章节结构非法。
    """
    lines = rules_text.splitlines()
    section_start = "## 修复方向契约"
    section_end = "### 常见规则族修复卡"
    if section_start not in lines or section_end not in lines:
        raise ValueError("RULES.md 缺少权威修复方向契约或规则族边界")
    start = lines.index(section_start)
    end = lines.index(section_end)
    if end <= start:
        raise ValueError("RULES.md 修复方向章节顺序错误")
    global_contract = "\n".join(lines[start:end]).strip()
    definitions: dict[str, tuple[int, str]] = {}
    families: list[tuple[int, list[str]]] = []
    for line_number, line in enumerate(lines, 1):
        matched = RULE_ROW.fullmatch(line)
        if matched is not None:
            code = matched.group(1)
            if code in definitions:
                raise ValueError(f"RULES.md 存在重复规则定义: {code}")
            meaning, change, avoid = matched.group(2).split(" | ", 2)
            definitions[code] = (
                line_number,
                f"{meaning}\n\n- 应该怎么修改：{change}\n- 不应该怎么修改：{avoid}",
            )
        if line.startswith("| **") and line.endswith(" |"):
            columns = line[2:-2].split(" | ")
            if len(columns) == 4:
                families.append((line_number, columns))
    # 表格与独立权威章节共同提供定义，不从零散编号引用推测规则存在。
    chapters: dict[str, tuple[int, str, str]] = {}
    for index, line in enumerate(lines):
        chapter_match = RULE_SECTION.fullmatch(line)
        if chapter_match is None:
            continue
        end_index = index + 1
        while end_index < len(lines) and not lines[end_index].startswith(
            ("## ", "### ")
        ):
            end_index += 1
        content = "\n".join(lines[index + 1 : end_index]).strip()
        if not content:
            raise ValueError(f"RULES.md 规则章节没有契约正文: {line}")
        for code in chapter_match.group(1).split(" / "):
            if code in chapters:
                raise ValueError(f"RULES.md 存在重复规则章节: {code}")
            chapters[code] = (index + 1, chapter_match.group(2), content)
            # 表格定义优先；独立章节仅补足没有表格索引的规则。
            if code not in definitions:
                definitions[code] = (index + 1, chapter_match.group(2))
    missing = [code for code in codes if code not in definitions]
    if missing:
        raise ValueError("RULES.md 未定义规则: " + ", ".join(missing))
    purpose_document = json.loads(PURPOSES_PATH.read_text(encoding="utf-8"))
    if purpose_document["schema"] != "rqg.rule-purpose-cards.v1":
        raise ValueError("规则目的资产版本不受支持")
    purposes = purpose_document["cards"]
    missing_purposes = [code for code in codes if code not in purposes]
    if missing_purposes:
        raise ValueError("规则目的资产缺少: " + ", ".join(missing_purposes))

    output = [
        "# QG 规则修复卡",
        "",
        "当前规则合同来源：`references/RULES.md`；目的与分析方案来自已封存的规则目的资产。",
        "",
        "目的资产保留原盘点和目标方案；本卡区分当前合同、候选实现差异与待完成目标，不把计划当成检测能力或准确率验收。",
        "",
        "不要因为扫描器给出 CRITICAL 就放弃核验源码；规则与真实契约冲突时应登记规则缺陷。",
        "",
        global_contract,
    ]
    for code in codes:
        number, description = definitions[code]
        output.extend(
            [
                "",
                f"## {code}",
                "",
                f"**规则定义**（`RULES.md:{number}`）：{description}",
            ]
        )
        purpose = purposes[code]
        current = purpose["current"]
        target = purpose["target"]
        mode = target["mode"]
        version_change = (
            f"本规则存在版本行为扩义：{current['state']}。{current['verified_delta']}"
            if target["definition_change_required"]
            else f"{current['state']}。{current['verified_delta']}"
        )
        output.extend(
            [
                "",
                "### 质量目的与当前能力",
                "",
                f"- 防范的坏代码：{purpose['bad_code_pattern']}",
                f"- 实际危害：{purpose['why_harmful']}",
                f"- 当前公开合同：以上 `RULES.md:{number}` 的定义。",
                f"- 候选实现与版本差异：{version_change}",
                f"- 历史源码盘点（`{current['review_commit']}`）：{current['review_summary']}",
                "",
                "### 目标分析合同与证明边界",
                "",
                "以下为冻结目标方案；各项是否已实现按当前公开合同与候选实现差异判断。",
                f"- 质量命题：{target['proposition']}",
                f"- 分析模式：`{mode}` — {purpose_document['mode_definitions'][mode]}",
                f"- AST / 输入候选：{target['candidate']}",
                f"- 所需关系与判定：{target['relation']}",
                f"- 何时可判：{'；'.join(target['premises'])}",
                f"- 可证明的命题范围：{target['claim_scope']}",
                f"- 合法反例与不可直接判定边界：{target['legal_boundary']}",
                f"- 尚需语义裁决：{'；'.join(target['semantic_residual'])}",
            ]
        )
        for family_id in target["families"]:
            family = purpose_document["proof_families"][family_id]
            output.extend(
                [
                    f"- 共用规格 `{family_id}`（{family['name']}）："
                    f"关系 {' / '.join(family['graph'])}；前提 {family['premises']}；"
                    f"边界 {family['limit']}",
                ]
            )
        source_cases = purpose["source_case_references"]
        output.extend(
            [
                f"- 样例与协议来源：{'、'.join(source_cases) if source_cases else '尚无对应样例登记'}。",
                f"- 验收状态：{purpose['accuracy']}",
            ]
        )
        selected = 0
        for family_number, columns in families:
            family_description = columns[0]
            if code.startswith("QG"):
                target_number = int(code[2:])
                matches = any(
                    int(span.group(1))
                    <= target_number
                    <= int(span.group(2) or span.group(1))
                    for span in RULE_SPAN.finditer(family_description)
                )
            else:
                matches = f"`{code}`" in family_description
            if not matches:
                continue
            selected += 1
            title, issue, recommended, forbidden = columns
            output.extend(
                [
                    "",
                    f"**修复方向**（`RULES.md:{family_number}`）：{title}",
                    "",
                    f"- 真实风险：{issue}",
                    f"- 正确修复：{recommended}",
                    f"- 禁止做法：{forbidden}",
                ]
            )
        if not selected:
            output.extend(
                ["", "未找到专用修复卡；仍必须执行 `RULES.md` 的全局《修复方向契约》。"]
            )
        if code in chapters:
            chapter_line, chapter_title, chapter_content = chapters[code]
            output.extend(
                [
                    "",
                    f"**专项契约原文**（`RULES.md:{chapter_line}`）：{chapter_title}",
                    "",
                    chapter_content,
                ]
            )
        for heading_line, heading in enumerate(lines, 1):
            if not heading.startswith("#### QG"):
                continue
            label = heading.split("·", 1)[0]
            tagged = set(re.findall(r"QG\d{3}", label))
            if code not in tagged:
                continue
            detail: list[str] = []
            for following in lines[heading_line:]:
                if following.startswith("#"):
                    break
                detail.append(following)
            output.extend(
                [
                    "",
                    f"**业务 Cases 裁决**（`RULES.md:{heading_line}`）：{heading}",
                    "",
                    "\n".join(detail).strip(),
                ]
            )
    return "\n".join(output) + "\n"
