"""面向终端的静态证据摘要。原生事实与验证逻辑由查询层负责。"""

import ast
import hashlib
from pathlib import Path


def compact(lines):
    """控制终端上下文预算，保留开头的覆盖边界。
    Args:
        lines: 按重要顺序排列的证据文本行。

    Returns:
        带换行符的压缩摘要。
    """
    result = []
    remaining = 6000
    for line in lines:
        text = (line[:237] + "…" if len(line) > 240 else line).rstrip()
        if not text:
            continue
        remaining -= len(text) + 1
        if remaining < 0:
            result.append("TRUNCATED · 用 --full 查看完整证据，或缩小查询范围")
            break
        result.append(text)
    return "\n".join(result) + "\n"


def definition(lines, line, path, radius):
    """优先保留紧邻定义的注释、函数签名与 Python 文档首行。
    Args:
        lines: 源码分行文本。
        line: 定义在源码中的一基行号。
        path: 源码相对路径，用于选择语言处理方式。
        radius: 目标定义之后需展示的上下文行数。

    Returns:
        带行号前缀的上下文行列表。
    """
    start = line - 1
    for index in range(line - 2, max(-1, line - 6), -1):
        if not lines[index].lstrip().startswith(("#", "//", "/*", "*", "///")):
            break
        start = index
    stop = min(len(lines), line + radius)
    if path.endswith(".py"):
        try:
            tree = ast.parse("\n".join(lines))
        except (SyntaxError, ValueError, RecursionError):
            tree = None
        if tree:
            for node in ast.walk(tree):
                if (
                    isinstance(
                        node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
                    )
                    and node.lineno == line
                ):
                    body = node.body[0].lineno
                    stop = max(
                        stop,
                        min(
                            line + 7,
                            body - 1 + int(ast.get_docstring(node) is not None),
                        ),
                    )
                    break
    return [
        f"{i + 1:>4} | {lines[i]}"
        for i in range(max(0, min(start, line - 1 - radius)), stop)
    ]


def path_summary(result):
    """按见证顺序显示实际边，保留路径确定性与未展开边界。
    Args:
        result: Graph 返回的路径结果记录。

    Returns:
        压缩后的路径摘要文本。
    """
    rows = [
        f"{result['source_symbol']} → {result['target_symbol']} · 状态 {result['status']} · 确定性 {result['certainty']} · OPEN_WORLD · 未闭合边界 {len(result['frontiers'])}"
    ]
    for step in result["witness"]:
        rows.append(
            f"{step['source_symbol']} → {step['target_symbol']}  {step['source_path']}:{step['source_range']['start_line']}  [路径边 {step['certainty']} · 调用点 {step['proof']}]"
        )
    for boundary in result["frontiers"]:
        if boundary.get("termination") == "budget_exhausted":
            rows.append(
                f"搜索中止 · {boundary['reason']} · {boundary['file']} · 剩余 {boundary['remaining']}"
            )
        elif boundary["reason"] in ("edge_budget", "depth_budget"):
            rows.append(f"搜索中止 · {boundary['reason']}")
    if not result["witness"]:
        rows.append("当前没有路径见证")
    return compact(rows)


def argument_text(repo: Path, call, argument):
    """只从与调用记录摘要一致的源码中提取实参。
    Args:
        repo: 源码快照所在仓库根目录。
        call: 已验证的调用位置与源码摘要。
        argument: 调用结果中该实参的字节区间。

    Returns:
        规范化后的实参源码文本；身份不符时抛出异常。
    """
    path = (repo / call["source_path"]).resolve()
    if not path.is_relative_to(repo):
        return "UNKNOWN"
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != call["source_sha256"]:
        raise RuntimeError("调用源码发生变化")
    span = argument["source_range"]
    return " ".join(raw[span["start_byte"] : span["end_byte"]].decode().split())


