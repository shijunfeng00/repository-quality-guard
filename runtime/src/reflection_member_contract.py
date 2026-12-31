"""从现有接收者投影提取反射成员的源绑定证据。"""

from __future__ import annotations

import ast
from functools import cache
import hashlib
from pathlib import Path

from .ast_utils import dotted_name, parent_nodes
from .topology_facts import ContractFact, ContractOwnership
from .typed_receiver_graph import (
    declared_receiver_types,
    instance_receiver_name,
    receiver_class,
    function_binding_writes,
)

_REFLECTION_BUILTINS = frozenset({"hasattr", "getattr", "setattr", "delattr"})
_MEMBER_EVIDENCE = "source_bound_reflection_member"
_DYNAMIC_MEMBERS = frozenset(
    {"__getattr__", "__getattribute__", "__setattr__", "__delattr__", "__new__"}
)


def reflection_builtin(
    call: ast.Call, tree: ast.Module, parents: dict[ast.AST, ast.AST]
) -> str | None:
    """认证实际调用目标，词法遮蔽和未知别名保持开放。"""
    from .state_boundary_rules import resolve_lexical_expression_identity

    identity = resolve_lexical_expression_identity(
        call.func, call, tree, parents, _REFLECTION_BUILTINS
    )
    if identity in {f"builtins.{name}" for name in _REFLECTION_BUILTINS}:
        return identity.removeprefix("builtins.")
    return None


def _direct_constructor_fields(cls: ast.ClassDef) -> dict[str, tuple[int, str]]:
    """提取正常返回路径上的直接构造赋值，不将任意注解或条件写入当成员建立。"""
    constructors = [
        part
        for part in cls.body
        if isinstance(part, ast.FunctionDef) and part.name == "__init__"
    ]
    if len(constructors) != 1 or cls.decorator_list or cls.keywords or cls.bases:
        return {}
    constructor = constructors[0]
    receiver = instance_receiver_name(constructor)
    if receiver is None or function_binding_writes(constructor)[receiver]:
        return {}
    if any(
        isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef))
        and part.name in _DYNAMIC_MEMBERS
        for part in cls.body
    ):
        return {}
    result = {}
    for statement in constructor.body:
        if any(
            isinstance(part, (ast.Return, ast.Yield, ast.YieldFrom))
            for part in ast.walk(statement)
        ):
            break
        if (
            not isinstance(statement, (ast.Assign, ast.AnnAssign))
            or statement.value is None
        ):
            continue
        targets = (
            statement.targets
            if isinstance(statement, ast.Assign)
            else [statement.target]
        )
        for target in targets:
            if (
                isinstance(target, ast.Attribute)
                and isinstance(target.value, ast.Name)
                and target.value.id == receiver
            ):
                result[target.attr] = (statement.lineno, dotted_name(statement.value))
    # 直接删除、动态成员改写和类级描述符使固定字段保持未知。
    for member in cls.body:
        if not isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if isinstance(member, (ast.Assign, ast.AnnAssign)):
                targets = (
                    member.targets
                    if isinstance(member, ast.Assign)
                    else [member.target]
                )
                for target in targets:
                    if isinstance(target, ast.Name):
                        result.pop(target.id, None)
            continue
        current = instance_receiver_name(member)
        for part in ast.walk(member):
            if (
                isinstance(part, ast.Attribute)
                and isinstance(part.ctx, ast.Del)
                and isinstance(part.value, ast.Name)
                and part.value.id == current
            ):
                result.pop(part.attr, None)
    return result


def _closed_slots(cls: ast.ClassDef) -> tuple[frozenset[str], int] | None:
    """仅认证无继承、无动态属性协议的字面量 slots 合同。"""
    if cls.bases or cls.keywords or cls.decorator_list:
        return None
    if any(
        isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef))
        and part.name in _DYNAMIC_MEMBERS
        for part in cls.body
    ):
        return None
    assignments = [
        part
        for part in cls.body
        if isinstance(part, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "__slots__" for t in part.targets)
    ]
    if len(assignments) != 1:
        return None
    value = assignments[0].value
    items = value.elts if isinstance(value, (ast.Tuple, ast.List)) else [value]
    if not all(
        isinstance(item, ast.Constant) and isinstance(item.value, str) for item in items
    ):
        return None
    names = frozenset(item.value for item in items)
    if "__dict__" in names:
        return None
    return names, assignments[0].lineno


