"""Lexically scoped Python binding/load facts for repository call resolution."""

from __future__ import annotations

import ast
from collections import defaultdict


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
