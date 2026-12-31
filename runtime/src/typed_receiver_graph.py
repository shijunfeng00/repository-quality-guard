"""Source-bound Python receiver candidates enriching the shared topology.

Declared/constructed receiver types establish *possible* calls, not runtime
MUST targets. No inference is made from bare method names or fallback values.
"""

from __future__ import annotations

import ast
from collections import Counter
from functools import lru_cache
from pathlib import Path

from .topology_facts import UsageEdge, UsageKind


def _local_calls(body, *, include_comprehension_bindings=True):
    """Collect calls and writes within one lexical callable, never nested owners."""

    class _Visitor(ast.NodeVisitor):
        """Read one lexical owner without entering nested callable bodies."""

        def __init__(self):
            """Prepare lexical call and reassignment evidence containers.

            Returns:
                None.
            """
            self.calls = []
            self.writes = Counter()

        def visit_FunctionDef(self, node):
            """记录嵌套函数声明和 nonlocal 写入，保留独立函数体的调用归属。
            Args:
                node: 当前作用域中的函数或异步函数 AST 节点。

            Returns:
                None；更新访问器的写入计数。
            """
            self.writes[node.name] += 1
            nonlocal_names = {
                name
                for part in ast.walk(node)
                if isinstance(part, ast.Nonlocal)
                for name in part.names
            }
            for part in ast.walk(node):
                if (
                    isinstance(part, ast.Name)
                    and isinstance(part.ctx, (ast.Store, ast.Del))
                    and part.id in nonlocal_names
                ):
                    self.writes[part.id] += 1
            for decorator in node.decorator_list:
                self.visit(decorator)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for default in (*node.args.defaults, *node.args.kw_defaults):
                    if default is not None:
                        self.visit(default)

        visit_AsyncFunctionDef = visit_FunctionDef
        visit_ClassDef = visit_FunctionDef

        def visit_Lambda(self, node):
            """访问 lambda 默认实参，不遍历其独立函数体。
            Args:
                node: 当前 lambda 表达式 AST 节点。

            Returns:
                None；访问并记录默认表达式中的调用。
            """
            for default in (*node.args.defaults, *node.args.kw_defaults):
                if default is not None:
                    self.visit(default)

        def visit_ListComp(self, node):
            """根据配置访问推导式迭代目标、迭代器和结果表达式。
            Args:
                node: 列表、集合、字典推导式或生成器表达式节点。

            Returns:
                None；收集当前词法域中的调用与写入。
            """
            for generator in node.generators:
                if include_comprehension_bindings:
                    self.visit(generator.target)
                self.visit(generator.iter)
                for condition in generator.ifs:
                    self.visit(condition)
            if isinstance(node, ast.DictComp):
                self.visit(node.key)
                self.visit(node.value)
            else:
                self.visit(node.elt)

        visit_SetComp = visit_ListComp
        visit_DictComp = visit_ListComp
        visit_GeneratorExp = visit_ListComp

        def visit_Import(self, node):
            """将 import 引入的本地名称记录为当前作用域写入。
            Args:
                node: 当前 import 语句 AST 节点。

            Returns:
                None；更新访问器的写入计数。
            """
            for alias in node.names:
                self.writes[alias.asname or alias.name.split(".")[0]] += 1

        def visit_ImportFrom(self, node):
            """将 from-import 引入的本地名称记录为当前作用域写入。
            Args:
                node: 当前 from-import 语句 AST 节点。

            Returns:
                None；更新访问器的写入计数。
            """
            for alias in node.names:
                self.writes[alias.asname or alias.name] += 1

        def visit_ExceptHandler(self, node):
            """记录异常目标名称，并访问处理器体内的表达式。
            Args:
                node: 当前异常处理器 AST 节点。

            Returns:
                None；更新写入计数并继续访问子节点。
            """
            if node.name:
                self.writes[node.name] += 1
            self.generic_visit(node)

        def visit_MatchAs(self, node):
            """记录模式匹配捕获到的名称，并访问其子模式。
            Args:
                node: 当前模式捕获 AST 节点。

            Returns:
                None；更新写入计数并继续访问子节点。
            """
            if node.name:
                self.writes[node.name] += 1
            self.generic_visit(node)

        visit_MatchStar = visit_MatchAs

        def visit_MatchMapping(self, node):
            """记录映射模式 rest 名称的绑定并访问键和值模式。
            Args:
                node: 当前映射模式 AST 节点。

            Returns:
                None；更新写入计数并继续访问子节点。
            """
            if node.rest:
                self.writes[node.rest] += 1
            self.generic_visit(node)

        def visit_Call(self, node):
            """Record all calls belonging to the current lexical owner.

            Args:
                node: Source-located call expression.

            Returns:
                None.
            """
            self.calls.append(node)
            self.generic_visit(node)

        def visit_Name(self, node):
            """Find receiver reassignments that invalidate a declared type.

            Args:
                node: Name expression with load, store or delete context.

            Returns:
                None.
            """
            if isinstance(node.ctx, (ast.Store, ast.Del)):
                self.writes[node.id] += 1

    visitor = _Visitor()
    for statement in body:
        visitor.visit(statement)
    return visitor.calls, visitor.writes