def reflection_member_contracts(
    graph, methods, classes, declared_fields, fields, injected, witnesses, call_cache
) -> tuple[ContractFact, ...]:
    """使用同一接收者求值结果记录声明成员及实际构造传参候选；外部入口仍开放。"""

    # Keep the memo lifetime local to this scan and key it by the resolved class.
    constructor_fields = cache(_direct_constructor_fields)
    closed_slots = cache(_closed_slots)

    parents_by_path = {}
    results = []
    for owner, function in methods:
        tree = graph.snapshot.units[owner.path].tree
        if tree is None:
            continue
        class_id = f"{owner.module}.{owner.owner}" if owner.owner else ""
        known = fields.get(class_id, {})
        declared = declared_fields.get(class_id, {})
        calls, _ = call_cache[function]
        candidates = [
            call
            for call in calls
            if len(call.args) >= 2
            and isinstance(call.args[1], ast.Constant)
            and isinstance(call.args[1].value, str)
        ]
        if not candidates:
            continue
        parents = parents_by_path.get(owner.path)
        if parents is None:
            parents = parent_nodes(tree)
            parents_by_path[owner.path] = parents
        probes = [
            (call, operation)
            for call in candidates
            if (operation := reflection_builtin(call, tree, parents)) is not None
        ]
        if not probes:
            continue
        _, local, lines = declared_receiver_types(
            graph, owner, function, known, call_cache
        )
        receiver = instance_receiver_name(function) if class_id in classes else None
        if receiver and function_binding_writes(function)[receiver]:
            receiver = None
        for call, operation in probes:
            expression, selector = call.args[0], call.args[1].value
            available = {
                name: typ for name, typ in local.items() if lines[name] < call.lineno
            }
            # 接收者字段若处于构造器，必须在本次探测之前已经完成直接赋值。
            active_fields = known
            if function.name == "__init__" and known:
                established_fields = constructor_fields(classes[class_id])
                active_fields = {
                    name: typ
                    for name, typ in known.items()
                    if name in established_fields
                    and established_fields[name][0] < call.lineno
                }
            resolved = receiver_class(
                graph, owner, expression, available, active_fields, receiver
            )
            if isinstance(expression, ast.Name) and expression.id == receiver:
                resolved = class_id
            observed_injection = False
            origin_parameter = None
            if (
                isinstance(expression, ast.Attribute)
                and isinstance(expression.value, ast.Name)
                and expression.value.id == receiver
                and declared.get(expression.attr) != resolved
            ):
                origin = constructor_fields(classes[class_id]).get(expression.attr)
                if origin is not None:
                    origin_parameter = origin[1]
                    observed_injection = (
                        resolved is not None
                        and injected.get(class_id, {}).get(origin_parameter) == resolved
                    )
                if not observed_injection:
                    continue
            elif (
                isinstance(expression, ast.Name)
                and expression.id not in available
                and expression.id != receiver
                and function.name == "__init__"
            ):
                origin_parameter = expression.id
                resolved = injected.get(class_id, {}).get(origin_parameter)
                observed_injection = (
                    resolved is not None
                    and not function_binding_writes(function)[origin_parameter]
                )
                if not observed_injection:
                    continue
            if resolved not in classes:
                continue
            resolved_class = classes[resolved]
            field = constructor_fields(resolved_class).get(selector)
            method_id = graph.resolve_authored_method(resolved, selector)
            if (
                field is not None
                and function.name == "__init__"
                and isinstance(expression, ast.Name)
                and expression.id == receiver
                and field[0] >= call.lineno
            ):
                field = None
            slot_contract = closed_slots(resolved_class)
            undeclared_slot = (
                operation == "setattr"
                and not observed_injection
                and slot_contract is not None
                and selector not in slot_contract[0]
                and field is None
                and method_id is None
            )
            if field is None and method_id is None and not undeclared_slot:
                continue
            source_owner = graph.nodes[
                resolved if field is not None or undeclared_slot else method_id
            ]
            source_line = (
                slot_contract[1]
                if undeclared_slot
                else field[0]
                if field is not None
                else source_owner.line
            )
            # 声明合同与实际构造供参观察分开；Any 入口不能据有限观察升级为 Error。
            evidence = [
                _MEMBER_EVIDENCE,
                f"member_owner={resolved}",
                f"member_source={source_owner.path}:{source_line}",
                "member_source_sha256="
                + hashlib.sha256(
                    graph.snapshot.units[source_owner.path].source.encode()
                ).hexdigest(),
                "member_origin=undeclared_slot"
                if undeclared_slot
                else "member_origin=constructor_direct_assignment"
                if field is not None
                else "member_origin=authored_method",
                "runtime_dispatch=OPEN",
            ]
            if observed_injection:
                evidence.append("receiver_origin=observed_constructor_argument")
                evidence.extend(
                    f"constructor_call={caller}:{path}:{line}:"
                    + hashlib.sha256(
                        graph.snapshot.units[path].source.encode()
                    ).hexdigest()
                    for caller, path, line in sorted(
                        witnesses.get((class_id, origin_parameter, resolved), ())
                    )
                )
            else:
                evidence.append("receiver_origin=source_declared_or_constructed")
            results.append(
                ContractFact(
                    path=Path(owner.path),
                    line=call.lineno,
                    receiver=dotted_name(expression),
                    ownership=ContractOwnership.UNKNOWN
                    if observed_injection
                    else ContractOwnership.INTERNAL_FORMAL,
                    confidence="medium" if observed_injection else "high",
                    operation=operation,
                    selector=selector,
                    owner_id=owner.node_id,
                    evidence=tuple(evidence),
                )
            )
    return tuple(
        sorted(
            set(results),
            key=lambda fact: (
                fact.path.as_posix(),
                fact.line,
                fact.receiver,
                fact.operation,
                fact.selector,
                fact.owner_id,
            ),
        )
    )


def member_contracts_for_path(topology, path: Path) -> tuple[ContractFact, ...]:
    """选取已认证成员来源事实，供收集器、规则以及增量缓存共享。"""
    if topology is None:
        return ()
    return tuple(
        fact
        for fact in topology.contracts
        if fact.path == path and _MEMBER_EVIDENCE in fact.evidence
    )


def member_contract_at(
    facts: tuple[ContractFact, ...],
    line: int,
    receiver: str,
    operation: str,
    selector: str,
) -> ContractFact | None:
    """仅使用唯一匹配的调用位置及成员合同。"""
    matches = {
        fact
        for fact in facts
        if (fact.line, fact.receiver, fact.operation, fact.selector)
        == (line, receiver, operation, selector)
    }
    return next(iter(matches)) if len(matches) == 1 else None
