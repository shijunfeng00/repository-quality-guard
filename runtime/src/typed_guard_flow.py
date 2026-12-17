"""Bounded Python structured-CFG key-presence evidence for typed consumers.

Transfer uses explicit control-flow joins, including short-circuit expressions and
assertions. Calls, loops, exception handlers, escapes and unknown effects cannot
establish a MUST fact. Unsupported control flow remains UNKNOWN.
"""

from __future__ import annotations

import ast

Presence = dict[tuple[str, str], int]
ReadLocation = tuple[int, int, str, str]


def _literal_membership(node: ast.expr, receivers: set[str]):
    """Identify literal-key membership tests bound to an accepted mapping receiver."""
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        result = _literal_membership(node.operand, receivers)
        return None if result is None else (result[0], result[1], not result[2])
    if (
        isinstance(node, ast.Compare)
        and len(node.ops) == len(node.comparators) == 1
        and isinstance(node.ops[0], (ast.In, ast.NotIn))
        and isinstance(node.left, ast.Constant)
        and isinstance(node.left.value, str)
        and isinstance(node.comparators[0], ast.Name)
        and node.comparators[0].id in receivers
    ):
        return (
            node.comparators[0].id,
            node.left.value,
            isinstance(node.ops[0], ast.In),
        )
    return None


def positive_membership_guards(
    expression: ast.expr, receivers: set[str]
) -> dict[tuple[str, str], int]:
    """提取条件表达式中可证明为真的字面键存在检查。
    Args:
        expression: 待分析的条件 AST。
        receivers: 已绑定的映射接收者名称集合。

    Returns:
        映射接收者和字面键到检查行号的映射。

    布尔 AND 各项均可提供事实。OR 不会把单独分支的事实提升为共同事实。
    """
    if isinstance(expression, ast.BoolOp) and isinstance(expression.op, ast.And):
        return {
            key: line
            for part in expression.values
            for key, line in positive_membership_guards(part, receivers).items()
        }
    match = _literal_membership(expression, receivers)
    if match is not None and match[2]:
        return {match[:2]: expression.lineno}
    return {}


def _reads(expr: ast.AST, receivers: set[str]):
    """Yield source locations of immediate literal-key indexing reads of mapped parameters."""
    for node in ast.walk(expr):
        if (
            isinstance(node, ast.Subscript)
            and isinstance(node.ctx, ast.Load)
            and isinstance(node.value, ast.Name)
            and node.value.id in receivers
            and isinstance(node.slice, ast.Constant)
            and isinstance(node.slice.value, str)
        ):
            yield (node.lineno, node.col_offset, node.value.id, node.slice.value)


