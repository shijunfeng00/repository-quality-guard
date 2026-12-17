"""从同源 Graph 观察配置归一化与请求覆盖的业务权威冲突候选。"""

from __future__ import annotations

import ast
import hashlib
from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .model import Finding
from .policy_common import all_parameters, direct_body_nodes, function_returns
from .source_call_contracts import source_function_signature
from .typed_receiver_graph import function_binding_writes, instance_receiver_name
from .state_boundary_rules import resolve_lexical_expression_identity

if TYPE_CHECKING:
    from .relation_graph import RepositoryRelationGraph


@dataclass(frozen=True, slots=True)
class _UniformMode:
    """保存由构造形参经归一化建立的同值字段和实际模式条件。"""

    field: str
    parameter: str
    normalizer: str
    constructor_line: int
    return_line: int
    keys: tuple[str, ...]
    condition: str
    type_names: frozenset[str]


def _name(node, name: str) -> bool:
    """检查同一词法名称。"""
    return isinstance(node, ast.Name) and node.id == name


def _member(node, receiver: str) -> str | None:
    """只提取当前接收者的直接字段。"""
    if isinstance(node, ast.Attribute) and _name(node.value, receiver):
        return node.attr
    return None


def _literal_subscript(node, receiver: str) -> str | None:
    """提取同一 Mapping 的字面键访问。"""
    if (
        isinstance(node, ast.Subscript)
        and _name(node.value, receiver)
        and isinstance(node.slice, ast.Constant)
        and isinstance(node.slice.value, str)
    ):
        return node.slice.value
    return None


def _assignment(node):
    """投影单目标普通赋值，保留其他赋值形态的未知边界。"""
    if isinstance(node, ast.Assign) and len(node.targets) == 1:
        return node.targets[0], node.value
    if isinstance(node, ast.AnnAssign) and node.value is not None:
        return node.target, node.value
    return None, None


def _type_checks(test, parameter, tree, parents):
    """读取合取条件中的正向类型检查，不将否定或析取当作蕴含。"""
    if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.And):
        return frozenset().union(
            *(_type_checks(p, parameter, tree, parents) for p in test.values)
        )
    if (
        isinstance(test, ast.Call)
        and resolve_lexical_expression_identity(
            test.func, test, tree, parents, frozenset({"isinstance"})
        )
        == "builtins.isinstance"
        and len(test.args) == 2
        and not test.keywords
        and _name(test.args[0], parameter)
        and isinstance(test.args[1], ast.Name)
    ):
        name = test.args[1].id
        identity = resolve_lexical_expression_identity(
            test.args[1],
            test,
            tree,
            parents,
            frozenset(
                {"int", "str", "float", "bool", "list", "tuple", "dict", "set", "bytes"}
            ),
        )
        return frozenset({name}) if identity == f"builtins.{name}" else frozenset()
    return frozenset()


def _conditions(node, parents, owner):
    """取得真正包含该语句的正向条件，不根据文本行号推断控制流。"""
    current = node
    result = []
    while current is not owner:
        parent = parents[current]
        if isinstance(parent, ast.If) and current in parent.body:
            result.append(parent.test)
        current = parent
    return result


