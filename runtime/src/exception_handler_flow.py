"""Source-bound exception-handler reads before an established local assignment.

A caught exception during RHS evaluation can enter its handler before STORE_NAME.
The handler witness is conditional on that exception actually arising: the
analysis never infers an external API's exception contract from its name.
"""

from __future__ import annotations

import ast
import hashlib
from dataclasses import dataclass
from typing import Literal

from .analysis_snapshot import RepositoryAnalysisSnapshot
from .ast_utils import dotted_name
from .topology_facts import ExceptionHandlerReadFact, RepositoryTopology


def _local_reads(node: ast.AST) -> tuple[ast.Name, ...]:
    """Read names in one eager expression without descending deferred scopes."""
    found: list[ast.Name] = []

    class Collect(ast.NodeVisitor):
        """Collect eager reads in the immediate expression, excluding deferred lexical scopes.

        All observations remain local to the parsed source; runtime execution is not inferred.
        """

        def visit_Name(self, part: ast.Name) -> None:
            """Record only load-context names whose values are evaluated immediately.

            Args:
                part: Authored ast.Name under examination; no user code is executed.

            Returns:
                None; updates the collector state or intentionally skips this lexical scope.
            """
            if isinstance(part.ctx, ast.Load):
                found.append(part)

        def visit_Lambda(self, part: ast.Lambda) -> None:
            """Do not descend into deferred lambda bodies during eager-read analysis.

            Args:
                part: Authored ast.Lambda under examination; no user code is executed.

            Returns:
                None; updates the collector state or intentionally skips this lexical scope.
            """
            pass

        def visit_FunctionDef(self, part: ast.FunctionDef) -> None:
            """Do not attribute nested callable bodies to the current eager expression.

            Args:
                part: Authored ast.FunctionDef under examination; no user code is executed.

            Returns:
                None; updates the collector state or intentionally skips this lexical scope.
            """
            pass

        visit_AsyncFunctionDef = visit_FunctionDef
        visit_ClassDef = visit_FunctionDef
        visit_GeneratorExp = visit_FunctionDef
        visit_ListComp = visit_FunctionDef
        visit_SetComp = visit_FunctionDef
        visit_DictComp = visit_FunctionDef

    Collect().visit(node)
    return tuple(found)


def _assigned(node: ast.AST) -> frozenset[str]:
    """Return local target bindings, excluding nested definitions' own bodies."""
    result: set[str] = set()

    class Collect(ast.NodeVisitor):
        """Collect local store and delete targets without traversing nested definitions.

        All observations remain local to the parsed source; runtime execution is not inferred.
        """

        def visit_Name(self, part: ast.Name) -> None:
            """Record local names bound or deleted by the current expression.

            Args:
                part: Authored ast.Name under examination; no user code is executed.

            Returns:
                None; updates the collector state or intentionally skips this lexical scope.
            """
            if isinstance(part.ctx, (ast.Store, ast.Del)):
                result.add(part.id)

        def visit_FunctionDef(self, part: ast.FunctionDef) -> None:
            """Record a function declaration as a name binding, not its nested body.

            Args:
                part: Authored ast.FunctionDef under examination; no user code is executed.

            Returns:
                None; updates the collector state or intentionally skips this lexical scope.
            """
            result.add(part.name)

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_ClassDef(self, part: ast.ClassDef) -> None:
            """Record a class declaration as a name binding, not its nested body.

            Args:
                part: Authored ast.ClassDef under examination; no user code is executed.

            Returns:
                None; updates the collector state or intentionally skips this lexical scope.
            """
            result.add(part.name)

        def visit_Lambda(self, part: ast.Lambda) -> None:
            """Ignore lambda-local bindings outside the current lexical owner.

            Args:
                part: Authored ast.Lambda under examination; no user code is executed.

            Returns:
                None; updates the collector state or intentionally skips this lexical scope.
            """
            pass

    Collect().visit(node)
    return frozenset(result)


