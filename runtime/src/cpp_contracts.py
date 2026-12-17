"""C++ 源码合同。仅对封闭的文件内自由函数生成候选，开放接口只记录边界。"""

from __future__ import annotations

import hashlib
from pathlib import Path

from .config import is_test_path
from .model import Finding
from .syntax_projection import offline_parser
from .topology_policy import ephemeral_helper_candidate, symbol_usage_evidence
from .topology_facts import (
    OwnerFact,
    OwnerKind,
    RepositoryTopology,
    SymbolFact,
    UsageEdge,
    UsageKind,
    Visibility,
)


def _direct_body_calls(path, bodies, symbols):
    """Collect unambiguous direct calls in the provider's original traversal order."""
    edges = []
    statements = (
        (name, statement)
        for name, body in bodies.items()
        for statement in body.named_children
    )
    for name, statement in statements:
        pending = [statement]
        seen_call = False
        while pending:
            node = pending.pop()
            if node.type.startswith("preproc_") or node.type in {
                "lambda_expression",
                "qualified_identifier",
                "field_expression",
            }:
                return None
            if node.type == "identifier" and node.text.decode() in symbols:
                parent = node.parent
                if (
                    seen_call
                    or parent.type != "call_expression"
                    or parent.child_by_field_name("function") != node
                ):
                    return None
                seen_call = True
                line, column = node.start_point
                edges.append(
                    UsageEdge(
                        symbols[name].symbol_id,
                        symbols[node.text.decode()].symbol_id,
                        UsageKind.DIRECT_CALL,
                        Path(path),
                        line + 1,
                        column=column + 1,
                    )
                )
            pending.extend(node.named_children)
    return edges


def source_call_inventory(
    path: str, source: bytes, root=None
) -> RepositoryTopology | None:
    """只枚举无预处理、无重载的独立自由函数。每条边还须通过原生绑定复核。

    Args:
        path: 相对源码路径。
        source: C++ 文件字节。
        root: 可复用的 Tree-sitter 根节点。

    Returns:
        简单函数调用拓扑，证据不足时为 None。
    """
    if root is None:
        _, parser = offline_parser("cpp", path)
        root = parser.parse(source).root_node
    if root.has_error:
        return None
    owner = OwnerFact(path, "cpp", OwnerKind.MODULE, Path(path), 1)
    symbols = {}
    bodies = {}
    for node in root.named_children:
        if node.type == "comment":
            continue
        if node.type != "function_definition":
            return None
        decl = node.child_by_field_name("declarator")
        body = node.child_by_field_name("body")
        if decl is None or decl.type != "function_declarator" or body is None:
            return None
        identifier = decl.child_by_field_name("declarator")
        if identifier is None or identifier.type != "identifier":
            return None
        name = identifier.text.decode()
        if name in symbols:
            return None
        private = any(
            child.type == "storage_class_specifier" and child.text == b"static"
            for child in node.named_children
        )
        start = node.start_point[0] + 1
        end = node.end_point[0] + 1
        symbols[name] = SymbolFact(
            f"{path}::{name}",
            "cpp",
            "function",
            path,
            OwnerKind.MODULE,
            Visibility.INTERNAL if private else Visibility.PUBLIC,
            Path(path),
            start,
            end,
            end - start + 1,
            name=name,
            qualname=name,
            exported=not private,
        )
        bodies[name] = body
    # 参数遮蔽和默认表达式中的引用都破坏“仅由函数体调用”的前提。
    for body in bodies.values():
        decl = body.parent.child_by_field_name("declarator")
        parameters = decl.child_by_field_name("parameters")
        if parameters is None or body.type != "compound_statement":
            return None
        pending = [parameters]
        while pending:
            node = pending.pop()
            if node.type.startswith("preproc_") or (
                node.type == "identifier" and node.text.decode() in symbols
            ):
                return None
            pending.extend(node.named_children)
    edges = _direct_body_calls(path, bodies, symbols)
    if edges is None:
        return None
    return RepositoryTopology(tuple(symbols.values()), (owner,), tuple(edges))


def _nodes(root):
    """按树结构顺序迭代根节点及其全部后代。
    Args:
        root: 遍历的 Tree-sitter 根节点。

    Returns:
        逐个产出根节点和后代节点。
    """
    pending = [root]
    while pending:
        node = pending.pop()
        yield node
        pending.extend(reversed(node.named_children))


def _defaults(declarator):
    """从函数声明符中读取默认实参的参数位置。
    Args:
        declarator: Tree-sitter 函数声明符节点。

    Returns:
        默认实参对应的参数索引集合。
    """
    params = declarator.child_by_field_name("parameters")
    if params is not None:
        index = 0
        for param in params.named_children:
            if param.type == "comment":
                continue
            index += 1
            if param.type == "optional_parameter_declaration":
                yield index, param


def _dependent_forward(definition):
    """只观察模板参数限定的直接转发，不推断模板实例化目标。"""
    body = definition.child_by_field_name("body")
    if body is None or body.named_child_count != 1:
        return None
    statement = body.named_children[0]
    if statement.type != "return_statement" or not statement.named_children:
        return None
    call = statement.named_children[0]
    if call.type != "call_expression":
        return None
    target = call.child_by_field_name("function")
    if target is None or target.type != "qualified_identifier":
        return None
    scope = target.child_by_field_name("scope")
    parent = definition.parent
    while parent and scope:
        if parent.type == "template_declaration":
            params = parent.child_by_field_name("parameters")
            if params and any(
                item.type == "type_identifier" and item.text == scope.text
                for item in _nodes(params)
            ):
                return target.text.decode()
        parent = parent.parent
    return None


