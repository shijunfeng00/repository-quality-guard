"""连接同源存储协议的写入、查询投影和实际读取，保留外部数据边界。"""

from __future__ import annotations

import ast
import hashlib
from collections import defaultdict
from typing import TYPE_CHECKING

from .policy_common import direct_body_nodes, function_returns
from .source_call_contracts import python_source_span, source_function_signature
from .topology_facts import UsageKind
from .typed_receiver_graph import function_binding_writes

if TYPE_CHECKING:
    from .relation_graph import RepositoryRelationGraph


def _assignments(node):
    """枚举当前函数拥有的简单名称赋值，不另建符号表。"""
    for part in direct_body_nodes(node):
        if isinstance(part, ast.Assign) and len(part.targets) == 1:
            target = part.targets[0]
        elif isinstance(part, ast.AnnAssign):
            target = part.target
        else:
            continue
        if isinstance(target, ast.Name) and part.value is not None:
            yield target.id, part, part.value


def _fields(value):
    """获取原始字典字面量的明确字段，不展开未知键。"""
    if not isinstance(value, ast.Dict) or not all(
        isinstance(key, ast.Constant) and isinstance(key.value, str)
        for key in value.keys
    ):
        return {}
    return {key.value: item for key, item in zip(value.keys, value.values)}


def _method(value, name, count=None):
    """匹配明确方法调用的源码形状，不断言动态方法身份。"""
    return (
        isinstance(value, ast.Call)
        and isinstance(value.func, ast.Attribute)
        and value.func.attr == name
        and (count is None or len(value.args) == count)
    )


def _name(value, name):
    """识别当前 AST 中的名称。"""
    return isinstance(value, ast.Name) and value.id == name


def _constant(value, expected):
    """核对协议字面量。"""
    return isinstance(value, ast.Constant) and value.value == expected


def _empty_or(value):
    """识别明确空容器兜底的被读取表达式。"""
    if (
        isinstance(value, ast.BoolOp)
        and isinstance(value.op, ast.Or)
        and len(value.values) == 2
        and isinstance(value.values[1], (ast.Dict, ast.List))
        and not (
            value.values[1].keys
            if isinstance(value.values[1], ast.Dict)
            else value.values[1].elts
        )
    ):
        return value.values[0]
    return value


def _get(value, key):
    """获得特定协议字段读取的 receiver。"""
    value = _empty_or(value)
    if _method(value, "get") and value.args and _constant(value.args[0], key):
        return value.func.value
    return None


def _receiver_path(declaration, value):
    """只把未重绑定的实例形参属性路径用于同类协议端点关联。"""
    formals = (*declaration.args.posonlyargs, *declaration.args.args)
    if not formals or function_binding_writes(declaration)[formals[0].arg]:
        return None
    members = []
    while isinstance(value, ast.Attribute):
        members.append(value.attr)
        value = value.value
    return (
        tuple(reversed(members)) if members and _name(value, formals[0].arg) else None
    )


def _fallback_consumers(graph, caller, loop, read):
    """记录默认表达式所在赋值及其后续条件使用，不猜测运行时返回。"""
    path = graph.nodes[caller].path
    parents = graph.source_parents(path)
    parent = parents.get(read)
    if (
        isinstance(parent, ast.Call)
        and len(parent.args) == 1
        and parent.args[0] is read
    ):
        parent = parents.get(parent)
    if not (
        isinstance(parent, ast.Assign)
        and len(parent.targets) == 1
        and isinstance(parent.targets[0], ast.Name)
    ):
        return []
    name = parent.targets[0].id
    predicates = []
    for condition in ast.walk(loop):
        if not (
            isinstance(condition, ast.If)
            and condition.lineno > parent.lineno
            and any(
                _name(node, name) and isinstance(node.ctx, ast.Load)
                for node in ast.walk(condition.test)
            )
        ):
            continue
        predicates.append(
            {
                "assignment": _source(graph, caller, parent),
                "predicate": _source(graph, caller, condition.test),
                "condition": ast.unparse(condition.test),
                "assigned_expression": ast.unparse(parent.value),
                "status": "OBSERVED_CONSUMER_CONDITION",
            }
        )
    return predicates