@lru_cache(maxsize=512)
def function_binding_writes(
    function: ast.FunctionDef | ast.AsyncFunctionDef,
) -> Counter[str]:
    """统计函数词法域内的绑定写入，供参数身份解析复用。
    Args:
        function: 要分析的函数或异步函数定义。

    Returns:
        每个绑定名称对应的写入次数，包含闭包中的 nonlocal 写入。
    """
    return _local_calls(function.body, include_comprehension_bindings=False)[1]


def declared_parameter_annotation(
    function: ast.FunctionDef | ast.AsyncFunctionDef,
    expression: ast.expr,
    parents: dict[ast.AST, ast.AST],
) -> ast.expr | None:
    """解析名称是否仍绑定到函数原始形参的注解。
    Args:
        function: 名称所属的函数或异步函数定义。
        expression: 使用该名称的 AST 表达式。
        parents: AST 节点到父节点的映射。

    Returns:
        原形参的注解；发生重绑定或作用域歧义时返回 None。
    """
    if not isinstance(expression, ast.Name):
        return None
    name = expression.id
    if function_binding_writes(function)[name]:
        return None
    child: ast.AST = expression
    inner: ast.AST | None = None
    current = parents.get(child)
    while current is not function:
        if current is None or isinstance(
            current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
        ):
            return None
        if isinstance(
            current, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
        ):
            first = current.generators[0]
            in_body = child is not first or inner is not first.iter
            if in_body and any(
                isinstance(part, ast.Name) and part.id == name
                for generator in current.generators
                for part in ast.walk(generator.target)
            ):
                return None
        inner, child, current = child, current, parents.get(current)
    return next(
        (
            arg.annotation
            for arg in (
                *function.args.posonlyargs,
                *function.args.args,
                *function.args.kwonlyargs,
            )
            if arg.arg == name
        ),
        None,
    )


DECLARED_BUILTIN_TYPES = frozenset(
    {
        "str",
        "bytes",
        "bytearray",
        "int",
        "float",
        "complex",
        "bool",
        "dict",
        "list",
        "tuple",
        "set",
        "frozenset",
        "object",
    }
)


def declared_builtin_type(tree: ast.Module, expression: ast.expr) -> str | None:
    """解析表达式根是否绑定到 Python 内置类型。
    Args:
        tree: 表达式所在模块的 AST。
        expression: 要解析的表达式节点。

    Returns:
        已确认的内置类型名称；其他绑定返回 None。
    """
    from .ast_utils import parent_nodes
    from .state_boundary_rules import resolve_lexical_expression_identity

    root = expression.value if isinstance(expression, ast.Subscript) else expression
    identity = resolve_lexical_expression_identity(
        root, expression, tree, parent_nodes(tree), DECLARED_BUILTIN_TYPES
    )
    if identity in {f"builtins.{name}" for name in DECLARED_BUILTIN_TYPES}:
        return identity.removeprefix("builtins.")
    return None


def builtin_contract_accepts(actual: str, formal: str) -> bool:
    """判断实际类型是否满足已支持的 Python 内置类型合同。
    Args:
        actual: 源码证据确定的实际类型名。
        formal: 形参声明要求的类型名。

    Returns:
        类型相同或属于已列出的子类型关系时返回 True。
    """
    return (
        actual == formal
        or formal == "object"
        or actual
        in {
            "int": {"bool"},
            "float": {"int", "bool"},
            "complex": {"float", "int", "bool"},
        }.get(formal, set())
    )