def variable_summary(repo, document, limit):
    """用原生绑定区分读写位置和有形参映射的调用点。
    Args:
        repo: 查询目标所在仓库根目录。
        document: Graph 返回的变量证据文档。
        limit: 摘要展示的最大调用关系数量。

    Returns:
        包含变量绑定、读写和上下游关系的摘要文本。
    """
    name = document["variable"]
    source = (document["target"] or {}).get("source", {})
    owner = ".".join(source.get("declaration_segments", [])[1:])
    rows = [
        f"{owner} · {name} · {document['flow_status']} · OPEN_WORLD",
        "未闭合 " + ", ".join(document["open_reasons"])
        if document["open_reasons"]
        else "",
    ]
    for binding in document["bindings"]:
        site = binding["source"]
        rows.append(
            f"{binding['kind']} {name}  {site['source_path']}:{site['source_range']['start_line']}"
        )
        for event in binding["events"]:
            rows.append(
                f"  {event['event_class']}  {event['source_path']}:{event['source_range']['start_line']}"
            )
    if not document["bindings"]:
        rows.append("没有可确认的绑定，使用 --full 检查覆盖范围")
    for item in document.get("mapping_returns", ())[:limit]:
        required = ", ".join(item["required"][:limit]) or "∅"
        optional = ", ".join(item["optional"][:limit]) or "∅"
        rows.append(
            f"  L{item['call_line']} ← {item['path']} · {item['producer']}() 返回时必有 [{required}] · 可选 [{optional}]"
        )
    traces = document.get("parameter_trace", {})
    if any(traces.values()):
        bands = {}
        degrees = {}
        for direction, edges in traces.items():
            up = direction == "incoming"
            degrees["callers" if up else "callees"] = len(
                {
                    e["caller_id" if up else "callee_id"]
                    for e in edges
                    if e["level"] == 1
                }
            )
            frames = []
            for edge in edges:
                level = edge["level"]
                text = f"{'↑' if up else '↓'}{level}  {' → '.join(edge['chain'])} · {edge['parameter']} = {edge['argument']}  {edge['path']}:{edge['line']}  [{edge['proof']}]"
                frames.append((level, [text]))
            bands[direction] = stack_section(
                "callers" if up else "callees", frames, document["trace_depth"]
            )
        rows[0] = "变量 Trace · " + rows[0] + "  " + degree_label(degrees)
        center = rows[2:10]
        if len(rows) > 10:
            center.append("TRUNCATED · 更多读写位置见 --full")
        return compact(
            rows[:2]
            + bands.get("incoming", [])
            + ["▶ 当前变量  " + name]
            + center
            + bands.get("outgoing", [])
        )
    for direction, context in document["indexed_calls"].items():
        if not document["bindings"] or direction == "incoming":
            continue
        for call in context["calls"]:
            rows.append(
                f"{call['caller']['qualified_name']} → {call['callee']['qualified_name']} · 邻接调用，参数映射未知  {call['source_path']}:{call['call_range']['start_line']}  [{call['proof']}]"
            )
    if len(rows) > limit + 2:
        rows = rows[: limit + 2] + ["TRUNCATED · 使用 --full 查看完整证据"]
    return compact(rows)


def reference_summary(result, limit):
    """将原生引用压缩到一行一处，不把未判定的引用视为调用。
    Args:
        result: Graph 返回的引用查询结果。
        limit: 最多展示的引用数量。

    Returns:
        引用摘要行列表。
    """
    hits = result.records[0]["hits"]
    rows = [f"── 引用 {len(hits)} · {result.status} · OPEN_WORLD ──"]
    for index, hit in enumerate(hits[:limit]):
        kinds = ", ".join(hit["reference_kind"]["known"]) or "UNKNOWN"
        caller = (hit.get("enclosing") or {}).get("qualified_name") or "?"
        elbow = "└─" if index + 1 == min(limit, len(hits)) else "├─"
        rows.append(
            f"  {elbow} {hit['source_path']}:{hit['source_range']['start_line']}  {caller}  [{kinds}, {hit['proof']}]  {' '.join((hit.get('snippet') or '').split())}"
        )
    if len(hits) > limit:
        rows.append("TRUNCATED · 引用超过 --max-edges")
    return rows


def degree_label(degrees):
    """按不同直接邻居计数。未查询的一侧不能记作零。
    Args:
        degrees: 包含已查询方向邻居数量的映射。

    Returns:
        终端显示的度数标签；未查询方向保持未知标记。
    """
    return (
        f"已见入度 {degrees.get('callers', '?')} · 出度 {degrees.get('callees', '?')}"
    )