def _source(graph, symbol, node):
    """凭证指向原快照中的完整符号、文件哈希及字节列。"""
    path = graph.nodes[symbol].path
    return {
        "symbol": symbol,
        "path": path,
        "source_sha256": hashlib.sha256(
            graph.snapshot.units[path].source.encode()
        ).hexdigest(),
        "span": python_source_span(node),
    }


def _bulk_parameters(declaration):
    """识别实际 bulk NDJSON action/payload/HTTP 连接及对应形参。"""
    formals = source_function_signature(declaration).parameters
    assignments = list(_assignments(declaration))
    for loop in direct_body_nodes(declaration):
        if not (
            isinstance(loop, ast.For)
            and isinstance(loop.iter, ast.Name)
            and loop.iter.id in formals
            and isinstance(loop.target, ast.Tuple)
            and len(loop.target.elts) == 2
            and all(isinstance(item, ast.Name) for item in loop.target.elts)
        ):
            continue
        identifier, payload = (item.id for item in loop.target.elts)
        actions = []
        for statement in loop.body:
            call = statement.value if isinstance(statement, ast.Expr) else None
            if not (
                _method(call, "append", 1) and isinstance(call.func.value, ast.Name)
            ):
                continue
            serialized = call.args[0]
            if not (
                _method(serialized, "dumps", 1) and _name(serialized.func.value, "json")
            ):
                continue
            actions.append((call.func.value.id, serialized.args[0]))
        for lines, action in actions:
            index = _fields(_fields(action).get("index")).get("_index")
            if not (
                isinstance(index, ast.Name)
                and index.id in formals
                and _name(_fields(_fields(action).get("index")).get("_id"), identifier)
                and any(
                    other == lines and _name(value, payload) for other, value in actions
                )
            ):
                continue
            for body, _, value in assignments:
                # 保留实际 NDJSON join/encode 链的源码观察。
                if not (
                    _method(value, "encode")
                    and any(
                        _method(part, "join", 1)
                        and _name(part.args[0], lines)
                        and _constant(part.func.value, "\n")
                        for part in ast.walk(value)
                    )
                ):
                    continue
                for call in direct_body_nodes(declaration):
                    if (
                        _method(call, "request")
                        and len(call.args) >= 2
                        and _constant(call.args[0], "POST")
                        and _constant(call.args[1], "_bulk")
                        and isinstance(call.func.value, ast.Name)
                        and call.func.value.id in formals
                        and any(
                            kw.arg == "data" and _name(kw.value, body)
                            for kw in call.keywords
                        )
                    ):
                        yield call.func.value.id, index.id, loop.iter.id, call


def _list_payloads(declaration, name):
    """沿明确 list.append 和 for 转运观察实际字面量来源；不推断所有外部写入。"""
    parents = {
        child: parent
        for parent in direct_body_nodes(declaration)
        for child in ast.iter_child_nodes(parent)
    }
    nodes = direct_body_nodes(declaration)
    assignments = list(_assignments(declaration))
    active = set()

    def collect(container):
        if container in active:
            return []
        active.add(container)
        rows = []
        try:
            for part in nodes:
                if not (
                    _method(part, "append", 1) and _name(part.func.value, container)
                ):
                    continue
                value = part.args[0]
                if isinstance(value, ast.Tuple) and len(value.elts) == 2:
                    payload = value.elts[1]
                    if isinstance(payload, ast.Name):
                        stmt = parents.get(part)
                        owner = parents.get(stmt)
                        block = next(
                            (
                                getattr(owner, field)
                                for field in ("body", "orelse", "finalbody")
                                if owner is not None
                                and isinstance(getattr(owner, field, None), list)
                                and stmt in getattr(owner, field)
                            ),
                            (),
                        )
                        previous = (
                            [
                                value
                                for target, assign, value in assignments
                                if target == payload.id
                                and assign in block[: block.index(stmt)]
                            ]
                            if block
                            else []
                        )
                        payload = previous[-1] if previous else None
                    if _fields(payload):
                        rows.append(payload)
                elif isinstance(value, ast.Name):
                    parent = parents.get(part)
                    while parent is not None:
                        if (
                            isinstance(parent, ast.For)
                            and _name(parent.target, value.id)
                            and isinstance(parent.iter, ast.Name)
                        ):
                            rows.extend(collect(parent.iter.id))
                            break
                        parent = parents.get(parent)
            return rows
        finally:
            active.remove(container)

    return tuple(
        sorted(set(collect(name)), key=lambda node: (node.lineno, node.col_offset))
    )