def _call_write_facts(function, call_cache):
    """Share one lexical traversal among projections of this authored callable."""
    if call_cache is None:
        return _local_calls(function.body)
    if function not in call_cache:
        call_cache[function] = _local_calls(function.body)
    return call_cache[function]


def declared_receiver_types(graph, owner, function, fields=None, call_cache=None):
    """Bind receivers only to their authored, lexically preceding definitions.

    Args:
        graph: 源代码关系图。
        owner: 声明所属的词法节点。
        function: 函数语法树。
        fields: 已知字段类型。
        call_cache: 可共享的调用和写入记录。

    Returns:
        局部调用、类型绑定及其生效行。
    """
    calls, writes = _call_write_facts(function, call_cache)
    types = {}
    bound_lines = {}
    fields = fields or {}
    args = function.args.posonlyargs + function.args.args + function.args.kwonlyargs
    for arg in args:
        if arg.annotation is None or writes[arg.arg]:
            continue
        class_id = graph.resolve_authored_class(
            owner.module, owner.node_id, arg.annotation
        )
        if class_id is not None:
            types[arg.arg] = class_id
            bound_lines[arg.arg] = 0
    for statement in function.body:
        if not isinstance(statement, (ast.Assign, ast.AnnAssign)):
            continue
        targets = (
            statement.targets
            if isinstance(statement, ast.Assign)
            else [statement.target]
        )
        if len(targets) != 1 or not isinstance(targets[0], ast.Name):
            continue
        variable = targets[0].id
        if writes[variable] != 1 or variable in types:
            continue
        value = statement.value
        if isinstance(statement, ast.AnnAssign) and statement.annotation is not None:
            class_id = graph.resolve_authored_class(
                owner.module, owner.node_id, statement.annotation
            )
        else:
            class_id = receiver_class(graph, owner, value, types, fields)
        if class_id is not None:
            types[variable] = class_id
            bound_lines[variable] = statement.end_lineno or statement.lineno
    return calls, types, bound_lines


def instance_receiver_name(function):
    """Return the declared instance receiver parameter, independent of its spelling.

    Python binds the instance to the first positional parameter of an instance
    method. ``self`` is a convention, not a language keyword. Static/class methods
    do not expose an instance receiver for this field-propagation analysis.

    Args:
        function: 待分析的方法声明。

    Returns:
        首个实例参数名，静态或类方法返回 None。
    """
    decorators = {
        name
        for decorator in function.decorator_list
        for name in (getattr(decorator, "id", None), getattr(decorator, "attr", None))
        if name
    }
    if decorators & {"staticmethod", "classmethod"}:
        return None
    parameters = function.args.posonlyargs + function.args.args
    return parameters[0].arg if parameters else None