def _uniform_modes(graph, constructor, receiver, owner_id):
    """沿实际 Graph 调用取得归一化的同值与不同值返回形状。"""
    parameters = {arg.arg for arg in all_parameters(constructor)} - {receiver}
    path = graph.nodes[owner_id].path
    parents = graph.source_parents(path)
    tree = graph.snapshot.units[path].tree
    for stmt in constructor.body:
        field_node, call = _assignment(stmt)
        field = _member(field_node, receiver)
        if (
            field is None
            or not isinstance(call, ast.Call)
            or len(call.args) != 1
            or call.keywords
            or not isinstance(call.args[0], ast.Name)
            or call.args[0].id not in parameters
            or function_binding_writes(constructor)[call.args[0].id]
        ):
            continue
        target = graph.source_unique_call_target(call)
        if (
            target is None
            or graph.nodes[target].path != path
            or graph.nodes[target].owner != graph.nodes[owner_id].owner
        ):
            continue
        normalizer = graph.source_callable_declaration(target)
        if normalizer is None:
            continue
        signature = source_function_signature(normalizer)
        if len(signature.parameters) != 1:
            continue
        formal = next(iter(signature.parameters))
        if function_binding_writes(normalizer)[formal]:
            continue
        returns = [
            r for r in function_returns(normalizer) if isinstance(r.value, ast.Dict)
        ]
        # 一个均一形状和另一个同键非均一形状：只证明结构上的模式分歧。
        shapes = []
        for row in returns:
            mapping = row.value
            if not all(
                isinstance(k, ast.Constant) and isinstance(k.value, str)
                for k in mapping.keys
            ):
                continue
            keys = tuple(sorted(k.value for k in mapping.keys))
            if len(set(keys)) < 2 or len(keys) != len(set(keys)):
                continue
            shapes.append((row, keys, all(_name(v, formal) for v in mapping.values)))
        for row, keys, uniform in shapes:
            if not uniform or not any(k == keys and not u for _, k, u in shapes):
                continue
            conditions = _conditions(row, parents, normalizer)
            types = frozenset().union(
                *(_type_checks(c, formal, tree, parents) for c in conditions)
            )
            if types:
                yield _UniformMode(
                    field,
                    call.args[0].id,
                    target,
                    stmt.lineno,
                    row.lineno,
                    keys,
                    " and ".join(ast.unparse(c) for c in conditions),
                    types,
                )


def _startup_producers(graph, methods, receiver, mode):
    """关联由均一配置字段派生、实际经正常返回公开的生产函数。"""
    for method_id, method in methods:
        if (
            instance_receiver_name(method) != receiver
            or function_binding_writes(method)[receiver]
        ):
            continue
        for stmt in direct_body_nodes(method):
            target_node, call = _assignment(stmt)
            if not isinstance(target_node, ast.Name) or not isinstance(call, ast.Call):
                continue
            if function_binding_writes(method)[target_node.id] != 1:
                continue
            if not any(
                isinstance(arg, ast.Subscript)
                and _member(arg.value, receiver) == mode.field
                for arg in call.args
            ):
                continue
            target = graph.source_unique_call_target(call)
            if target is None:
                continue
            returned = any(
                _name(r.value, target_node.id)
                or (
                    isinstance(r.value, ast.Tuple)
                    and any(_name(v, target_node.id) for v in r.value.elts)
                )
                for r in function_returns(method)
            )
            if returned:
                yield target, method_id, stmt.lineno


