"""沿原生实参范围与形参读事件追踪变量，限定到单次源码快照。"""

from collections import deque


def _span(row):
    """读取来源范围中的起始行号并校验位置记录。
    Args:
        row: Graph 返回的来源范围映射。

    Returns:
        有效起始行号，无法确定时返回未知值。
    """
    source = row["source_range"]
    return source["start_byte"], source["end_byte"]


def _ports(result, owner):
    """按声明范围选中过程，建立实际读取位置到入口参数的映射。"""
    from .evidence_variables import matches_declaration

    native = result.coverage.get("native_semantics") or {}
    matches = [
        row["identity"]
        for row in native.get("procedures", ())
        if row["identity"]["snapshot_match"]
        and row["identity"]["source"]["source_path"] == owner["source_path"]
        and row["kind"] not in {"lambda", "initializer"}
        and matches_declaration(row["identity"]["source"], owner)
    ]
    if len(matches) != 1:
        return {}, set()
    identity = matches[0]
    flow = next(
        (
            r
            for r in result.records
            if r["procedure_wire_id"] == identity["procedure_wire_id"]
        ),
        {},
    )
    params = {r["value_id"]: r for r in flow.get("incoming_parameters", ())}
    reads = {}
    for event in flow.get("binding_events", ()):
        port = params.get(event["binding_value_id"])
        if (
            port
            and event["event_class"] == "read"
            and event["value_id"] in port["exact_read_values"]
            and event["source_sha256"] == identity["source_sha256"]
            and event["source_path"] == owner["source_path"]
        ):
            reads[_span(event)] = port["name"]
    return reads, {p["name"] for p in params.values()}


def parameter_trace(
    repository,
    root,
    document,
    parsed,
    snapshot,
    initial,
    *,
    capabilities,
    load_sibling_ports=None,
):
    """两侧独立广度遍历。表达式、重新绑定、动态派发和缺失映射处停止。
    Args:
        repository: 仓库根目录。
        root: 本次隔离查询使用的工作树。
        document: 目标函数及参数的原生证据。
        parsed: 已解析的查询参数。
        snapshot: 固定的源码快照身份。
        initial: 初始目标记录。
        capabilities: 原生工作区公布的参数端口和实参范围读取能力。
        load_sibling_ports: 同文件其他声明的按需原生参数端口加载器。

    Returns:
        已验证的上下游参数关系及开放边界。
    """
    from .evidence_lookup import query_graph
    from .evidence_summary import argument_text

    if root is None or len(document["bindings"]) != 1:
        return {}
    binding = document["bindings"][0]
    files = {root["source_path"]: initial}
    parameter_ports = capabilities.get("parameter_ports") is True
    parameter_read_at = capabilities.get("parameter_read_at") is True
    ports = {}
    reasons = document["open_reasons"]

    def checked(operation, **options):
        """查询 Graph 并核对结果仍属于当前源码快照。
        Args:
            operation: 要执行的 Graph 查询操作。
            options: 传给查询的文件、符号及范围选项。

        Returns:
            符合快照身份的查询结果；失败或变化时抛出异常。
        """
        result = query_graph(repository, operation, **options)
        if result.snapshot.get("sha256") != snapshot:
            raise RuntimeError("跨函数追踪期间源码快照变化")
        if result.query_failed or result.status != "COMPLETE":
            reasons.append("trace_coverage_open")
        if result.call_limit_reached:
            reasons.append("trace_budget_reached")
        return result

    def lookup(owner, span=None):
        """按声明所有者取得或缓存其参数端口。

        Args:
            owner: 原生声明所有者记录。
            span: 实参的字节范围，或 None 表示读取全部端口。

        Returns:
            该声明对应的参数端口集合。
        """
        path = owner["source_path"]
        key = owner["declaration_id"]
        sibling = (
            load_sibling_ports is not None
            and path == root["source_path"]
            and key != root["declaration_id"]
        )
        probe = span if sibling and parameter_read_at else None
        cache_key = (key, probe)
        if (key, None) in ports:
            return ports[key, None]
        if cache_key not in ports:
            if sibling:
                flow = load_sibling_ports(owner, parameter_read_at=probe)
            else:
                if path not in files:
                    options = {"parameter_ports": True} if parameter_ports else {}
                    files[path] = checked("flow-state", file=path, **options)
                flow = files[path]
            if (
                probe is not None
                and flow.coverage["query"].get("local_read_probe_used") is True
            ):
                ports[cache_key] = ({}, set())
            else:
                ports[key, None] = _ports(flow, owner)
                return ports[key, None]
        return ports[cache_key]

    traces = {}
    for direction, context in document["indexed_calls"].items():
        upstream = direction == "incoming"
        if upstream and binding["incoming_parameter"] is None:
            continue
        pending = deque([(root, document["variable"], 1, (root["qualified_name"],))])
        visited = set()
        rows = []
        traces[direction] = rows
        while pending and len(rows) < parsed.max_edges:
            owner, name, level, chain = pending.popleft()
            key = owner["declaration_id"], name
            if key in visited:
                continue
            visited.add(key)
            if level == 1:
                records = context["calls"]
            else:
                result = checked(
                    "calls",
                    target_id=key[0],
                    file=owner["source_path"],
                    direction=direction,
                    max_sites=parsed.max_edges,
                )
                records = () if result.query_failed else result.records
            for call in records:
                if (
                    not call.get("caller")
                    or not call.get("callee")
                    or not call.get("source_sha256")
                ):
                    reasons.append("trace_endpoint_unknown")
                    continue
                caller, callee = call["caller"], call["callee"]
                for arg in call["arguments"]:
                    formal = arg.get("formal_name")
                    if (
                        not formal
                        or not arg.get("source_range")
                        or arg.get("spread")
                        or arg.get("variadic")
                    ):
                        reasons.append("trace_argument_open")
                        continue
                    if upstream and name != formal:
                        continue
                    span = _span(arg)
                    actual = lookup(caller, span)[0].get(span)
                    if not upstream and actual != name:
                        if (
                            level != 1
                            or binding["incoming_parameter"] is not None
                            or not any(
                                e["event_class"] == "read" and _span(e) == _span(arg)
                                for e in binding["events"]
                            )
                        ):
                            continue
                    if len(rows) >= parsed.max_edges:
                        reasons.append("trace_budget_reached")
                        break
                    value = argument_text(repository, call, arg)
                    path = (
                        (caller["qualified_name"],) + chain
                        if upstream
                        else chain + (callee["qualified_name"],)
                    )
                    rows.append(
                        dict(
                            level=level,
                            chain=path,
                            caller_id=caller["declaration_id"],
                            callee_id=callee["declaration_id"],
                            caller=caller["qualified_name"],
                            callee=callee["qualified_name"],
                            path=call["source_path"],
                            line=call["call_range"]["start_line"],
                            parameter=formal,
                            argument=value,
                            proof=call["proof"],
                        )
                    )
                    if level == parsed.depth or call["proof"] != "proven":
                        continue
                    if upstream and actual:
                        pending.append((caller, actual, level + 1, path))
                    elif not upstream and formal in lookup(callee)[1]:
                        pending.append((callee, formal, level + 1, path))
        if pending:
            reasons.append("trace_budget_reached")
    return traces