def _field_receivers(graph, owner, class_node, injected=None, call_cache=None):
    """Resolve uniquely initialized receiver fields; later writes invalidate candidates."""
    constructors = [
        item
        for item in class_node.body
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
        and item.name == "__init__"
    ]
    if len(constructors) != 1:
        return {}
    constructor = constructors[0]
    receiver_name = instance_receiver_name(constructor)
    if receiver_name is None:
        return {}
    _, constructor_types, _ = declared_receiver_types(
        graph, owner, constructor, call_cache=call_cache
    )
    constructor_types.update(injected or {})
    written = {}
    for member in class_node.body:
        if not isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        member_receiver = instance_receiver_name(member)
        if member_receiver is None:
            continue
        for item in ast.walk(member):
            if not isinstance(item, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                continue
            targets = item.targets if isinstance(item, ast.Assign) else [item.target]
            for target in targets:
                if (
                    isinstance(target, ast.Attribute)
                    and isinstance(target.value, ast.Name)
                    and target.value.id == member_receiver
                ):
                    written.setdefault(target.attr, []).append(item)
    result = {}
    for statement in constructor.body:
        if not isinstance(statement, (ast.Assign, ast.AnnAssign)):
            continue
        targets = (
            statement.targets
            if isinstance(statement, ast.Assign)
            else [statement.target]
        )
        if len(targets) != 1 or not isinstance(targets[0], ast.Attribute):
            continue
        target = targets[0]
        if not isinstance(target.value, ast.Name) or target.value.id != receiver_name:
            continue
        if len(written[target.attr]) != 1:
            continue
        value = statement.value
        resolved = receiver_class(
            graph, owner, value, constructor_types, {}, receiver_name
        )
        if resolved is not None:
            result[target.attr] = resolved
    return result


def receiver_class(graph, owner, func, local, fields, receiver_name=None):
    """Resolve a local, initialized receiver field, or inline constructor.

    Args:
        graph: 源代码关系图。
        owner: 表达式所属节点。
        func: 接收者表达式。
        local: 已解析的局部变量类型。
        fields: 实例字段类型。
        receiver_name: 当前实例参数名。

    Returns:
        可证明的类标识，无法确定时为 None。
    """
    if isinstance(func, ast.Name):
        return local.get(func.id)
    if isinstance(func, ast.Call):
        return graph.resolve_authored_class(owner.module, owner.node_id, func.func)
    if (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and receiver_name is not None
        and func.value.id == receiver_name
    ):
        return fields.get(func.attr)
    return None


def _constructor_injection_types(
    graph, classes, methods, known_fields, call_cache, witnesses=None
):
    """Bind constructor parameters from explicit call sites with typed arguments.

    Args:
        graph: Source-bounded repository symbol resolver.
        classes: Authored class declarations keyed by class symbol ID.
        methods: Authored function declarations paired with their owner nodes.
        known_fields: First-pass constructor field type proofs.

    Returns:
        Consistent constructor parameter identities for proven call sites only.
    """
    observed = {}
    for owner, node in methods:
        field_types = known_fields.get(f"{owner.module}.{owner.owner}", {})
        calls, _ = _call_write_facts(node, call_cache)
        receiver_types = None
        for call in calls:
            class_id = graph.resolve_authored_class(
                owner.module, owner.node_id, call.func
            )
            declared = classes.get(class_id)
            if declared is None or any(isinstance(x, ast.Starred) for x in call.args):
                continue
            constructors = [
                item
                for item in declared.body
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                and item.name == "__init__"
            ]
            if len(constructors) != 1 or any(k.arg is None for k in call.keywords):
                continue
            args = constructors[0].args
            positional_parameters = args.posonlyargs + args.args
            if not positional_parameters:
                continue
            # __init__ receives the instance in its first positional parameter,
            # whatever identifier the author chose.
            receiver_parameter = positional_parameters[0].arg
            parameters = positional_parameters[1:]
            formal = [x.arg for x in parameters]
            if len(call.args) > len(formal):
                continue
            actual = dict(zip(formal, call.args))
            keyword_names = {
                item.arg
                for item in (*args.args, *args.kwonlyargs)
                if item.arg != receiver_parameter
            }
            if any(
                keyword.arg in actual
                or (keyword.arg not in keyword_names and args.kwarg is None)
                for keyword in call.keywords
            ):
                # Invalid Python argument binding cannot prove receiver identity.
                continue
            for keyword in call.keywords:
                if keyword.arg in keyword_names:
                    actual[keyword.arg] = keyword.value
            required = {
                item.arg for item in parameters[: len(parameters) - len(args.defaults)]
            }
            required.update(
                item.arg
                for item, default in zip(args.kwonlyargs, args.kw_defaults)
                if default is None
            )
            if not required.issubset(actual):
                # A constructor lacking mandatory inputs never establishes a type.
                continue
            if not actual:
                continue
            if receiver_types is None:
                _, local_types, bound_lines = declared_receiver_types(
                    graph, owner, node, field_types, call_cache
                )
                receiver_types = local_types, bound_lines
            local_types, bound_lines = receiver_types
            call_types = {
                name: identity
                for name, identity in local_types.items()
                if bound_lines[name] < call.lineno
            }
            for parameter, expression in actual.items():
                resolved = receiver_class(
                    graph, owner, expression, call_types, field_types
                )
                observed.setdefault((class_id, parameter), set()).add(resolved)
                if witnesses is not None and resolved is not None:
                    witnesses.setdefault((class_id, parameter, resolved), set()).add(
                        (owner.node_id, owner.path, call.lineno)
                    )
    inferred = {}
    for (class_id, parameter), possibilities in observed.items():
        if len(possibilities) == 1 and None not in possibilities:
            if class_id not in inferred:
                inferred[class_id] = {}
            inferred[class_id][parameter] = next(iter(possibilities))
    return inferred


def _method_receiver_edges(graph, owner, node, fields, call_cache):
    """Resolve a single lexical callable without guessing owner or polymorphism.

    Args:
        graph: Authored project resolver.
        owner: Source-bound method/function identity.
        node: Authored function syntax tree.
        fields: Proven receiver fields of the lexical class, if any.

    Returns:
        Source-located possible call edges, never unverified direct calls.
    """
    calls, _ = _call_write_facts(node, call_cache)
    attribute_calls = [call for call in calls if isinstance(call.func, ast.Attribute)]
    if not attribute_calls:
        return []
    edges = []
    _, receivers, bound_lines = declared_receiver_types(
        graph, owner, node, fields, call_cache
    )
    receiver = instance_receiver_name(node)
    for call in attribute_calls:
        func = call.func
        call_receivers = {
            name: identity
            for name, identity in receivers.items()
            if bound_lines[name] < call.lineno
        }
        class_id = receiver_class(
            graph,
            owner,
            func.value,
            call_receivers,
            fields,
            receiver,
        )
        if class_id is None:
            continue
        target = graph.resolve_authored_method(class_id, func.attr)
        if target is None or target == owner.node_id:
            continue
        edges.append(
            UsageEdge(
                source_id=owner.node_id,
                target_id=target,
                kind=UsageKind.MAY_DISPATCH,
                path=Path(owner.path),
                line=call.lineno,
                confidence="medium",
            )
        )
    return edges


def _receiver_declarations(graph, call_cache):
    """Index real class declarations and callable owners for typed propagation.

    Args:
        graph: A normalized source graph with source-located authored symbols.

    Returns:
        Owner-matched class AST, receiver fields, and lexical callable nodes.
    """
    by_path = {path: {} for path in graph.snapshot.paths}
    classes_by_path = {path: {} for path in graph.snapshot.paths}
    for symbol in graph.nodes.values():
        if symbol.kind in {"function", "method", "test"}:
            by_path[symbol.path][symbol.line, symbol.name] = symbol
        elif symbol.kind == "class":
            classes_by_path[symbol.path][symbol.line, symbol.name] = symbol
    class_nodes = {}
    class_declarations = {}
    class_owners = {}
    methods = []
    declarations = (
        (path, node)
        for path in graph.snapshot.paths
        for node in (
            ast.walk(graph.snapshot.units[path].tree)
            if graph.snapshot.units[path].tree is not None
            else ()
        )
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
    )
    for path, node in declarations:
        is_class = isinstance(node, ast.ClassDef)
        owner_map = classes_by_path if is_class else by_path
        owner = owner_map[path].get((node.lineno, node.name))
        if owner is None:
            continue
        if is_class:
            class_declarations[owner.node_id] = node
            class_owners[owner.node_id] = owner
            class_nodes[owner.node_id] = _field_receivers(
                graph, owner, node, call_cache=call_cache
            )
        else:
            methods.append((owner, node))
    return class_nodes, class_declarations, class_owners, methods


def typed_receiver_projection(graph):
    """Create MAY_DISPATCH facts only for uniquely source-bound typed receivers.

    Args:
        graph: Authoritative repository relation graph and immutable snapshot.

    Returns:
        Tuple of possible call edges with source positions; never DIRECT_CALL.
    """
    edges = []
    call_cache = {}
    class_nodes, class_declarations, class_owners, methods = _receiver_declarations(
        graph, call_cache
    )
    declared_fields = {owner: dict(fields) for owner, fields in class_nodes.items()}
    witnesses = {}
    injected = _constructor_injection_types(
        graph, class_declarations, methods, class_nodes, call_cache, witnesses
    )
    for class_id, fields in injected.items():
        class_nodes[class_id] = _field_receivers(
            graph,
            class_owners[class_id],
            class_declarations[class_id],
            fields,
            call_cache,
        )
    for owner, node in methods:
        identity = f"{owner.module}.{owner.owner}"
        if identity in class_nodes:
            fields = class_nodes[identity]
        else:
            fields = {}  # Standalone functions have no instance receiver fields.
        edges.extend(_method_receiver_edges(graph, owner, node, fields, call_cache))
    from .reflection_member_contract import reflection_member_contracts

    contracts = reflection_member_contracts(
        graph,
        methods,
        class_declarations,
        declared_fields,
        class_nodes,
        injected,
        witnesses,
        call_cache,
    )
    return tuple(edges), contracts


def typed_receiver_edges(graph):
    """获取关系图中由既有声明推导出的接收者调用边。
    Args:
        graph: 已构建的仓库关系图。

    Returns:
        接收者投影中的边元组。
    """
    return typed_receiver_projection(graph)[0]
