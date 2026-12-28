"""Lexically scoped Python binding/load facts for repository call resolution."""

from __future__ import annotations

import ast
from collections import defaultdict
from collections.abc import Iterable
from functools import lru_cache

from .ast_utils import parent_nodes


class _ScopeNameCollector(ast.NodeVisitor):
    """Collect immediate function-scope bindings and loads without descending scopes."""

    def __init__(self, track_writes: bool = False) -> None:
        """Initialize one immediate lexical-scope accumulator.

        Args:
            track_writes: Count lexical writes for import and alias certification.

        Returns:
            None.
        """
        self.bound: set[str] = set()
        self.loaded: set[str] = set()
        self.loaded_lines: dict[str, int] = {}
        self.global_names: set[str] = set()
        self.nonlocal_names: set[str] = set()
        self.write_counts: dict[str, int] | None = (
            defaultdict(int) if track_writes else None
        )

    def visit_Name(self, node: ast.Name) -> None:
        """Record one loaded or bound name in the current lexical scope.

        Args:
            node: Name expression owned by the current lexical scope.

        Returns:
            None.
        """
        if isinstance(node.ctx, ast.Load):
            self.loaded.add(node.id)
            self.loaded_lines[node.id] = node.lineno
        else:
            self.bound.add(node.id)
            if self.write_counts is not None:
                self.write_counts[node.id] += 1

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        """Treat a nested synchronous function name as a local binding.

        Args:
            node: Nested synchronous function declaration.

        Returns:
            None.
        """
        self.bound.add(node.name)
        if self.write_counts is not None:
            self.write_counts[node.name] += 1

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        """Treat a nested asynchronous function name as a local binding.

        Args:
            node: Nested asynchronous function declaration.

        Returns:
            None.
        """
        self.bound.add(node.name)
        if self.write_counts is not None:
            self.write_counts[node.name] += 1

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        """Treat a nested class name as a local binding without descending into it.

        Args:
            node: Nested class declaration.

        Returns:
            None.
        """
        self.bound.add(node.name)
        if self.write_counts is not None:
            self.write_counts[node.name] += 1

    def visit_Lambda(self, node: ast.Lambda) -> None:
        """Stop at lambda boundaries because they own a separate lexical scope.

        Args:
            node: Lambda expression that starts a nested lexical scope.

        Returns:
            None.
        """
        return

    def visit_Import(self, node: ast.Import) -> None:
        """Record names introduced by a normal import statement.

        Args:
            node: Import statement owned by the current lexical scope.

        Returns:
            None.
        """
        for alias in node.names:
            local = alias.asname or alias.name.split(".", 1)[0]
            self.bound.add(local)
            if self.write_counts is not None:
                self.write_counts[local] += 1

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        """Record explicit names introduced by a from-import statement.

        Args:
            node: From-import statement owned by the current lexical scope.

        Returns:
            None.
        """
        for alias in node.names:
            if alias.name != "*":
                local = alias.asname or alias.name
                self.bound.add(local)
                if self.write_counts is not None:
                    self.write_counts[local] += 1

    def visit_Global(self, node: ast.Global) -> None:
        """Mark names explicitly bound outside the current function scope.

        Args:
            node: Global declaration in the current lexical scope.

        Returns:
            None.
        """
        self.global_names.update(node.names)

    def visit_Nonlocal(self, node: ast.Nonlocal) -> None:
        """Mark names explicitly captured from an enclosing function scope.

        Args:
            node: Nonlocal declaration in the current lexical scope.

        Returns:
            None.
        """
        self.nonlocal_names.update(node.names)
        for name in node.names:
            self.loaded_lines[name] = node.lineno

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        """Record exception aliases while continuing through the handler body.

        Args:
            node: Exception handler owned by the current lexical scope.

        Returns:
            None.
        """
        if node.name:
            self.bound.add(node.name)
            if self.write_counts is not None:
                self.write_counts[node.name] += 1
        for statement in node.body:
            self.visit(statement)