def _eager_reads_in_handler(handler: ast.ExceptHandler) -> tuple[ast.Name, ...]:
    """Return first-evaluation reads before any assignment in the handler.

    Nested branches are not certified in this limited pass. Assignment RHSs
    precede their target writes, matching Python's execution order.
    """
    bound = {handler.name} if handler.name else set()
    reads: list[ast.Name] = []
    for statement in handler.body:
        if isinstance(statement, (ast.If, ast.While)):
            exprs: tuple[ast.AST, ...] = (statement.test,)
        elif isinstance(statement, (ast.Assign, ast.AnnAssign)):
            value = statement.value
            exprs = (value,) if value is not None else ()
        elif isinstance(statement, ast.AugAssign):
            exprs = (statement.target, statement.value)
        elif isinstance(statement, (ast.Expr, ast.Return, ast.Raise, ast.Assert)):
            exprs = (statement,)
        else:
            break  # UNKNOWN: unsupported statement affects control flow.
        reads.extend(
            node
            for expr in exprs
            for node in _local_reads(expr)
            if node.id not in bound
        )
        if not isinstance(statement, (ast.If, ast.While)):
            bound.update(_assigned(statement))
        # After a conditional body begins, an exact dominating assignment
        # requires a full CFG proof; emit only reads of its test expression.
        if isinstance(statement, (ast.If, ast.While)):
            break
    return tuple(reads)


def _first_raising_assignments(body: list[ast.stmt]) -> dict[str, int]:
    """Record a possibly reachable RHS failure before the first local store.

    A for-loop may execute zero times; this is a conditional *possibility*,
    never a claim that the assignment or its caught exception is inevitable.
    Nested try/with/closure semantics remain outside this bounded domain.
    """
    first: dict[str, int] = {}
    rejected: set[str] = set()

    def walk(statements: list[ast.stmt]) -> None:
        """Visit bounded statement sequences, recording first potentially failing RHS evaluations.

        Args:
            statements: Ordered authored statements in the current lexical owner.

        Returns:
            Computed None field or analysis facts; unknown paths remain unproven.
        """
        for stmt in statements:
            if isinstance(stmt, (ast.Assign, ast.AnnAssign)):
                targets = (
                    stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
                )
                eager = stmt.value is not None and any(
                    isinstance(node, ast.Await) for node in ast.walk(stmt.value)
                )
                for target in targets:
                    if isinstance(target, ast.Name):
                        if target.id not in first and target.id not in rejected:
                            if eager:
                                first[target.id] = stmt.lineno
                            else:
                                rejected.add(target.id)
            elif isinstance(stmt, (ast.For, ast.AsyncFor)):
                walk(stmt.body)
                walk(stmt.orelse)
            elif isinstance(stmt, ast.If):
                if not (
                    isinstance(stmt.test, ast.Constant) and stmt.test.value is False
                ):
                    walk(stmt.body)
                walk(stmt.orelse)
            elif isinstance(stmt, ast.While):
                if not (
                    isinstance(stmt.test, ast.Constant) and stmt.test.value is False
                ):
                    walk(stmt.body)
                walk(stmt.orelse)
            elif isinstance(
                stmt, (ast.Try, ast.TryStar, ast.With, ast.AsyncWith, ast.Match)
            ):
                # Unsupported nested exception/resource semantics: no certificate.
                break

    walk(body)
    return first


def exception_handler_read_facts(
    snapshot: RepositoryAnalysisSnapshot,
    topology: RepositoryTopology,
    selected_paths: set[str] | frozenset[str] | None = None,
) -> tuple[ExceptionHandlerReadFact, ...]:
    """Associate eager handler reads with a possibly interrupted local assignment.

    Args:
        snapshot: Parsed source of local assignments and exception handlers.
        topology: Unique authored function identities used to attribute findings.
        selected_paths: Optional repository-relative paths to evaluate; None scans every parsed unit.

    Returns:
        Conditional unbound-read facts without assuming the exception must occur.
    """
    declarations = {
        (symbol.path.as_posix(), symbol.line): symbol
        for symbol in topology.symbols
        if symbol.language == "python"
        and symbol.kind in {"function", "method"}
        and not symbol.foreign
    }
    facts: set[ExceptionHandlerReadFact] = set()
    for path in snapshot.paths:
        if selected_paths is not None and path not in selected_paths:
            continue
        unit = snapshot.units[path]
        if unit.tree is None:
            continue
        for owner in unit.tree.body:
            if isinstance(owner, ast.ClassDef):
                functions = (
                    node
                    for node in owner.body
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                )
            elif isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef)):
                functions = (owner,)
            else:
                continue
            for function in functions:
                symbol = declarations.get((path, function.lineno))
                if symbol is None or function.decorator_list:
                    continue
                parameters = {
                    arg.arg
                    for arg in (
                        *function.args.posonlyargs,
                        *function.args.args,
                        *function.args.kwonlyargs,
                    )
                }
                if function.args.vararg:
                    parameters.add(function.args.vararg.arg)
                if function.args.kwarg:
                    parameters.add(function.args.kwarg.arg)
                bound_before = set(parameters)
                for statement in function.body:
                    if isinstance(statement, (ast.Global, ast.Nonlocal)):
                        bound_before.update(statement.names)
                    if (
                        isinstance(statement, (ast.Try, ast.TryStar))
                        and statement.handlers
                    ):
                        # Only source-visible assignment expressions with an
                        # eager potentially-raising RHS are considered.
                        candidates = _first_raising_assignments(statement.body)
                        for handler in statement.handlers:
                            for read in _eager_reads_in_handler(handler):
                                if read.id not in candidates or read.id in bound_before:
                                    continue
                                facts.add(
                                    ExceptionHandlerReadFact(
                                        path=symbol.path,
                                        line=read.lineno,
                                        column=read.col_offset + 1,
                                        source_sha256=hashlib.sha256(
                                            unit.source.encode()
                                        ).hexdigest(),
                                        owner_symbol_id=symbol.symbol_id,
                                        local_name=read.id,
                                        assignment_line=candidates[read.id],
                                        try_line=statement.lineno,
                                        handler_line=handler.lineno,
                                    )
                                )
                    bound_before.update(_assigned(statement))
    return tuple(
        sorted(
            facts,
            key=lambda f: (f.path.as_posix(), f.line, f.column, f.owner_symbol_id),
        )
    )


