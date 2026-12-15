"""C++ 源码合同。仅对封闭的文件内自由函数生成候选，开放接口只记录边界。"""

from __future__ import annotations

import hashlib
from pathlib import Path

from .config import is_test_path
from .model import Finding
from .syntax_projection import offline_parser
from .topology_policy import ephemeral_helper_candidate, symbol_usage_evidence
from .topology_facts import Visibility


def _nodes(root):
    pending = [root]
    while pending:
        node = pending.pop()
        yield node
        pending.extend(reversed(node.named_children))


def _defaults(declarator):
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
    """返回独立的源码审阅项及开放边界，不改变编译覆盖状态。"""
    from .cpp_topology import _source_call_inventory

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
            graph = _source_call_inventory(path, source, root)
        if graph is None:
            observations.extend(_observe_open(path, root))
        else:
            findings.extend(_local_candidates(path, source, root, graph, config))
    return findings, observations
