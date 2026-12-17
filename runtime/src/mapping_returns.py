"""Share closed Python return shapes between Audit and variable traces."""

import ast
import hashlib
from dataclasses import replace
from functools import lru_cache

from .typed_guard_flow import presence_witnesses
from .source_call_contracts import source_parameter_bindings
from .typed_producer_contract import normal_literal_fields


def return_shape(declaration):
    """计算已闭合的正常返回路径上的必有字段和可选字段。

    Args:
        declaration: 通过源码位置绑定的 Python 函数定义。

    Returns:
        返回字段的交集、差集及出口行号。存在开放出口或装饰器时返回 None。
    """
    if declaration.decorator_list:
        return None
    exits = normal_literal_fields(declaration)
    if not exits:
        return None
    fields = [keys for _, keys in exits]
    required = frozenset.intersection(*fields)
    return {
        "required": sorted(required),
        "optional": sorted(frozenset.union(*fields) - required),
        "return_lines": sorted({line for line, _ in exits}),
    }


def _read_origin(read, parents):
    """Accept direct calls and fresh local values with no intervening effects."""
    if (
        len(read.args) != 2
        or not isinstance(read.args[0], ast.Constant)
        or read.keywords
        or not isinstance(read.args[1], ast.Constant)
    ):
        return None
    receiver = read.func.value
    if isinstance(receiver, ast.Call):
        return receiver
    statement = parents[read]
    if not isinstance(receiver, ast.Name) or not isinstance(statement, ast.Return):
        return None
    owner = parents[statement]
    if not isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return None
    index = owner.body.index(statement)
    if not index:
        return None
    if any(
        isinstance(n, (ast.Global, ast.Nonlocal)) and receiver.id in n.names
        for n in ast.walk(owner)
    ):
        return None
    key = read.args[0].value
    for prior in reversed(owner.body[:index]):
        if isinstance(prior, ast.Assign) and len(prior.targets) == 1:
            target = prior.targets[0]
        elif isinstance(prior, ast.AnnAssign):
            target = prior.target
        else:
            continue
        if not isinstance(target, ast.Name) or target.id != receiver.id:
            continue
        if not isinstance(prior.value, ast.Call):
            return None
        # A synthetic presence token traces this specific assignment. Its
        # selector is checked against the real producer exits before use.
        origins = presence_witnesses(
            owner,
            {receiver.id},
            mapping_calls=True,
            producer_assignments={prior: (receiver.id, frozenset({key}))},
        )
        if (
            origins.get((read.lineno, read.col_offset, receiver.id, key))
            == -prior.lineno
        ):
            return prior.value
        return None
    return None


def _module_writes(tree):
    """Count lexical bindings, including replacements after a function definition."""
    from collections import Counter

    names = Counter()
    pending = list(tree.body)
    while pending:
        part = pending.pop()
        if isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names[part.name] += 1
            continue
        match part:
            case ast.alias():
                names[part.asname or part.name.split(".")[0]] += 1
            case ast.Name(ctx=ast.Store() | ast.Del()):
                names[part.id] += 1
            case ast.ExceptHandler() | ast.MatchAs() | ast.MatchStar():
                names[part.name] += 1
            case ast.MatchMapping():
                names[part.rest] += 1
        pending.extend(ast.iter_child_nodes(part))
    for part in ast.walk(tree):
        if isinstance(part, ast.Global):
            names.update(part.names)
    return names