def _request_merges(graph, method, producer, path):
    """沿同一词法 owner 的定义索引反向追踪请求字段写回。"""
    parameters = {arg.arg for arg in all_parameters(method)}
    statements = direct_body_nodes(method)
    writes = function_binding_writes(method)
    tree = graph.snapshot.units[path].tree
    parents = graph.source_parents(path)
    bindings = defaultdict(list)
    updates = defaultdict(list)
    stores = []
    for stmt in statements:
        destination, value = _assignment(stmt)
        if isinstance(destination, ast.Name):
            bindings[destination.id].append((stmt, value))
        elif isinstance(destination, ast.Subscript) and isinstance(
            destination.value, ast.Name
        ):
            stores.append((stmt, destination, value))
        if (
            isinstance(stmt, ast.Call)
            and isinstance(stmt.func, ast.Attribute)
            and stmt.func.attr == "update"
            and isinstance(stmt.func.value, ast.Name)
            and len(stmt.args) == 1
            and isinstance(stmt.args[0], ast.Name)
            and not stmt.keywords
        ):
            updates[stmt.func.value.id].append(stmt)

    def is_dict_copy(value):
        """复用既有词法绑定，认证实际 dict 复制及单一名称来源。
        Args:
            value: 待检查的 AST 表达式。

        Returns:
            认证为字典复制时返回 True，否则返回 False。
        """
        return (
            isinstance(value, ast.Call)
            and len(value.args) == 1
            and not value.keywords
            and isinstance(value.args[0], ast.Name)
            and resolve_lexical_expression_identity(
                value.func, value, tree, parents, frozenset({"dict"})
            )
            == "builtins.dict"
        )

    def unique_binding(name):
        """重新赋值或多个路径写入保持未知。
        Args:
            name: 待解析的词法变量名。

        Returns:
            唯一绑定及其事实，无法唯一确认时返回空值。
        """
        if writes[name] == 1 and len(bindings[name]) == 1:
            return bindings[name][0]
        return None, None

    for store, destination, value in stores:
        output = destination.value.id
        key = _literal_subscript(destination, output)
        if key is None or not isinstance(value, ast.Name):
            continue
        initial, copy = unique_binding(output)
        if initial not in method.body or not is_dict_copy(copy):
            continue
        parameter = copy.args[0].id
        if (
            parameter not in parameters
            or writes[parameter]
            or not any(_name(r.value, output) for r in function_returns(method))
        ):
            continue
        merged = value.id
        for copied, clone in bindings[merged]:
            if not is_dict_copy(clone):
                continue
            read, access = unique_binding(clone.args[0].id)
            if _literal_subscript(access, output) != key:
                continue
            for update in updates[merged]:
                derive, call = unique_binding(update.args[0].id)
                if (
                    not isinstance(call, ast.Call)
                    or graph.source_unique_call_target(call) != producer
                ):
                    continue
                if (
                    initial.lineno
                    < derive.lineno
                    <= read.lineno
                    < copied.lineno
                    < update.lineno
                    < store.lineno
                ):
                    yield (
                        initial,
                        parameter,
                        output,
                        derive,
                        read,
                        copied,
                        update,
                        store,
                        key,
                    )


def _guarded_mode(graph, method, receiver, mode, constructor, merge, path, methods):
    """核对同源模式字段的拒绝入口与合并前终止；只记录结构候选。"""
    initial, _, output, _, _, _, _, store, key = merge
    fields = set()
    parents = graph.source_parents(path)
    tree = graph.snapshot.units[path].tree
    for stmt in constructor.body:
        field_node, value = _assignment(stmt)
        field = _member(field_node, receiver)
        if (
            field is None
            or not isinstance(value, ast.Call)
            or not _type_checks(value, mode.parameter, tree, parents) & mode.type_names
        ):
            continue
        writes = sum(
            1
            for _, member in methods
            for node in direct_body_nodes(member)
            if isinstance(node, ast.Attribute)
            and isinstance(node.ctx, (ast.Store, ast.Del))
            and _member(node, instance_receiver_name(member)) == field
        )
        if writes == 1:
            fields.add(field)
    for field in fields:
        rejected = None
        for stmt in method.body:
            if (
                not isinstance(stmt, ast.If)
                or not isinstance(stmt.test, ast.BoolOp)
                or not isinstance(stmt.test.op, ast.And)
                or not stmt.body
                or not isinstance(stmt.body[0], ast.Raise)
            ):
                continue
            if len(stmt.test.values) != 2 or not any(
                _member(p, receiver) == field for p in stmt.test.values
            ):
                continue
            if not initial.lineno < stmt.lineno < store.lineno:
                continue
            if any(
                isinstance(p, ast.Compare)
                and len(p.ops) == 1
                and isinstance(p.ops[0], ast.In)
                and isinstance(p.left, ast.Constant)
                and p.left.value == key
                and _name(p.comparators[0], output)
                for p in stmt.test.values
            ):
                rejected = stmt.lineno
        current = store
        while current is not method:
            parent = parents[current]
            for _, siblings in ast.iter_fields(parent):
                if not isinstance(siblings, list) or current not in siblings:
                    continue
                for previous in siblings[: siblings.index(current)]:
                    if (
                        isinstance(previous, ast.If)
                        and _member(previous.test, receiver) == field
                        and len(previous.body) == 1
                        and isinstance(previous.body[0], ast.Return)
                        and _name(previous.body[0].value, output)
                        and rejected is not None
                    ):
                        return {
                            "mode_field": field,
                            "reject_line": rejected,
                            "return_line": previous.lineno,
                        }
            current = parent
    return None