def stack_section(direction, frames, depth, *, inheritance=False, full=False):
    """先保留靠近当前帧的调用点，再按阅读方向排列。每侧独立限制字符开销。
    Args:
        direction: 调用者或被调用者方向。
        frames: 按层级分组的调用帧及其文本。
        depth: 允许展示的最大追踪层数。
        inheritance: 是否用继承关系标签展示。
        full: 是否保留帧的完整文本。

    Returns:
        带层级和截断提示的栈关系行列表。
    """
    up = direction == "callers"
    label = "上游 callers" if up else "下游 callees"
    if inheritance:
        label = "祖先 ancestors" if up else "后代 descendants"
    rows = [f"── {label} · 最多 {depth} 层 ──"]
    kept = []
    room = 2200
    for level, lines in frames:
        frame = [
            line[:105] + " … " + line[-98:] if len(line) > 206 else line
            for line in lines
        ]
        if full:
            frame = lines
        room -= sum(len(line) + 6 for line in frame)
        if room < 0 and not full:
            rows.append("TRUNCATED · 展示预算已满，可加 --full")
            break
        kept.append((level, frame))
    if not frames:
        rows.append("  未取得该方向的静态证据")
    ordered = sorted(kept, key=lambda item: item[0], reverse=up)
    for i, (_, frame) in enumerate(ordered):
        elbow = (
            "┌─"
            if up and i == 0
            else "└─"
            if not up and i == len(ordered) - 1
            else "├─"
        )
        rows.append(f"  {elbow} {frame[0]}")
        for line in frame[1:]:
            rows.append(("  │ " if elbow != "└─" else "    ") + line)
    return rows


def call_stack(repo, target, parsed, snapshot, status, current):
    """展示每一层到当前帧的完整路径和新加入的调用点。
    Args:
        repo: 查询目标所在仓库根目录。
        target: 用户指定的函数或符号。
        parsed: 已解析的命令查询参数。
        snapshot: 本次调用查询使用的源码快照。
        status: 仓库快照的覆盖状态。
        current: 目标当前层级的原生查询结果。

    Returns:
        供终端展示的上下游调用关系摘要。
    """
    from .evidence_lookup import native_call_edges, source_excerpt

    sections = {}
    degrees = {}
    diagnostics = []
    truncated = False
    for direction in ("callers", "callees"):
        if parsed.direction not in ("both", direction):
            continue
        edges, notes, _, cut = native_call_edges(
            repo, target, direction, parsed.depth, parsed.max_edges, snapshot
        )
        truncated |= cut
        endpoint = "caller" if direction == "callers" else "callee"
        degrees[direction] = len(
            {
                i["record"][endpoint]["declaration_id"]
                for i in edges
                if len(i["chain"]) == 2
            }
        )
        diagnostics.extend(notes)
        if any(row.get("status") in ("PARTIAL", "UNSUPPORTED") for row in notes):
            status = "PARTIAL"
        frames = []
        for item in edges:
            record = item["record"]
            path = record["source_path"]
            line = record["call_range"]["start_line"]
            level = len(item["chain"]) - 1
            prefix = "↑" if direction == "callers" else "↓"
            frame = [
                f"{prefix}{level}  {' → '.join(item['chain'])}  {path}:{line}  [{record['proof']}]"
            ]
            if record.get("source_sha256"):
                excerpt, verified = source_excerpt(
                    repo,
                    path,
                    line,
                    expected_sha256=record["source_sha256"],
                    radius=parsed.snippet_lines or 0,
                )
                frame.extend(
                    "    " + row.split(": ", 1)[-1].strip()
                    if row.startswith(" >")
                    else row
                    for row in excerpt
                )
                if not verified:
                    status = "PARTIAL"
            else:
                frame.append("    UNKNOWN · 无源码摘要")
                status = "PARTIAL"
            frames.append((level, frame))
        sections[direction] = stack_section(direction, frames, parsed.depth)
    stack = (
        sections.get("callers", [])
        + ["▶ 当前帧  " + current[0], *current[1:]]
        + sections.get("callees", [])
    )
    return stack, diagnostics, degree_label(degrees), status, truncated