def _search_requests(declaration):
    """核对静态 _source 投影和同一 HTTP 响应的 hits.hits 正常返回形状。"""
    assignments = list(_assignments(declaration))
    for name, statement, call in assignments:
        if not (_method(call, "post", 2) and isinstance(call.args[0], ast.JoinedStr)):
            continue
        parts = call.args[0].values
        if not (
            len(parts) == 2
            and isinstance(parts[0], ast.FormattedValue)
            and parts[0].conversion == -1
            and parts[0].format_spec is None
            and _constant(parts[1], "/_search")
        ):
            continue
        if not isinstance(call.args[1], ast.Name):
            continue
        bodies = [
            value for target, _, value in assignments if target == call.args[1].id
        ]
        if len(bodies) != 1:
            continue
        projection = _fields(bodies[0]).get("_source")
        if not (
            isinstance(projection, ast.List)
            and all(
                isinstance(item, ast.Constant) and isinstance(item.value, str)
                for item in projection.elts
            )
        ):
            continue
        returns = function_returns(declaration)
        hits = [
            ret for ret in returns if _name(_get(_get(ret.value, "hits"), "hits"), name)
        ]
        if not hits or any(
            ret not in hits
            and not (isinstance(ret.value, ast.List) and not ret.value.elts)
            for ret in returns
        ):
            continue
        if sum(target == name for target, _, _ in assignments) != 1:
            continue
        yield call.func.value, parts[0].value, projection, statement, hits