def function_scope_facts(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> tuple[
    set[str],
    set[str],
    dict[str, int],
    dict[str, tuple[str, int, str | None, int]],
    dict[str, int],
]:
    """Collect lexical names and unshadowed direct imports in one AST traversal.

    Args:
        node: A source-backed function declaration.

    Returns:
        Bound names, loaded names, source lines and exact direct lexical imports.
        Conditional imports, rebinding and global/nonlocal aliases are excluded.
    """
    needs_imports = any(
        isinstance(stmt, (ast.Import, ast.ImportFrom)) for stmt in node.body
    )
    collector = _ScopeNameCollector(track_writes=True)
    arguments = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
    for argument in arguments:
        collector.bound.add(argument.arg)
        if collector.write_counts is not None:
            collector.write_counts[argument.arg] += 1
    for vararg in (node.args.vararg, node.args.kwarg):
        if vararg is not None:
            collector.bound.add(vararg.arg)
            if collector.write_counts is not None:
                collector.write_counts[vararg.arg] += 1
    for statement in node.body:
        collector.visit(statement)
    excluded = collector.global_names | collector.nonlocal_names
    collector.bound.difference_update(excluded)
    collector.loaded.update(collector.nonlocal_names)
    imports: dict[str, tuple[str, int, str | None, int]] = {}
    if not needs_imports:
        return (
            collector.bound,
            collector.loaded,
            collector.loaded_lines,
            imports,
            dict(collector.write_counts or {}),
        )
    for statement in node.body:
        if isinstance(statement, ast.Import):
            source_module, level = None, 0
        elif isinstance(statement, ast.ImportFrom):
            source_module, level = statement.module, statement.level
        else:
            continue
        for alias in statement.names:
            if alias.name == "*":
                continue
            from_import = isinstance(statement, ast.ImportFrom)
            local = alias.asname or (
                alias.name if from_import else alias.name.split(".", 1)[0]
            )
            if (
                collector.write_counts is None
                or collector.write_counts[local] != 1
                or local in excluded
            ):
                continue
            imported = alias.name if from_import or alias.asname else local
            imports[local] = (
                imported,
                statement.end_lineno or statement.lineno,
                source_module,
                level,
            )
    return (
        collector.bound,
        collector.loaded,
        collector.loaded_lines,
        imports,
        dict(collector.write_counts or {}),
    )


def function_scope_names(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> tuple[set[str], set[str], dict[str, int]]:
    """Return Python immediate lexical scope binding and load facts.

    Args:
        node: Authored Python function declaration.

    Returns:
        Bound names, loaded names and source lines.
    """
    bound, loaded, lines, _imports, _writes = function_scope_facts(node)
    return bound, loaded, lines


def lexical_callable_aliases(
    function: ast.FunctionDef | ast.AsyncFunctionDef,
    write_counts: dict[str, int] | None = None,
):
    """Return single-assignment, straight-line callable name bindings.

    Only exact `alias = name` declarations at the function's top level are
    candidates. Conditional writes, duplicate writes and nested scopes cannot
    certify a forwarding edge; dynamic binding stays unresolved.

    Args:
        function: Python function whose immediate lexical assignments are inspected.
        write_counts: Optional precomputed assignment counts for the same function scope.

    Returns:
        Exact destination, source, and line triples for non-rebound aliases.
    """
    writes: dict[str, int] = (
        defaultdict(int, write_counts) if write_counts is not None else defaultdict(int)
    )
    bindings = []

    class _Writes(ast.NodeVisitor):
        """Count rebinding operations in the immediate lexical scope."""

        def visit_FunctionDef(self, node):
            """Treat nested definitions as assignments without descending into their bodies.

            Args:
                node: Nested function or class definition.

            Returns:
                None; updates binding counts.
            """
            writes[node.name] += 1
            return None

        visit_AsyncFunctionDef = visit_FunctionDef
        visit_ClassDef = visit_FunctionDef

        def visit_Lambda(self, node):
            """Skip lambda-local bindings outside the current scope.

            Args:
                node: Lambda whose local body is not visited.

            Returns:
                None; the enclosing binding analysis is unchanged.
            """
            return None

        def visit_Import(self, node):
            """Count local identifiers assigned by import statements.

            Args:
                node: Import statement with bound module names.

            Returns:
                None; updates binding counts.
            """
            for item in node.names:
                writes[item.asname or item.name.split(".", 1)[0]] += 1

        def visit_ImportFrom(self, node):
            """Count local identifiers assigned by from-import statements.

            Args:
                node: Import-from statement with bound exports.

            Returns:
                None; updates binding counts.
            """
            for item in node.names:
                writes[item.asname or item.name] += 1

        def visit_ExceptHandler(self, node):
            """Record a named exception binding and visit its handler body.

            Args:
                node: Exception handler with optional local alias.

            Returns:
                None; updates the binding analysis.
            """
            if node.name:
                writes[node.name] += 1
            self.generic_visit(node)

        def visit_Name(self, node):
            """Record each lexical name write or deletion.

            Args:
                node: Name access with AST load/store context.

            Returns:
                None; updates binding counts.
            """
            if isinstance(node.ctx, (ast.Store, ast.Del)):
                writes[node.id] += 1

    if write_counts is None:
        for formal in (
            *function.args.posonlyargs,
            *function.args.args,
            *function.args.kwonlyargs,
        ):
            writes[formal.arg] += 1
        if function.args.vararg is not None:
            writes[function.args.vararg.arg] += 1
        if function.args.kwarg is not None:
            writes[function.args.kwarg.arg] += 1
        visitor = _Writes()
        for stmt in function.body:
            visitor.visit(stmt)
    for stmt in function.body:
        if (
            isinstance(stmt, ast.Assign)
            and len(stmt.targets) == 1
            and isinstance(stmt.targets[0], ast.Name)
            and isinstance(stmt.value, ast.Name)
        ):
            bindings.append((stmt.targets[0].id, stmt.value.id, stmt.lineno))
    return tuple(
        (dest, source, line)
        for dest, source, line in bindings
        if writes.get(dest) == 1 and dest != source
    )


def _default_expressions(arguments: ast.arguments) -> Iterable[ast.expr]:
    """枚举定义时求值的实参默认表达式，跳过无默认值的关键字形参。"""
    yield from arguments.defaults
    yield from (default for default in arguments.kw_defaults if default is not None)


def call_evaluation_scopes(
    anchor: ast.AST,
    parents: dict[ast.AST, ast.AST],
) -> list[ast.AST]:
    """Walk the active evaluation scopes from innermost to outermost.

    Callable headers are evaluated outside their callable bodies.

    Args:
        anchor: Node whose evaluation scope is needed.
        parents: Parent index for the AST that owns the anchor.

    Returns:
        The enclosing callable, comprehension and class scopes in lookup order.
    """
    scopes: list[ast.AST] = []
    function_scope_seen = False
    child = anchor
    inner: ast.AST | None = None
    current = parents.get(child)
    while current is not None:
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if child in current.body:
                function_scope_seen = True
                scopes.append(current)
        elif isinstance(current, ast.Lambda):
            if child is current.body:
                function_scope_seen = True
                scopes.append(current)
        elif isinstance(
            current, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
        ):
            first = current.generators[0]
            if child is not first or inner is not first.iter:
                function_scope_seen = True
                scopes.append(current)
        elif isinstance(current, ast.ClassDef) and not function_scope_seen:
            if child in current.body:
                scopes.append(current)
        inner, child, current = child, current, parents.get(current)
    return scopes


@lru_cache(maxsize=512)
def _scope_bindings(
    scope: ast.AST,
) -> tuple[
    set[str],
    dict[str, str],
    dict[str, tuple[ast.expr, tuple[int, int]]],
    set[str],
    set[str],
    bool,
]:
    """Collect imports and single-assignment aliases without entering nested scopes.

    A free-form name is never treated as a dynamic API by spelling alone. A local
    alias is accepted only when one unambiguous assignment binds it directly to
    an already-resolvable builtin/import identity before the call site. Star
    imports keep the containing namespace open because their exports can
    replace any module binding, including names normally supplied by builtins.
    """
    names: set[str] = set()
    imports: dict[str, str] = {}
    aliases: dict[str, tuple[ast.expr, tuple[int, int]]] = {}
    conflicts: set[str] = set()
    global_names: set[str] = set()
    nonlocal_names: set[str] = set()
    global_writes: set[str] = set()
    nonlocal_writes: set[str] = set()
    has_star_import = False
    conditional_depth = 0

    def scan_declarations(node: ast.AST) -> None:
        """Collect explicit global and nonlocal declarations for this scope.

        The traversal excludes declarations owned by an inner callable or class.

        Args:
            node: The subtree to inspect for declarations.

        Returns:
            None. The declarations are added to the current scope accumulators.
        """
        # Global and nonlocal are statements. Expressions, including defaults
        # and comprehension bodies, cannot contain either declaration.
        if isinstance(node, ast.Global):
            global_names.update(node.names)
            return
        if isinstance(node, ast.Nonlocal):
            nonlocal_names.update(node.names)
            return
        if isinstance(
            node,
            (
                ast.If,
                ast.For,
                ast.AsyncFor,
                ast.While,
                ast.With,
                ast.AsyncWith,
                ast.Try,
                ast.TryStar,
                ast.ExceptHandler,
                ast.Match,
                ast.match_case,
            ),
        ):
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.stmt, ast.ExceptHandler, ast.match_case)):
                    scan_declarations(child)

    if isinstance(
        scope, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    ):
        for statement in scope.body:
            scan_declarations(statement)

    def bind(
        name: str,
        *,
        imported: str | None = None,
        alias: ast.expr | None = None,
        position: tuple[int, int] = (0, 0),
    ) -> None:
        """Record a binding and invalidate superseded or ambiguous evidence.

        Only a single provable import or alias remains eligible for resolution.

        Args:
            name: Lexically bound name.
            imported: Qualified import identity when the statement introduces one.
            alias: Assigned expression when the binding may resolve as an alias.
            position: Source line and column of the binding, when available.

        Returns:
            None. The name and evidence ledgers are updated in place.
        """
        if not name:
            return
        if name in global_names:
            global_writes.add(name)
            return
        if name in nonlocal_names:
            nonlocal_writes.add(name)
            return
        names.add(name)
        if conditional_depth:
            imports.pop(name, None)
            aliases.pop(name, None)
            conflicts.add(name)
        if name in conflicts:
            return
        if imported is not None:
            if name in imports or name in aliases:
                imports.pop(name, None)
                aliases.pop(name, None)
                conflicts.add(name)
            else:
                imports[name] = imported
        elif alias is not None:
            if name in imports or name in aliases:
                imports.pop(name, None)
                aliases.pop(name, None)
                conflicts.add(name)
            else:
                aliases[name] = (alias, position)
        else:
            imports.pop(name, None)
            aliases.pop(name, None)
            conflicts.add(name)

    if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        arguments = scope.args
        for argument in (
            *arguments.posonlyargs,
            *arguments.args,
            *arguments.kwonlyargs,
        ):
            bind(argument.arg)
        if arguments.vararg:
            bind(arguments.vararg.arg)
        if arguments.kwarg:
            bind(arguments.kwarg.arg)

    def bind_target(target: ast.AST, value: ast.expr | None = None) -> None:
        """Register assignment targets and retain evidence for a direct alias.

        Nested targets are recorded individually and have no direct alias proof.

        Args:
            target: The bound assignment expression.
            value: Assigned expression for a simple target, if available.

        Returns:
            None. Discovered targets are recorded in the current scope.
        """
        if isinstance(target, ast.Name):
            alias = value if isinstance(value, (ast.Name, ast.Attribute)) else None
            bind(target.id, alias=alias, position=(target.lineno, target.col_offset))
            return
        for item in ast.walk(target):
            if isinstance(item, ast.Name) and isinstance(item.ctx, ast.Store):
                bind(item.id)

    def bind_comprehension_writes(comprehension: ast.AST) -> None:
        """把推导式中写入外层的赋值表达式登记到当前绑定账本。

        迭代变量保持在推导式作用域；lambda 只检查在外层求值的默认参数，
        不把其函数体内的写入归给当前作用域。

        Args:
            comprehension: 已由 Python AST 解析的推导式节点。

        Returns:
            None；绑定结果写入当前作用域的既有账本。
        """
        # Comprehension iteration targets stay local. Assignment-expression
        # targets bind in the nearest enclosing non-comprehension scope.
        pending = list(ast.iter_child_nodes(comprehension))
        while pending:
            expression = pending.pop()
            if isinstance(expression, ast.Lambda):
                # Lambda defaults run here, but its body owns its own writes.
                pending.extend(_default_expressions(expression.args))
                continue
            if isinstance(expression, ast.NamedExpr) and isinstance(
                expression.target, ast.Name
            ):
                bind(expression.target.id)
            pending.extend(ast.iter_child_nodes(expression))

    def visit(node: ast.AST) -> None:
        """Accumulate bindings without entering an independently evaluated scope.

        Definition headers are visited in the scope where they take effect.

        Args:
            node: AST node whose immediate lexical bindings are relevant.

        Returns:
            None. Binding and declaration facts accumulate in the current scope.
        """
        nonlocal has_star_import, conditional_depth
        if isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Store):
                bind(node.id)
            return
        if isinstance(
            node,
            (
                ast.Constant,
                ast.expr_context,
                ast.operator,
                ast.boolop,
                ast.cmpop,
                ast.unaryop,
            ),
        ):
            return
        if isinstance(
            node,
            (
                ast.If,
                ast.For,
                ast.AsyncFor,
                ast.While,
                ast.Try,
                ast.TryStar,
                ast.Match,
                ast.With,
                ast.AsyncWith,
            ),
        ):
            # 条件路径中的唯一赋值也可能未执行，不能据此证明全局唯一别名。
            conditional_depth += 1
            for child in ast.iter_child_nodes(node):
                visit(child)
            conditional_depth -= 1
            return
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            # 显式 global/nonlocal 写入能够跨出子作用域，原别名证明随之失效。
            nested = _scope_bindings(node)
            global_writes.update(nested[3])
            if not isinstance(scope, ast.Module):
                nonlocal_writes.update(nested[4])
            # Header expressions run while the owner binds the declaration.
            for decorator in node.decorator_list:
                visit(decorator)
            if isinstance(node, ast.ClassDef):
                for expression in (
                    *node.bases,
                    *(keyword.value for keyword in node.keywords),
                ):
                    visit(expression)
            else:
                for default in _default_expressions(node.args):
                    visit(default)
            bind(node.name)
            return
        if isinstance(node, ast.Lambda):
            for default in _default_expressions(node.args):
                visit(default)
            return
        if isinstance(
            node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
        ):
            bind_comprehension_writes(node)
            return
        if isinstance(node, ast.Assign):
            for target in node.targets:
                bind_target(target, node.value)
            visit(node.value)
            return
        if isinstance(node, ast.AnnAssign):
            bind_target(node.target, node.value)
            if node.value is not None:
                visit(node.value)
            visit(node.annotation)
            return
        if isinstance(node, ast.NamedExpr):
            bind_target(node.target, node.value)
            visit(node.value)
            return
        if isinstance(node, ast.AugAssign):
            bind_target(node.target)
            visit(node.value)
            return
        if isinstance(node, ast.Delete):
            for target in node.targets:
                bind_target(target)
            return
        if isinstance(node, ast.Import):
            for alias in node.names:
                bound_name = alias.asname or alias.name.split(".", 1)[0]
                imported = alias.name if alias.asname else bound_name
                bind(bound_name, imported=imported)
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name == "*":
                    has_star_import = True
                else:
                    bind(
                        alias.asname or alias.name,
                        imported=(
                            f"{node.module or ''}.{alias.name}"
                            if node.level == 0
                            else None
                        ),
                    )
        elif isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)):
            if node.name is not None:
                bind(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest is not None:
            bind(node.rest)
        for child in ast.iter_child_nodes(node):
            visit(child)

    body = getattr(scope, "body", None)
    if isinstance(body, list):
        for statement in body:
            visit(statement)
    elif isinstance(scope, ast.Lambda):
        visit(scope.body)
    elif isinstance(scope, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
        for generator in scope.generators:
            bind_target(generator.target)
    return names, imports, aliases, global_writes, nonlocal_writes, has_star_import


def resolve_lexical_expression_identity(
    expression: ast.expr,
    anchor: ast.expr,
    tree: ast.Module,
    parents: dict[ast.AST, ast.AST],
    implicit_builtins: frozenset[str],
) -> str | None:
    """在真实求值作用域中解析表达式，并保留导入与成员改写边界。

    参数注解、类型判别与调用目标共用同一绑定账本。

    Args:
        expression: 待解析的引用或属性表达式。
        anchor: 原 AST 中实际使用表达式的位置。
        tree: 包含表达式及其绑定的模块。
        parents: 同一模块的 AST 父节点索引。
        implicit_builtins: 调用方允许识别的隐式内建名。

    Returns:
        可证明的限定名称。前向字符串引用、绑定不唯一或成员被改写时返回 None。
    """
    identity = _resolve_lexical_expression(
        expression, anchor, tree, parents, implicit_builtins
    )
    if identity is None or _qualified_member_is_written(tree, identity):
        return None
    return identity


@lru_cache(maxsize=128)
def _authored_member_stores(tree: ast.Module) -> dict[str, list[ast.Attribute]]:
    """Index exact written member tokens within the same source tree."""
    stores: dict[str, list[ast.Attribute]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(
            node.ctx, (ast.Store, ast.Del)
        ):
            stores.setdefault(node.attr, []).append(node)
    return stores


@lru_cache(maxsize=512)
def _qualified_member_is_written(tree: ast.Module, identity: str) -> bool:
    """Keep a member open when source can replace it through a known import."""
    _, separator, member = identity.rpartition(".")
    if not separator:
        return False
    stores = _authored_member_stores(tree).get(member, ())
    if not stores:
        return False
    parents = parent_nodes(tree)
    return any(
        _resolve_lexical_expression(store, store, tree, parents, frozenset())
        == identity
        for store in stores
    )


def _resolve_lexical_expression(
    expression: ast.expr,
    anchor: ast.expr,
    tree: ast.Module,
    parents: dict[ast.AST, ast.AST],
    implicit_builtins: frozenset[str],
) -> str | None:
    """Resolve a call operand or authored write with the same scope facts."""
    scopes = call_evaluation_scopes(anchor, parents)
    scopes.append(tree)
    bindings = [_scope_bindings(scope) for scope in scopes]

    def resolve_expression(
        expression: ast.expr,
        start_scope: int,
        before: tuple[int, int],
        visiting: frozenset[tuple[int, str]] = frozenset(),
    ) -> str | None:
        """Resolve an expression by walking outward from the active scope.

        Args:
            expression: Call target or assignment expression to resolve.
            start_scope: The innermost enclosing scope visible to this expression.
            before: Source line and byte column before which the alias must be bound.
            visiting: Alias keys active on the current path, for cycle detection.

        Returns:
            A source-backed identity when the binding is known, otherwise None.
        """
        if isinstance(expression, ast.Name):
            name = expression.id
            for index in range(start_scope, len(scopes)):
                (
                    names,
                    imports,
                    aliases,
                    global_writes,
                    nonlocal_writes,
                    has_star_import,
                ) = bindings[index]
                if has_star_import:
                    return None
                if name in global_writes or name in nonlocal_writes:
                    return None
                if name not in names:
                    continue
                if name in imports:
                    return imports[name]
                alias = aliases.get(name)
                if alias is None:
                    return None
                alias_expression, alias_position = alias
                key = (index, name)
                if alias_position >= before or key in visiting:
                    return None
                return resolve_expression(
                    alias_expression,
                    index,
                    alias_position,
                    visiting | {key},
                )
            return f"builtins.{name}" if name in implicit_builtins else None
        if isinstance(expression, ast.Attribute):
            base = resolve_expression(expression.value, start_scope, before, visiting)
            return f"{base}.{expression.attr}" if base else None
        return None

    return resolve_expression(expression, 0, (anchor.lineno, anchor.col_offset))