def _resolve(graph, path, read, shape, writes):
    """Require a unique unmodified module function and valid argument binding."""
    parents = graph.source_parents(path)
    call = _read_origin(read, parents)
    if call is None:
        return None
    root = call.func
    if isinstance(root, ast.Attribute):
        root = root.value
    if (
        not isinstance(root, ast.Name)
        or writes(path)[root.id] != 1
        or writes(path)["*"]
    ):
        return None
    target = graph.source_unique_call_target(call)
    if target is None:
        return None
    producer = graph.nodes[target].path
    decl = graph.source_callable_declaration(target)
    unit = graph.snapshot.units[path]
    if decl is None or decl not in graph.snapshot.units[producer].tree.body:
        return None
    if writes(producer)[decl.name] != 1 or writes(producer)["*"]:
        return None
    owner = parents[call]
    while not isinstance(owner, ast.Module):
        if isinstance(
            owner,
            (
                ast.Lambda,
                ast.comprehension,
                ast.ListComp,
                ast.DictComp,
                ast.SetComp,
                ast.GeneratorExp,
                ast.ClassDef,
            ),
        ):
            return None
        if isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef)):
            from .typed_receiver_graph import function_binding_writes

            if function_binding_writes(owner)[root.id] or any(
                arg.arg == root.id
                for arg in ast.walk(owner.args)
                if isinstance(arg, ast.arg)
            ):
                return None
        owner = parents[owner]
    summary = shape(target)
    if (
        summary is None
        or source_parameter_bindings(decl, call, unit.source, unit.tree)["status"]
        != "COMPLETE"
    ):
        return None
    return {**summary, "producer": target, "call_line": call.lineno}


def classify_returns(findings, graph):
    """沿唯一调用边复核待审的字典常量键读取。

    Args:
        findings: 当前快照中的规则发现。
        graph: 当前仓库的关系图，包含调用边和解析后的源码。

    Yields:
        必有字段的冗余默认值、仍需语义审阅的读取以及其他不相关发现。
    """

    @lru_cache(None)
    def writes(path):
        """Index each referenced module once per audit.

        Args:
            path: 当前快照中被引用的模块路径。

        Returns:
            模块级写入次数，用于排除同名重绑定。
        """
        return _module_writes(graph.snapshot.units[path].tree)

    @lru_cache(None)
    def shape(target):
        """Summarize one resolved producer for all consumers.

        Args:
            target: 关系图中的唯一生产者标识。

        Returns:
            带源码摘要的字段证明，开放出口返回 None。
        """
        declaration = graph.source_callable_declaration(target)
        summary = return_shape(declaration)
        if summary is None:
            return None
        path = graph.nodes[target].path
        return {
            **summary,
            "path": path,
            "source_sha256": hashlib.sha256(
                graph.snapshot.units[path].source.encode()
            ).hexdigest(),
        }

    @lru_cache(None)
    def reads(path):
        """Reuse original AST nodes at the reported byte columns.

        Args:
            path: 读取字段的源码相对路径。

        Returns:
            按行与字节列索引的调用，链式调用起点冲突时记为 None。
        """
        index = {}
        for n in graph.source_parents(path):
            if (
                isinstance(n, ast.Call)
                and isinstance(n.func, ast.Attribute)
                and n.func.attr == "get"
            ):
                position = (n.lineno, n.col_offset + 1)
                # Chained calls share their first byte; a position is not a unique binding.
                index[position] = None if position in index else n
        return index

    for row in findings:
        if (
            row.code != "QG026"
            or not row.evidence["selector"]
            or row.path not in graph.snapshot.units
        ):
            yield row
            continue
        read = reads(row.path).get((row.line, row.column))
        result = _resolve(graph, row.path, read, shape, writes) if read else None
        key = row.evidence["selector"]
        if result is None or key not in result["required"]:
            if result is None or key not in result["optional"]:
                yield row
            continue
        yield replace(
            row,
            code="QG004",
            confidence="high",
            severity="warning",
            message="生产者所有正常返回路径均提供该字段，读取时仍使用默认值。",
            suggestion="核对生产者返回路径后直接索引必有字段。",
            evidence={
                "confirmed_mapping": True,
                "contract_ownership": "internal_formal",
                "requiredness": "REQUIRED",
                "receiver": row.evidence["receiver"],
                "selector": key,
                "explicit_default": True,
                "producer_output_contract": result,
            },
        )