def _observe_open(path, root):
    """记录解析树中可见的函数声明及尚未闭合的观察边界。
    Args:
        path: 仓库内的源文件相对路径。
        root: 该文件的 Tree-sitter 语法树根节点。

    Returns:
        函数声明观察结果与开放边界的组合。
    """
    for node in _nodes(root):
        if node.type != "function_declarator" or node.has_error:
            continue
        name = node.child_by_field_name("declarator")
        if name is None:
            continue
        owner = node.parent
        if owner.type not in {
            "function_definition",
            "field_declaration",
            "declaration",
        }:
            continue
        for index, param in _defaults(node):
            yield dict(
                path=path,
                name=name.text.decode(),
                line=param.start_point[0] + 1,
                kind="open_default",
                parameter=index,
            )
        if owner.type == "function_definition" and not owner.has_error:
            target = _dependent_forward(owner)
            if target:
                yield dict(
                    path=path,
                    name=name.text.decode(),
                    line=name.start_point[0] + 1,
                    kind="dependent_forward",
                    target=target,
                )


def _local_candidates(path, source, root, topology, config):
    """文件内静态函数只在无逃逸且实参列表完整时参与判断。"""
    calls = {}
    for node in _nodes(root):
        if node.type != "call_expression":
            continue
        callee = node.child_by_field_name("function")
        args = node.child_by_field_name("arguments")
        if callee is None or args is None or callee.type != "identifier":
            return
        if any(arg.type == "parameter_pack_expansion" for arg in args.named_children):
            return
        calls.setdefault(callee.text.decode(), []).append(
            sum(arg.type != "comment" for arg in args.named_children)
        )
    definitions = {
        n.child_by_field_name("declarator")
        .child_by_field_name("declarator")
        .text.decode(): n
        for n in root.named_children
        if n.type == "function_definition"
    }
    digest = hashlib.sha256(source).hexdigest()
    for symbol in topology.symbols:
        arities = calls.get(symbol.name, [])
        if symbol.visibility != Visibility.INTERNAL or not arities:
            continue
        usage = symbol_usage_evidence(symbol, topology)
        if usage.direct_call_sites != len(arities):
            continue
        node = definitions[symbol.name]
        decl = node.child_by_field_name("declarator")
        if decl.child_by_field_name("declarator").text.decode() != symbol.name:
            continue
        params = decl.child_by_field_name("parameters")
        if params is None:
            continue
        count = sum(p.type != "comment" for p in params.named_children)
        defaults = list(_defaults(decl))
        if not all(count - len(defaults) <= n <= count for n in arities):
            continue
        evidence = dict(
            language="cpp",
            scope="static_free_function",
            call_arities=arities,
            source_sha256=digest,
        )
        if ephemeral_helper_candidate(
            "function", symbol.name, symbol.lines, usage, config, False
        ):
            yield Finding(
                code="QG001",
                severity="info",
                confidence="medium",
                path=path,
                line=symbol.line,
                column=1,
                symbol=symbol.symbol_id,
                message=f"内部短函数 {symbol.name} 仅观察到 {len(arities)} 次调用。",
                suggestion="复核是否具有独立职责。",
                evidence={**evidence, **usage.as_dict()},
            )
        for index, param in defaults:
            value = param.child_by_field_name("default_value")
            if value is None or value.type not in {
                "number_literal",
                "true",
                "false",
                "null",
            }:
                continue
            if min(arities) >= index:
                yield Finding(
                    code="QG247",
                    severity="info",
                    confidence="medium",
                    path=path,
                    line=param.start_point[0] + 1,
                    column=param.start_point[1] + 1,
                    symbol=symbol.symbol_id,
                    message=f"内部函数 {symbol.name} 的第 {index} 个默认值在当前文件中未被选用。",
                    suggestion="复核默认值的必要性，保留参数本身。",
                    evidence={
                        **evidence,
                        "parameter_index": index,
                        "explicit_calls": len(arities),
                        "omitted_calls": 0,
                        "status": "UNSELECTED_DEFAULT",
                    },
                )


def cpp_contracts(snapshot, config):
    """返回独立的源码审阅项及开放边界，不改变编译覆盖状态。
    Args:
        snapshot: 本次审计的不可变源码分析快照。
        config: 决定语言、文件范围和规则行为的有效配置。

    Returns:
        独立的 Finding 与观察边界集合，不改变编译覆盖结论。
    """

    findings, observations = [], []
    parser = None
    for path, unit in sorted(snapshot.language_units.items()):
        if unit.language != "cpp" or is_test_path(path, config.project_name):
            continue
        if parser is None:
            library, parser = offline_parser("cpp", path)
        source = unit.source.encode()
        root = parser.parse(source).root_node
        graph = None
        if Path(path).suffix.lower() in {".cpp", ".cc", ".cxx"}:
            graph = source_call_inventory(path, source, root)
        if graph is None:
            observations.extend(_observe_open(path, root))
        else:
            findings.extend(_local_candidates(path, source, root, graph, config))
    return findings, observations