@dataclass(frozen=True, slots=True)
class HandlerPathOutcome:
    """记录当前处理器词法路径上的退出类别和已执行的显式日志位置。

    这是有限源码路径事实，不是调用方失败义务或运行时可达性证明。
    """

    kind: Literal["propagate", "return", "fallthrough", "continue", "break", "open"]
    log_line: int | None
    statement: ast.stmt | None


def _handler_sequence(
    statements: list[ast.stmt], incoming: set[int | None], *, normal_with: bool = False
) -> set[HandlerPathOutcome]:
    """沿顺序和有限分支传播日志状态；终止路径不再进入后续语句。"""
    active = set(incoming)
    outcomes: set[HandlerPathOutcome] = set()
    for statement in statements:
        if not active:
            break
        if isinstance(statement, ast.If):
            branches = (statement.body, statement.orelse)
            if isinstance(statement.test, ast.Constant):
                branches = (branches[0 if statement.test.value else 1],)
            paths = set().union(
                *(
                    _handler_sequence(branch, active, normal_with=normal_with)
                    for branch in branches
                )
            )
            active = {path.log_line for path in paths if path.kind == "fallthrough"}
            outcomes.update(path for path in paths if path.kind != "fallthrough")
            continue
        if isinstance(statement, (ast.Expr, ast.Assign, ast.AnnAssign)):
            expression = statement.value
            if isinstance(expression, ast.Await):
                expression = expression.value
            if not isinstance(expression, ast.Call):
                continue
            name = dotted_name(expression.func)
            if name == "print" or name.startswith(("logger.", "logging.")):
                active = {
                    expression.lineno if previous is None else previous
                    for previous in active
                }
            continue
        if normal_with and isinstance(statement, (ast.With, ast.AsyncWith)):
            # 只投影上下文正常退出的源码路径；__exit__ 的运行时效果保持开放。
            paths = _handler_sequence(statement.body, active, normal_with=True)
            outcomes.add(HandlerPathOutcome("open", None, statement))
            outcomes.update(path for path in paths if path.kind != "fallthrough")
            active = {path.log_line for path in paths if path.kind == "fallthrough"}
            continue
        match statement:
            case ast.Raise():
                kind = "propagate"
            case ast.Return():
                kind = "return"
            case ast.Continue():
                kind = "continue"
            case ast.Break():
                kind = "break"
            case (
                ast.Try()
                | ast.TryStar()
                | ast.For()
                | ast.AsyncFor()
                | ast.While()
                | ast.With()
                | ast.AsyncWith()
                | ast.Match()
                | ast.ClassDef()
            ):
                kind = "open"
            case _:
                continue
        outcomes.update(HandlerPathOutcome(kind, line, statement) for line in active)
        active.clear()
    outcomes.update(HandlerPathOutcome("fallthrough", line, None) for line in active)
    return outcomes


def function_path_outcomes(declaration: ast.FunctionDef) -> set[HandlerPathOutcome]:
    """复用有限结构化路径结果，供生产者正常返回合同消费。
    Args:
        declaration: 待分析的函数 AST 声明。

    Returns:
        可确认路径上的异常处理结果集合。
    """
    return _handler_sequence(declaration.body, {None})


