"""局部字典桶的整数来源：复用 AST 与词法调用身份，限定于无逃逸的自建容器。"""

from __future__ import annotations

import ast

from .facts import ModuleFacts
from .state_boundary_rules import resolve_lexical_call_identity


_INT = frozenset({"int"})


def integer_bucket_origins(
    facts: ModuleFacts,
    function: ast.FunctionDef | ast.AsyncFunctionDef,
    call: ast.Call,
    parents: dict[ast.AST, ast.AST],
) -> tuple[int, ...]:
    """识别遍历自建整数桶时的冗余整数转换。
    Args:
        facts: 包含函数源码与符号信息的模块事实。
        function: 正在检查的函数定义。
        call: 候选的整数转换调用。
        parents: AST 节点到其直接父节点的映射。

    Returns:
        可证明冗余转换的位置行号；无法确认时返回空元组。
    """
    if (
        len(call.args) != 1
        or call.keywords
        or not isinstance(call.args[0], ast.Name)
        or resolve_lexical_call_identity(call, facts, parents, _INT) != "builtins.int"
    ):
        return ()
    comp = parents.get(call)
    if not isinstance(comp, (ast.GeneratorExp, ast.ListComp, ast.SetComp)):
        return ()
    if comp.elt is not call or len(comp.generators) != 1:
        return ()
    generator = comp.generators[0]
    if (
        generator.ifs
        or generator.is_async
        or not isinstance(generator.target, ast.Name)
        or generator.target.id != call.args[0].id
        or not isinstance(generator.iter, ast.Name)
    ):
        return ()
    bucket_value = generator.iter.id
    cursor: ast.AST = comp
    while cursor in parents and not isinstance(cursor, (ast.For, ast.AsyncFor)):
        cursor = parents[cursor]
        if isinstance(
            cursor, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
        ):
            return ()
    if not isinstance(cursor, ast.For) or cursor not in function.body:
        return ()
    loop = cursor
    if (
        not isinstance(loop.target, ast.Tuple)
        or len(loop.target.elts) != 2
        or not isinstance(loop.target.elts[1], ast.Name)
        or loop.target.elts[1].id != bucket_value
        or not isinstance(loop.iter, ast.Call)
        or loop.iter.args
        or loop.iter.keywords
        or not isinstance(loop.iter.func, ast.Attribute)
        or loop.iter.func.attr != "items"
        or not isinstance(loop.iter.func.value, ast.Name)
    ):
        return ()
    bucket = loop.iter.func.value
    nodes = tuple(ast.walk(function))
    if any(
        isinstance(node, (ast.Global, ast.Nonlocal))
        and {bucket.id, bucket_value}.intersection(node.names)
        for node in nodes
    ):
        return ()
    # 只接受本地桶和遍历值的完整使用集合。任一别名、写入、逃逸或额外读取均开放。
    if any(
        isinstance(node, ast.Name)
        and node.id == bucket_value
        and node is not generator.iter
        and node is not loop.target.elts[1]
        for node in nodes
    ):
        return ()
    initializers = []
    for statement in function.body[: function.body.index(loop)]:
        if isinstance(statement, ast.AnnAssign):
            target, value = statement.target, statement.value
        elif isinstance(statement, ast.Assign) and len(statement.targets) == 1:
            target, value = statement.targets[0], statement.value
        else:
            continue
        if (
            isinstance(target, ast.Name)
            and target.id == bucket.id
            and isinstance(value, ast.Dict)
            and not value.keys
        ):
            initializers.append((statement, target))
    if len(initializers) != 1:
        return ()
    initialization, initial_name = initializers[0]
    origins = []
    for node in nodes:
        if (
            not isinstance(node, ast.Name)
            or node.id != bucket.id
            or node in (bucket, initial_name)
        ):
            continue
        attr = parents.get(node)
        setup = parents.get(attr)
        append_attr = parents.get(setup)
        append = parents.get(append_attr)
        if not (
            isinstance(attr, ast.Attribute)
            and attr.value is node
            and attr.attr == "setdefault"
            and isinstance(setup, ast.Call)
            and setup.func is attr
            and len(setup.args) == 2
            and not setup.keywords
            and isinstance(setup.args[1], ast.List)
            and not setup.args[1].elts
            and isinstance(append_attr, ast.Attribute)
            and append_attr.value is setup
            and append_attr.attr == "append"
            and isinstance(append, ast.Call)
            and append.func is append_attr
            and len(append.args) == 1
            and not append.keywords
            and isinstance(append.args[0], ast.Call)
            and len(append.args[0].args) == 1
            and not append.args[0].keywords
            and resolve_lexical_call_identity(append.args[0], facts, parents, _INT)
            == "builtins.int"
            and initialization.lineno < append.lineno < loop.lineno
        ):
            return ()
        statement = parents.get(append)
        if not isinstance(statement, ast.Expr):
            return ()
        # 不把嵌套函数、类或表达式的写入当成本函数的顺序写入。
        while statement not in function.body:
            statement = parents.get(statement)
            if not isinstance(statement, (ast.For, ast.If)):
                return ()
        if (
            not function.body.index(initialization)
            < function.body.index(statement)
            < function.body.index(loop)
        ):
            return ()
        origins.append(append.args[0].lineno)
    return tuple(sorted(origins))
