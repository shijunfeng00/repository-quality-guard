"""从直接继承事实构建以目标声明为中心的双向继承图。"""

from collections import deque
from .evidence_summary import stack_section, degree_label


def _adjacent(repo, owner, direction, snapshot, runs, issues):
    """保留直接邻接、来源和未解析边界，拒绝快照混用。"""
    from .evidence_lookup import query_graph

    result = query_graph(
        repo,
        "inheritance",
        target_id=owner["declaration_id"],
        file=owner["source_path"],
        direction=direction,
    )
    if result.query_failed or result.snapshot.get("sha256") != snapshot:
        raise RuntimeError("继承查询失败或源码快照发生变化")
    runs.append(
        dict(
            operation="inheritance",
            direction=direction,
            target=owner["qualified_name"],
            sha256=result.provider_run.get("sha256"),
            bifrost_version=result.provider_run.get("bifrost_version"),
            status=result.status,
        )
    )
    issues.extend(result.diagnostics)
    issues.extend(result.coverage.get("omissions", ()))
    neighbors = {}
    if result.status != "COMPLETE" or not result.records:
        issues.append(
            dict(
                status=result.status,
                target=owner["qualified_name"],
                direction=direction,
            )
        )
    for row in result.records:
        detail = row.get("result") or {}
        if not detail.get("complete") or detail.get("ambiguous") or detail.get("open"):
            issues.append(
                dict(
                    target=owner["qualified_name"],
                    status="PARTIAL",
                    reason=detail.get("reason")
                    or detail.get("open")
                    or "ambiguous_or_incomplete",
                )
            )
        for edge in detail.get("edges", ()):
            other = edge.get("target", edge)
            neighbors[other["declaration_id"]] = other
    return sorted(
        neighbors.values(),
        key=lambda n: (
            n["qualified_name"],
            n["source_path"],
            n["source_range"]["start_line"],
        ),
    )


def _walk(repo, target, direction, parsed, snapshot, runs, issues):
    """每个声明每侧查询一次，共同祖先的不同路径分别展示。"""
    pending = deque(
        [(target, (target["qualified_name"],), (target["declaration_id"],))]
    )
    cache = {}
    frames = []
    up = direction == "ancestors"
    while pending:
        owner, chain, seen = pending.popleft()
        key = owner["declaration_id"]
        if key not in cache:
            cache[key] = _adjacent(repo, owner, direction, snapshot, runs, issues)
        for other in cache[key]:
            if len(frames) >= parsed.max_edges:
                return frames, len(cache[target["declaration_id"]]), True
            level = len(chain)
            name = other["qualified_name"]
            path = (name,) + chain if up else chain + (name,)
            loop = other["declaration_id"] in seen
            row = f"{'↑' if up else '↓'}{level}  {' → '.join(path)}  {other['source_path']}:{other['source_range']['start_line']}"
            if loop:
                row += "  [循环，停止]"
                issues.append(
                    dict(status="PARTIAL", reason="inheritance_cycle", target=name)
                )
            elif level < parsed.depth:
                pending.append((other, path, seen + (other["declaration_id"],)))
            if getattr(parsed, "json", False):
                frames.append(
                    dict(
                        level=level,
                        chain=path,
                        source=owner,
                        neighbor=other,
                        cycle=loop,
                    )
                )
            else:
                frames.append((level, [row]))
    return frames, len(cache[target["declaration_id"]]), False


def hierarchy_stack(repo, target, parsed, snapshot, current):
    """输出基类到派生类的路径及目标的去重直接度数。
    Args:
        repo: 待分析仓库根目录。
        target: 用户指定的目标符号。
        parsed: 已解析的命令查询参数。
        snapshot: 本次查询使用的源码快照。
        current: 当前目标的原生分析结果。

    Returns:
        供 CLI 展示的继承关系摘要及覆盖说明。
    """
    sections = {}
    degrees = {}
    issues = []
    runs = []
    truncated = False
    for side, direction in (("callers", "ancestors"), ("callees", "descendants")):
        if parsed.direction not in ("both", side):
            continue
        frames, count, cut = _walk(
            repo, target, direction, parsed, snapshot, runs, issues
        )
        truncated |= cut
        degrees[side] = count
        if getattr(parsed, "json", False):
            sections[direction] = frames
            continue
        sections[side] = stack_section(
            side, frames, parsed.depth, inheritance=True, full=parsed.full
        )
    if getattr(parsed, "json", False):
        return sections, issues, runs, truncated
    output = [
        f"继承 Trace · {target['qualified_name']}  {degree_label(degrees)}",
        "基类 → 派生类 · 按直接类型去重",
    ]
    output.extend(sections.get("callers", []))
    output.extend(["◆ 当前类  " + current[0], *current[1:]])
    output.extend(sections.get("callees", []))
    return output, issues, runs, truncated