def _receiver_escapes(statement: ast.AST, receivers: set[str]) -> bool:
    """Do not retain MUST when the receiver is copied into an unknown alias."""
    if not isinstance(statement, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
        return False
    value = statement.value
    if value is None:
        return False
    parents = {
        id(child): node
        for node in ast.walk(value)
        for child in ast.iter_child_nodes(node)
    }
    for node in ast.walk(value):
        if not isinstance(node, ast.Name) or node.id not in receivers:
            continue
        if not isinstance(node.ctx, ast.Load):
            continue
        parent = parents.get(id(node))
        # Direct indexing observes an element, not an alias to the dictionary.
        if isinstance(parent, ast.Subscript) and parent.value is node:
            continue
        return True
    return False


def _unknown_effect(node: ast.AST, receivers: set[str]) -> bool:
    """Withhold MUST when receiver state may change or effects are unbound."""
    for part in ast.walk(node):
        if isinstance(part, (ast.Call, ast.Await, ast.Yield, ast.YieldFrom)):
            return True
        if (
            isinstance(part, ast.Name)
            and part.id in receivers
            and isinstance(part.ctx, (ast.Store, ast.Del))
        ):
            return True
        if isinstance(part, (ast.Subscript, ast.Attribute)) and isinstance(
            part.ctx, (ast.Store, ast.Del)
        ):
            if isinstance(part.value, ast.Name) and part.value.id in receivers:
                return True
    return False


def _join(a: Presence | None, b: Presence | None) -> Presence | None:
    """Intersect facts from normal paths; a terminated path is not a join input."""
    if a is None:
        return b
    if b is None:
        return a
    return {key: a[key] for key in a.keys() & b.keys() if a[key] == b[key]}


def presence_witnesses(
    declaration: ast.FunctionDef | ast.AsyncFunctionDef,
    receivers: set[str],
    *,
    mapping_calls: bool = False,
    producer_assignments: dict[ast.stmt, tuple[str, frozenset[str]]] | None = None,
) -> dict[ReadLocation, int]:
    """Prove key presence at located reads in the supported structured CFG.

    正数定位支配性的成员检查，负数定位已认证生产者赋值。Supported
    paths include nested ``if`` branches, early return/raise, ``assert``, boolean
    short-circuit expressions and conditional expressions. Loops, exception handlers,
    calls with unknown effects, aliases and unsupported statements invalidate the
    relevant proof. No witness means UNKNOWN, not absence, invalid data, or a bug.

    Args:
        declaration: Function declaration whose body is analyzed without execution.
        receivers: Lexically bound mapping parameters whose identity is source-confirmed.
        producer_assignments: 已绑定到当前消费者的全新字典及正常出口共有字段。

    Returns:
        读取位置与支配性的 Guard 或生产者赋值行号。
    """
    observed: dict[ReadLocation, int] = {}

    def record(node: ast.AST, state: Presence) -> None:
        """Record reads before a call's unknown effect is allowed to invalidate state.

        Python evaluates the callable and its arguments before entering the call.
        A guarded mapping read passed directly to a sink therefore remains guarded;
        the call invalidates facts only for subsequent statements. Nested calls or
        other unknown effects in an earlier argument stop later argument proofs.

        Args:
            node: Expression whose mapping reads are observed.
            state: Presence facts established on the current control-flow path.

        Returns:
            None; qualifying source locations are added to ``observed``.
        """
        expression = node
        if isinstance(node, (ast.Expr, ast.Assign, ast.AnnAssign, ast.AugAssign)):
            expression = node.value
        if isinstance(expression, ast.Await):
            expression = expression.value
        if isinstance(expression, ast.Call):
            if _unknown_effect(expression.func, receivers):
                return
            if (
                mapping_calls
                and isinstance(expression.func, ast.Attribute)
                and isinstance(expression.func.value, ast.Name)
                and expression.func.value.id in receivers
                and expression.func.attr in {"get", "setdefault", "pop"}
                and 1 <= len(expression.args) <= 2
                and not expression.keywords
                and isinstance(expression.args[0], ast.Constant)
                and isinstance(expression.args[0].value, str)
                and not any(_unknown_effect(arg, receivers) for arg in expression.args)
            ):
                key = (expression.func.value.id, expression.args[0].value)
                witness = state.get(key)
                if witness is not None:
                    observed[(expression.lineno, expression.col_offset, *key)] = witness
            arguments = [
                *expression.args,
                *(item.value for item in expression.keywords),
            ]
            for argument in arguments:
                if _unknown_effect(argument, receivers):
                    break
                for location in _reads(argument, receivers):
                    witness = state.get((location[2], location[3]))
                    if witness is not None:
                        observed[location] = witness
            return
        available = {} if _unknown_effect(node, receivers) else state
        for location in _reads(node, receivers):
            witness = available.get((location[2], location[3]))
            if witness is not None:
                observed[location] = witness

    def condition(
        node: ast.expr, state: Presence | None
    ) -> tuple[Presence | None, Presence | None]:
        """Return facts on true/false paths while recording reads in evaluation order.

        Args:
            node: Boolean or conditional expression being evaluated.
            state: Presence facts available before evaluating the expression.

        Returns:
            The facts valid on the true and false paths, respectively; ``None``
            denotes a path that cannot continue normally.
        """
        if state is None:
            return None, None
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            truthy, falsy = condition(node.operand, state)
            return falsy, truthy
        if isinstance(node, ast.BoolOp):
            if isinstance(node.op, ast.And):
                truthy: Presence | None = dict(state)
                false_paths: list[Presence | None] = []
                for value in node.values:
                    value_true, value_false = condition(value, truthy)
                    false_paths.append(value_false)
                    truthy = value_true
                falsy: Presence | None = None
                for path in false_paths:
                    falsy = _join(falsy, path)
                return truthy, falsy
            truthy_paths: list[Presence | None] = []
            falsy = dict(state)
            for value in node.values:
                value_true, value_false = condition(value, falsy)
                truthy_paths.append(value_true)
                falsy = value_false
            truthy = None
            for path in truthy_paths:
                truthy = _join(truthy, path)
            return truthy, falsy
        if isinstance(node, ast.IfExp):
            if mapping_calls:
                guard = _literal_membership(node.test, receivers)
                if guard is not None:
                    key = guard[:2]
                    witness = state.get(key)
                    if witness is not None:
                        # 条件表达式与真分支可共用起点。以测试位置标识进入分支前的证据。
                        observed[(node.test.lineno, node.test.col_offset, *key)] = witness
            test_true, test_false = condition(node.test, state)
            body_true, body_false = condition(node.body, test_true)
            else_true, else_false = condition(node.orelse, test_false)
            return _join(body_true, else_true), _join(body_false, else_false)

        record(node, state)
        if _unknown_effect(node, receivers):
            return {}, {}
        guard = _literal_membership(node, receivers)
        if guard is None:
            return dict(state), dict(state)
        key = (guard[0], guard[1])
        truthy = dict(state)
        falsy = dict(state)
        if guard[2]:
            truthy[key] = node.lineno
            falsy.pop(key, None)
        else:
            truthy.pop(key, None)
            falsy[key] = node.lineno
        return truthy, falsy

    def walk(
        statements: list[ast.stmt], input_state: Presence | None
    ) -> Presence | None:
        """Propagate presence witnesses through supported lexical control-flow paths.

        Args:
            statements: Ordered statements in the current lexical block.
            input_state: Presence facts established before the block executes.

        Returns:
            Facts valid after normal completion, or ``None`` when all paths exit.
        """
        state = input_state
        for stmt in statements:
            if state is None:
                break
            if isinstance(stmt, ast.If):
                yes, no = condition(stmt.test, state)
                state = _join(walk(stmt.body, yes), walk(stmt.orelse, no))
            elif isinstance(stmt, ast.Assert):
                yes, no = condition(stmt.test, state)
                if stmt.msg is not None and no is not None:
                    condition(stmt.msg, no)
                state = yes
            elif isinstance(stmt, (ast.Return, ast.Raise)):
                value = stmt.value if isinstance(stmt, ast.Return) else stmt.exc
                if value is not None:
                    condition(value, state)
                state = None
            elif isinstance(stmt, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.Expr)):
                condition(stmt, state)
                if _unknown_effect(stmt, receivers) or _receiver_escapes(
                    stmt, receivers
                ):
                    state = {}
                if producer_assignments is not None and stmt in producer_assignments:
                    receiver, keys = producer_assignments[stmt]
                    state.update({(receiver, key): -stmt.lineno for key in keys})
            elif isinstance(stmt, ast.Pass):
                continue
            else:
                # Loops, with, try/except/finally, match and nested declarations may
                # contain exceptional exits, repeated writes or hidden aliases.
                state = {}
        return state

    walk(declaration.body, {})
    return observed