def handler_path_outcomes(handler: ast.ExceptHandler) -> tuple[HandlerPathOutcome, ...]:
    """取得当前处理器的有限路径结果，嵌套定义的退出不归属外层。

    分支测试未知时保留两个候选；复杂循环、异常或上下文管理区域保持 open。

    Args:
        handler: 当前异常处理器的语法节点。
    Returns:
        按出口种类和源码行排序的路径结果，保留未闭合分支。
    """
    return tuple(
        sorted(
            _handler_sequence(handler.body, {None}),
            key=lambda row: (
                row.kind,
                row.statement.lineno if row.statement else 0,
                row.log_line or 0,
            ),
        )
    )


def _continue_paths(
    paths: set[HandlerPathOutcome], statements: list[ast.stmt]
) -> set[HandlerPathOutcome]:
    """使用既有异常路径传播器连接正常退出后的同一词法语句序列。"""
    completed = {path for path in paths if path.kind != "fallthrough"}
    active = {path.log_line for path in paths if path.kind == "fallthrough"}
    if active:
        completed.update(_handler_sequence(statements, active, normal_with=True))
    return completed


def _return_values(
    paths: set[HandlerPathOutcome],
) -> tuple[list[dict[str, object]], bool]:
    """提取可区别的精确标量结果，非标量或未闭合退出保留开放。"""
    values = set()
    open_paths = False
    for path in paths:
        if path.kind == "fallthrough":
            values.add(("NoneType", "None", 0))
        elif isinstance(path.statement, ast.Return):
            value = path.statement.value
            if value is None:
                values.add(("NoneType", "None", path.statement.lineno))
            elif isinstance(value, ast.Constant) and type(value.value) in {
                str,
                int,
                float,
                bool,
                type(None),
            }:
                values.add(
                    (
                        type(value.value).__name__,
                        repr(value.value),
                        path.statement.lineno,
                    )
                )
            else:
                open_paths = True
        elif path.kind != "propagate":
            open_paths = True
    return [
        {"type": kind, "value": value, "return_line": line}
        for kind, value, line in sorted(values)
    ], open_paths


def try_return_contract(
    declaration: ast.FunctionDef | ast.AsyncFunctionDef,
    block: ast.Try | ast.TryStar,
    handler: ast.ExceptHandler,
) -> dict[str, object]:
    """比较正常路径与指定异常路径的源码出口，不把相同返回推断为业务失败。
        仅在顶层 try 无 finally 时使用共享路径传播；生成器、复杂控制流及运行时
        异常效果保持开放。相同结果只证明条件性的返回值歧义，不证明恢复无效。

    Args:
        declaration: 包含目标 try 语句的函数声明。
        block: 待审查的 try 或 try* 语句。
        handler: 与 try 语句关联的异常处理器。

    Returns:
        包含两侧返回合同与适用边界的结果字典。
    """
    if (
        block not in declaration.body
        or block.finalbody
        or isinstance(block, ast.TryStar)
    ):
        return {"status": "UNKNOWN", "reason": "unsupported_try_boundary"}
    from .policy_common import direct_body_nodes

    if any(
        isinstance(node, (ast.Yield, ast.YieldFrom))
        for node in direct_body_nodes(declaration)
    ):
        return {"status": "UNKNOWN", "reason": "generator_completion"}
    suffix = declaration.body[declaration.body.index(block) + 1 :]
    normal = _continue_paths(
        _handler_sequence(block.body, {None}, normal_with=True), block.orelse
    )
    normal_values, normal_open = _return_values(_continue_paths(normal, suffix))
    failed_values, failed_open = _return_values(
        _continue_paths(set(handler_path_outcomes(handler)), suffix)
    )
    normal_keys = {(row["type"], row["value"]) for row in normal_values}
    failed_keys = {(row["type"], row["value"]) for row in failed_values}
    overlap = normal_keys & failed_keys
    return {
        "status": "OBSERVED_SAME_SCALAR"
        if overlap
        else "DISTINCT_OBSERVED_SCALARS"
        if normal_keys and failed_keys and not normal_open and not failed_open
        else "UNKNOWN",
        "normal_values": normal_values,
        "handler_values": failed_values,
        "shared_values": [
            {"type": kind, "value": value} for kind, value in sorted(overlap)
        ],
        "normal_open": normal_open,
        "handler_open": failed_open,
        "scope": "CONDITIONAL_SOURCE_COMPLETION",
        "business_failure_obligation": "UNKNOWN",
    }