def protocol_output_contracts(
    graph: RepositoryRelationGraph, selected: set[str]
) -> dict:
    """沿既有实际调用边连接 storage writer、query、loop consumer 的同源观察。"""
    writers = defaultdict(list)
    # 仅查询存在待核字段消费者的文件；跨文件 helper 由现有 Graph 引用定位。
    for symbol, node in graph.nodes.items():
        if node.path not in selected or node.kind != "method":
            continue
        declaration = graph.source_callable_declaration(symbol)
        if declaration is None:
            continue
        for call in direct_body_nodes(declaration):
            if not isinstance(call, ast.Call):
                continue
            target = graph.source_unique_call_target(call)
            helper = graph.source_callable_declaration(target) if target else None
            if (
                helper is None
                or helper.decorator_list
                or graph.nodes[target].kind != "function"
            ):
                continue
            for http, index, docs, request in _bulk_parameters(helper):
                if any(isinstance(arg, ast.Starred) for arg in call.args) or any(
                    kw.arg is None for kw in call.keywords
                ):
                    continue
                try:
                    args = (
                        source_function_signature(helper)
                        .bind(*call.args, **{kw.arg: kw.value for kw in call.keywords})
                        .arguments
                    )
                except TypeError:
                    continue
                if not all(
                    key in args for key in (http, index, docs)
                ) or not isinstance(args[docs], ast.Name):
                    continue
                payloads = _list_payloads(declaration, args[docs].id)
                if not payloads:
                    continue
                http_path = _receiver_path(declaration, args[http])
                index_path = _receiver_path(declaration, args[index])
                if http_path is None or index_path is None:
                    continue
                key = (node.path, node.owner, http_path, index_path)
                writers[key].append(
                    {
                        "call": _source(graph, symbol, call),
                        "bulk_request": _source(graph, target, request),
                        "shapes": [
                            {
                                **_source(graph, symbol, payload),
                                "fields": sorted(_fields(payload)),
                            }
                            for payload in payloads
                        ],
                    }
                )
    result = {}
    for symbol, node in graph.nodes.items():
        if node.path not in selected or node.kind != "method":
            continue
        declaration = graph.source_callable_declaration(symbol)
        if declaration is None:
            continue
        for http, index, projection, request, returns in _search_requests(declaration):
            rows = writers.get(
                (
                    node.path,
                    node.owner,
                    _receiver_path(declaration, http),
                    _receiver_path(declaration, index),
                ),
                (),
            )
            if not rows:
                continue
            fields = set.intersection(
                *(set(shape["fields"]) for row in rows for shape in row["shapes"])
            ) & {item.value for item in projection.elts}
            if not fields:
                continue
            for caller, expression, kind in graph.source_callable_references(symbol):
                if (
                    kind is not UsageKind.DIRECT_CALL
                    or graph.nodes[caller].path not in selected
                ):
                    continue
                consumer = graph.source_callable_declaration(caller)
                if consumer is None:
                    continue
                for name, assignment, call in _assignments(consumer):
                    if not (
                        isinstance(call, ast.Call)
                        and call.func is expression
                        and graph.source_unique_call_target(call) == symbol
                    ):
                        continue
                    if (
                        sum(target == name for target, _, _ in _assignments(consumer))
                        != 1
                    ):
                        continue
                    for loop in direct_body_nodes(consumer):
                        if not (
                            isinstance(loop, ast.For)
                            and _name(loop.iter, name)
                            and isinstance(loop.target, ast.Name)
                            and loop.lineno > assignment.lineno
                        ):
                            continue
                        for receiver, stmt, value in _assignments(consumer):
                            if stmt not in loop.body or not _name(
                                _get(value, "_source"), loop.target.id
                            ):
                                continue
                            # 这里只生成协议观察。重绑、对象修改、外部写入等仍是业务待核。
                            if (
                                sum(
                                    target == receiver and other in set(ast.walk(loop))
                                    for target, other, _ in _assignments(consumer)
                                )
                                != 1
                            ):
                                continue
                            for read in ast.walk(loop):
                                if not (
                                    _method(read, "get", 2)
                                    and _name(read.func.value, receiver)
                                    and isinstance(read.args[0], ast.Constant)
                                    and isinstance(read.args[0].value, str)
                                    and read.args[0].value in fields
                                    and read.lineno > stmt.lineno
                                ):
                                    continue
                                selector = read.args[0].value
                                result[
                                    (
                                        graph.nodes[caller].path,
                                        read.lineno,
                                        read.col_offset + 1,
                                        receiver,
                                        selector,
                                    )
                                ] = {
                                    "status": "SOURCE_BOUND_STORAGE_PROTOCOL_OBSERVATION",
                                    "producer_writes": rows,
                                    "query": _source(graph, symbol, request),
                                    "projection": sorted(
                                        item.value for item in projection.elts
                                    ),
                                    "projected_writer_common_fields": sorted(fields),
                                    "normal_hits_returns": [
                                        _source(graph, symbol, ret) for ret in returns
                                    ],
                                    "consumer_call": _source(graph, caller, call),
                                    "consumer_read": _source(graph, caller, read),
                                    "selector": selector,
                                    "default_expression": ast.unparse(read.args[1]),
                                    "consumer_conditions": _fallback_consumers(
                                        graph, caller, loop, read
                                    ),
                                    "default_role": "POTENTIAL_MISSING_FIELD_MASK",
                                    "business_obligation": "UNKNOWN_EXTERNAL_DATA_AND_EFFECTS",
                                }
    return result