def configuration_authority_findings(
    graph: RepositoryRelationGraph, selected_paths
) -> list[Finding]:
    """给出请求覆盖均一配置模式的 QG145 业务审阅候选；不推断配置授权。
    Args:
        graph: 当前仓库的调用及依赖关系图。
        selected_paths: 本次审计选中的仓库相对路径。

    Returns:
        符合该候选条件的 Finding 列表。
    """
    classes = defaultdict(list)
    for symbol, node in graph.nodes.items():
        if node.path not in selected_paths or node.kind != "method":
            continue
        method = graph.source_callable_declaration(symbol)
        if method is not None:
            classes[node.path, node.owner].append((symbol, method))
    findings = []
    for (path, _), methods in classes.items():
        constructors = [(i, m) for i, m in methods if m.name == "__init__"]
        if len(constructors) != 1:
            continue
        constructor_id, constructor = constructors[0]
        args = constructor.args.posonlyargs + constructor.args.args
        if not args:
            continue
        receiver = args[0].arg
        for mode in _uniform_modes(graph, constructor, receiver, constructor_id):
            for producer, startup, startup_line in _startup_producers(
                graph, methods, receiver, mode
            ):
                for symbol, method in methods:
                    if (
                        instance_receiver_name(method) != receiver
                        or function_binding_writes(method)[receiver]
                    ):
                        continue
                    for merge in _request_merges(graph, method, producer, path):
                        (
                            initial,
                            parameter,
                            output,
                            derive,
                            read,
                            copied,
                            update,
                            store,
                            key,
                        ) = merge
                        if (
                            _guarded_mode(
                                graph,
                                method,
                                receiver,
                                mode,
                                constructor,
                                merge,
                                path,
                                methods,
                            )
                            is not None
                        ):
                            continue
                        findings.append(
                            Finding(
                                code="QG145",
                                severity="warning",
                                confidence="medium",
                                path=path,
                                line=store.lineno,
                                column=store.col_offset + 1,
                                symbol=graph.nodes[symbol].qualname,
                                message=f"请求参数 {parameter} 的字段 {key} 与同值配置模式共享生产者，需核实覆盖权威。",
                                suggestion="核对明确的配置/请求业务合同；固定模式与允许请求覆盖的模式分别验证，保留合法请求消费者。",
                                evidence={
                                    "parameter": parameter,
                                    "semantic_review_required": True,
                                    "semantic_review_question": "Q2,Q6",
                                    "semantic_review_kind": "configuration_authority_review",
                                    "quality_claim": "UNRESOLVED",
                                    "parameter_removal": "NOT_PROVEN",
                                    "configuration_authority": "UNKNOWN",
                                    "unproven_obligation": "业务是否允许请求覆盖、动态派发和完整可达性",
                                    "configuration_authority_contract": {
                                        "scope": "OBSERVED_SOURCE_STRUCTURE_NOT_PATH_PROOF",
                                        "constructor": constructor_id,
                                        "constructor_line": mode.constructor_line,
                                        "configuration_parameter": mode.parameter,
                                        "configuration_field": mode.field,
                                        "normalizer": mode.normalizer,
                                        "uniform_return_line": mode.return_line,
                                        "uniform_keys": list(mode.keys),
                                        "mode_condition": mode.condition,
                                        "startup_owner": startup,
                                        "startup_line": startup_line,
                                        "producer": producer,
                                        "request_owner": symbol,
                                        "request_copy_line": initial.lineno,
                                        "request_field": key,
                                        "derive_line": derive.lineno,
                                        "read_line": read.lineno,
                                        "copy_line": copied.lineno,
                                        "update_line": update.lineno,
                                        "write_line": store.lineno,
                                        "source_sha256": hashlib.sha256(
                                            graph.snapshot.units[path].source.encode()
                                        ).hexdigest(),
                                        "unproven_obligation": "业务是否允许请求覆盖、动态派发和完整可达性",
                                    },
                                },
                            )
                        )
    return list(
        {
            (row.path, row.line, row.symbol, row.message): row for row in findings
        }.values()
    )
