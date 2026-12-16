from __future__ import annotations

import ast
import hashlib
import re
from dataclasses import dataclass

from .ast_utils import dotted_name, enclosing_class_name
from .core_rule_contract import CoreQualityRule
from .config import is_test_path
from .model import Finding
from .reflection_member_contract import member_contract_at, reflection_builtin
from .topology_facts import ContractFact, ContractOwnership
from .lexical_scope_facts import function_scope_facts
from .policy_common import ParsedModule

UPPERCASE_CONSTANT_PATTERN = re.compile(r"^_?[A-Z][A-Z0-9_]*$")
MIN_DUNDER_NAME_LENGTH = 5
MIN_REFLECTION_MEMBER_ARGS = 2
MIN_UNBOUND_DUNDER_ATTRIBUTE_ARGS = 2
REFLECTION_CALLS = frozenset(
    {
        "delattr",
        "getattr",
        "hasattr",
        "setattr",
        "vars",
        "builtins.delattr",
        "builtins.getattr",
        "builtins.hasattr",
        "builtins.setattr",
        "builtins.vars",
        "inspect.getattr_static",
        "inspect.getmembers",
        "inspect.getmembers_static",
        "operator.attrgetter",
        "operator.methodcaller",
    }
)
REFLECTION_BROAD_CALLS = frozenset(
    {
        "vars",
        "builtins.vars",
        "inspect.getmembers",
        "inspect.getmembers_static",
        "operator.methodcaller",
    }
)
REFLECTION_DUNDER_CALLS = frozenset({"__delattr__", "__getattribute__", "__setattr__"})
REFLECTION_DUNDER_ATTRIBUTES = frozenset(
    {
        "__bases__",
        "__delattr__",
        "__dict__",
        "__getattribute__",
        "__mro__",
        "__setattr__",
        "__subclasses__",
    }
)
PATCH_CALLS = frozenset(
    {
        "mock.patch",
        "mock.patch.object",
        "unittest.mock.patch",
        "unittest.mock.patch.object",
    }
)
REFLECTION_SUBSCRIPT_NAMES = frozenset(
    {"delattr", "getattr", "hasattr", "setattr", "vars"}
)
REFLECTION_CALLABLE_KEYWORDS = frozenset(
    {"callback", "factory", "func", "function", "handler", "key", "target"}
)
REFLECTION_CALLABLE_ARGUMENT_LOOKUP = {
    "filter": frozenset({0}),
    "functools.partial": frozenset({0}),
    "map": frozenset({0}),
    "threading.Thread": frozenset({1}),
    "concurrent.futures.Executor.submit": frozenset({0}),
}
SCALAR_CONSTANT_TYPES = (str, bytes, int, float, complex, bool)


def _reflection_aliases(
    parsed: ParsedModule,
    assignments: list[ast.Assign | ast.AnnAssign],
) -> tuple[dict[str, str], dict[str, str]]:
    """固定点解析反射函数别名和静态字符串赋值链。"""
    constant_lookup: dict[str, str] = {}
    pending = [
        (target.id, assignment.value)
        for assignment in assignments
        for target in (
            assignment.targets
            if isinstance(assignment, ast.Assign)
            else [assignment.target]
        )
        if isinstance(target, ast.Name)
    ]
    while pending:
        unresolved: list[tuple[str, ast.expr]] = []
        progress = False
        for name, expression in pending:
            value = _reflection_member_name(expression, constant_lookup)
            if value:
                constant_lookup[name] = value
                progress = True
            else:
                unresolved.append((name, expression))
        if not progress:
            break
        pending = unresolved

    alias_lookup = {
        local_name: imported_name
        for local_name, imported_name in parsed.facts.imports.items()
        if imported_name in REFLECTION_CALLS
    }
    alias_lookup.update({name: name for name in REFLECTION_SUBSCRIPT_NAMES})
    changed = True
    while changed:
        changed = False
        for assignment in assignments:
            source = dotted_name(assignment.value)
            root, separator, suffix = source.partition(".")
            imported_root = parsed.facts.imports.get(root, root)
            imported_source = (
                f"{imported_root}.{suffix}" if separator else imported_root
            )
            resolved = alias_lookup.get(source, imported_source)
            if (
                resolved not in REFLECTION_CALLS
                and resolved.rsplit(".", 1)[-1] not in REFLECTION_DUNDER_CALLS
            ):
                continue
            targets = (
                assignment.targets
                if isinstance(assignment, ast.Assign)
                else [assignment.target]
            )
            for target in targets:
                if (
                    isinstance(target, ast.Name)
                    and alias_lookup.get(target.id) != resolved
                ):
                    alias_lookup[target.id] = resolved
                    changed = True
    return alias_lookup, constant_lookup


def _reflection_bindings(
    parsed: ParsedModule,
    parents: dict[ast.AST, ast.AST],
    assignments: list[ast.Assign | ast.AnnAssign],
    alias_lookup: dict[str, str],
) -> dict[str, list[tuple[ast.AST | None, int]]]:
    """把接收反射结果的名称或属性映射回原始反射调用。"""
    bindings: dict[str, list[tuple[ast.AST | None, int]]] = {}
    for assignment in assignments:
        value = assignment.value
        if not isinstance(value, ast.Call):
            continue
        raw = dotted_name(value.func)
        root, separator, suffix = raw.partition(".")
        imported_root = parsed.facts.imports.get(root, root)
        imported_target = f"{imported_root}.{suffix}" if separator else imported_root
        resolved = alias_lookup.get(raw, imported_target)
        call_attribute = (
            value.func.attr if isinstance(value.func, ast.Attribute) else ""
        )
        if (
            resolved not in REFLECTION_CALLS
            and resolved.rsplit(".", 1)[-1] not in REFLECTION_DUNDER_CALLS
            and call_attribute not in REFLECTION_DUNDER_CALLS
        ):
            continue
        scope: ast.AST | None = assignment
        while scope in parents and not isinstance(
            scope, (ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            scope = parents[scope]
        if not isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
            scope = None
        targets = (
            assignment.targets
            if isinstance(assignment, ast.Assign)
            else [assignment.target]
        )
        for target in targets:
            binding = dotted_name(target)
            if binding:
                bindings.setdefault(binding, []).append((scope, id(value)))
    return bindings


def _reflection_member_name(
    node: ast.AST | None, constant_lookup: dict[str, str]
) -> str:
    """静态还原反射成员名，覆盖常量、拼接、f-string、format 与 join。"""
    result = ""
    match node:
        case ast.Constant(value=str() as value):
            result = value
        case ast.Name(id=name):
            result = constant_lookup.get(name, "")
        case ast.BinOp(left=left_node, op=ast.Add(), right=right_node):
            left = _reflection_member_name(left_node, constant_lookup)
            right = _reflection_member_name(right_node, constant_lookup)
            result = left + right if left and right else ""
        case ast.JoinedStr(values=parts) if all(
            isinstance(item, (ast.Constant, ast.FormattedValue)) for item in parts
        ):
            values = [
                item.value
                if isinstance(item, ast.Constant)
                else _reflection_member_name(item.value, constant_lookup)
                for item in parts
            ]
            result = (
                "".join(values)
                if all(isinstance(item, str) and item for item in values)
                else ""
            )
        case ast.Call(
            func=ast.Attribute(value=base_node, attr="join"),
            args=[ast.List(elts=items) | ast.Tuple(elts=items)],
            keywords=[],
        ):
            base = _reflection_member_name(base_node, constant_lookup)
            values = [_reflection_member_name(item, constant_lookup) for item in items]
            result = base.join(values) if base and all(values) else ""
        case ast.Call(
            func=ast.Attribute(value=base_node, attr="format"),
            args=args,
            keywords=[],
        ):
            base = _reflection_member_name(base_node, constant_lookup)
            values = [_reflection_member_name(item, constant_lookup) for item in args]
            result = _render_reflection_format(base, values)
        case _:
            pass
    return result


def _render_reflection_format(base: str, values: list[str]) -> str:
    """按反射成员名支持的空字段/数字字段语法求值 format 模板。

    不执行任意 format 协议；不完整的参数或其他花括号语法返回未知名称。
    """
    result = ""
    fields = list(re.finditer(r"\{(\d*)\}", base))
    raw_indexes = [match.group(1) for match in fields]
    indexes = [
        int(raw) if raw else sum(not previous for previous in raw_indexes[:position])
        for position, raw in enumerate(raw_indexes)
    ]
    valid_template = bool(fields) and "{" not in re.sub(r"\{\d*\}", "", base)
    if (
        base
        and all(values)
        and valid_template
        and all(index < len(values) for index in indexes)
    ):
        rendered = base
        for match, index in zip(fields, indexes, strict=True):
            rendered = rendered.replace(match.group(0), values[index], 1)
        result = rendered
    return result


def _runtime_patch_owners(parsed: ParsedModule) -> frozenset[str]:
    """仅保留原运行时类/模块补丁规则所需的来源名称。"""
    return frozenset(parsed.facts.imports) | frozenset(
        statement.name
        for statement in parsed.tree.body
        if isinstance(statement, ast.ClassDef)
    )


def _reflection_context(
    parsed: ParsedModule,
    parents: dict[ast.AST, ast.AST],
) -> tuple[dict[str, str], set[int], dict[str, str], frozenset[str]]:
    """收集反射别名、调用传播、静态字符串和可确认契约名称。"""
    assignments = [
        node
        for node in parsed.nodes
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None
    ]
    alias_lookup, constant_lookup = _reflection_aliases(parsed, assignments)
    bindings = _reflection_bindings(parsed, parents, assignments, alias_lookup)
    propagated = True
    while propagated:
        propagated = False
        for assignment in assignments:
            source = dotted_name(assignment.value)
            if source not in bindings:
                continue
            targets = (
                assignment.targets
                if isinstance(assignment, ast.Assign)
                else [assignment.target]
            )
            for target in targets:
                binding = dotted_name(target)
                if not binding:
                    continue
                missing = [
                    item
                    for item in bindings[source]
                    if item not in bindings.get(binding, ())
                ]
                if missing:
                    bindings.setdefault(binding, []).extend(missing)
                    propagated = True

    patch_owners = _runtime_patch_owners(parsed)

    invoked: set[int] = set()
    for call in parsed.calls:
        parent = parents.get(call)
        if isinstance(parent, ast.Call) and parent.func is call:
            invoked.add(id(call))

        raw_target = dotted_name(call.func)
        root, separator, suffix = raw_target.partition(".")
        imported_root = parsed.facts.imports.get(root, root)
        call_target = f"{imported_root}.{suffix}" if separator else imported_root
        callable_bindings = [raw_target]
        callable_bindings.extend(
            dotted_name(argument)
            for index, argument in enumerate(call.args)
            if index in REFLECTION_CALLABLE_ARGUMENT_LOOKUP.get(call_target, ())
        )
        callable_bindings.extend(
            dotted_name(keyword.value)
            for keyword in call.keywords
            if keyword.arg in REFLECTION_CALLABLE_KEYWORDS
        )
        invoked.update(
            _invoked_reflection_origins_for_call(
                call, parents, bindings, callable_bindings
            )
        )
    return alias_lookup, invoked, constant_lookup, patch_owners


def _invoked_reflection_origins_for_call(
    call: ast.Call,
    parents: dict[ast.AST, ast.AST],
    bindings: dict[str, list[tuple[ast.AST | None, int]]],
    callable_bindings: list[str],
) -> set[int]:
    """解析一次调用中按词法作用域可见的反射来源。"""
    scope_chain: list[ast.AST] = []
    scope: ast.AST | None = call
    while scope in parents:
        scope = parents[scope]
        if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
            scope_chain.append(scope)

    invoked: set[int] = set()
    for binding in dict.fromkeys(
        item for item in callable_bindings if item and item in bindings
    ):
        origins = bindings[binding]
        owner_origins = {
            owner: [
                origin
                for candidate_owner, origin in origins
                if candidate_owner is owner
            ]
            for owner in (*scope_chain, None)
        }
        visible_owner = next(
            (owner for owner in scope_chain if owner_origins[owner]), None
        )
        invoked.update(owner_origins[visible_owner])
    return invoked


@dataclass(slots=True, frozen=True)
class _ReflectionCallFacts:
    """一次反射调用已经解析出的稳定静态事实。

    Fields: target, receiver, member_name, private_member, broad_reflection, invoked, receiver_node."""

    target: str
    receiver: str
    member_name: str
    private_member: bool
    broad_reflection: bool
    invoked: bool
    receiver_node: ast.AST | None


def _reflection_call_facts(
    parsed: ParsedModule,
    node: ast.Call,
    alias_lookup: dict[str, str],
    invoked_reflections: set[int],
    constant_lookup: dict[str, str],
) -> _ReflectionCallFacts | None:
    """解析一次反射调用的目标、接收者、成员名和严重性事实。"""
    raw_target = dotted_name(node.func)
    root, separator, suffix = raw_target.partition(".")
    imported_root = parsed.facts.imports.get(root, root)
    imported_target = f"{imported_root}.{suffix}" if separator else imported_root
    resolved_target = alias_lookup.get(raw_target, imported_target)
    reflected_subscript = False
    if isinstance(node.func, ast.Subscript):
        reflected_name = _reflection_member_name(node.func.slice, constant_lookup)
        base = dotted_name(node.func.value)
        reflected_subscript = bool(
            reflected_name in REFLECTION_SUBSCRIPT_NAMES
            and (
                base in {"__builtins__", "builtins.__dict__"}
                or isinstance(node.func.value, ast.Call)
            )
        )
        if reflected_subscript:
            resolved_target = f"dynamic[{reflected_name}]"

    call_attribute = node.func.attr if isinstance(node.func, ast.Attribute) else ""
    is_dunder_reflection = not REFLECTION_DUNDER_CALLS.isdisjoint(
        (resolved_target.rsplit(".", 1)[-1], call_attribute)
    )
    reflection_call = (
        resolved_target in REFLECTION_CALLS
        or is_dunder_reflection
        or reflected_subscript
    )
    if not reflection_call:
        return None

    canonical_target = alias_lookup.get(raw_target, resolved_target)
    if call_attribute in REFLECTION_DUNDER_CALLS and not canonical_target:
        canonical_target = call_attribute
    receiver_node, member_node = _reflection_member_nodes(
        node, canonical_target, call_attribute
    )

    member_name = _reflection_member_name(member_node, constant_lookup)
    private_member = single_private_name(member_name)
    broad_reflection = bool(
        canonical_target in REFLECTION_BROAD_CALLS
        or reflected_subscript
        or is_dunder_reflection
    )
    invoked = (
        id(node) in invoked_reflections or canonical_target == "operator.methodcaller"
    )
    receiver = dotted_name(receiver_node) if receiver_node is not None else ""
    return _ReflectionCallFacts(
        target=canonical_target,
        receiver=receiver,
        member_name=member_name,
        private_member=private_member,
        broad_reflection=broad_reflection,
        invoked=invoked,
        receiver_node=receiver_node,
    )


def _reflection_member_nodes(
    node: ast.Call, canonical_target: str, call_attribute: str
) -> tuple[ast.AST | None, ast.AST | None]:
    """按内置反射、绑定/非绑定 dunder 和 operator 协议定位参数。

    返回原始 AST 接收者与成员名节点，未知或缺失参数保留 None。
    """
    member_node: ast.AST | None = None
    receiver_node: ast.AST | None = node.args[0] if node.args else None
    if call_attribute in REFLECTION_DUNDER_CALLS:
        bound_receiver = (
            node.func.value if isinstance(node.func, ast.Attribute) else None
        )
        if (
            dotted_name(bound_receiver) in {"object", "type"}
            and len(node.args) >= MIN_UNBOUND_DUNDER_ATTRIBUTE_ARGS
        ):
            receiver_node, member_node = node.args[0], node.args[1]
        else:
            receiver_node = bound_receiver
            member_node = node.args[0] if node.args else None
    elif canonical_target in {"operator.attrgetter", "operator.methodcaller"}:
        receiver_node = None
        member_node = node.args[0] if node.args else None
    elif len(node.args) >= MIN_REFLECTION_MEMBER_ARGS:
        member_node = node.args[1]

    return receiver_node, member_node


def _module_value_assignments(tree: ast.Module) -> list[tuple[ast.expr, ast.expr]]:
    """Resolve module assignments in lexical order while tracking PEP 613 imports.

    A TypeAlias annotation must refer to the actual typing package at its
    declaration site. A shadowed import or local lookalike is not evidence.
    """
    assignments: list[tuple[ast.expr, ast.expr]] = []
    markers: set[str] = set()
    modules: set[str] = set()
    for statement in tree.body:
        if isinstance(statement, (ast.Import, ast.ImportFrom)):
            for alias in statement.names:
                local = alias.asname or alias.name.split(".", 1)[0]
                markers.discard(local)
                modules.discard(local)
                if (
                    isinstance(statement, ast.ImportFrom)
                    and statement.module in {"typing", "typing_extensions"}
                    and alias.name == "TypeAlias"
                ):
                    markers.add(local)
                if isinstance(statement, ast.Import) and alias.name in {
                    "typing",
                    "typing_extensions",
                }:
                    modules.add(local)
            continue
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            markers.discard(statement.name)
            modules.discard(statement.name)
            continue
        if isinstance(statement, ast.Assign):
            assignments.extend(
                (target, statement.value) for target in statement.targets
            )
            targets = statement.targets
        elif isinstance(statement, ast.AnnAssign):
            annotation = statement.annotation
            is_type_alias = (
                isinstance(annotation, ast.Name) and annotation.id in markers
            ) or (
                isinstance(annotation, ast.Attribute)
                and annotation.attr == "TypeAlias"
                and isinstance(annotation.value, ast.Name)
                and annotation.value.id in modules
            )
            if statement.value is not None and not is_type_alias:
                assignments.append((statement.target, statement.value))
            targets = (statement.target,)
        else:
            continue
        for target in targets:
            for node in ast.walk(target):
                if isinstance(node, ast.Name):
                    markers.discard(node.id)
                    modules.discard(node.id)
    return assignments


class ModuleConstantNamingRule(CoreQualityRule[ParsedModule]):
    """Check names of module-level immutable constant assignments.

    QG150 consumes an already parsed module and retains source declaration locations.
    """

    code = "QG150"

    def evaluate(self, parsed: ParsedModule) -> list[Finding]:
        """Check parsed module assignments for immutable constants.

        Report each non-uppercase declaration at its original position.

        Args:
            parsed: ParsedModule input consumed by this detector.

        Returns:
            Findings backed by the supplied evidence, or an empty list."""
        findings: list[Finding] = []
        for target, value in _module_value_assignments(parsed.tree):
            if not isinstance(target, ast.Name) or UPPERCASE_CONSTANT_PATTERN.match(
                target.id
            ):
                continue
            if target.id[:2] == target.id[-2:] == "__":
                continue
            pending = [value]
            constant_value = True
            while pending:
                candidate = pending.pop()
                match candidate:
                    case ast.Tuple(elts=elements):
                        pending.extend(elements)
                    case ast.Constant(value=scalar) if isinstance(
                        scalar, SCALAR_CONSTANT_TYPES
                    ):
                        pass
                    case _:
                        constant_value = False
                        break
            if not constant_value:
                continue
            findings.append(
                parsed.facts.make_finding(
                    target,
                    self.code,
                    f"模块级常量 `{target.id}` 应使用全大写命名。",
                    symbol=(
                        f"{parsed.facts.module}.{target.id}"
                        if parsed.facts.module
                        else target.id
                    ),
                    severity="warning",
                    confidence="high",
                    suggestion=(
                        "文件级字符串、数值或元组常量使用 REACT_SKILLS_PROMPT "
                        "这类全大写名称；局部变量放入函数内部。"
                    ),
                    evidence={"name": target.id, "value_kind": type(value).__name__},
                )
            )
        return findings


def _runtime_contract_patch_findings(
    parsed: ParsedModule,
    node: ast.AST,
    patch_owners: frozenset[str],
) -> list[Finding]:
    """检查 production monkey patch、类/模块属性替换和 patch API。"""
    if isinstance(node, ast.Call):
        raw_target = dotted_name(node.func)
        root, separator, suffix = raw_target.partition(".")
        imported_root = parsed.facts.imports.get(root, root)
        call_target = f"{imported_root}.{suffix}" if separator else imported_root
        if call_target not in PATCH_CALLS and not raw_target.endswith(
            ("monkeypatch.setattr", "monkeypatch.delattr")
        ):
            return []
        return [
            parsed.facts.make_finding(
                node,
                "QG186",
                f"生产代码通过 `{call_target}` 安装运行时补丁。",
                symbol=parsed.facts.module,
                severity="critical",
                confidence="high",
                suggestion=(
                    "若该文件是 unittest 用例，请迁移到 tests/ 下的 rqgtest.TestCase，"
                    "由测试框架调用真实入口并独立核验预期值。"
                    "生产代码请修改权威实现、使用显式依赖注入或正式插件注册接口。"
                ),
                evidence={"patch_api": call_target, "test_context": False},
            )
        ]
    if isinstance(node, ast.Assign):
        targets = node.targets
    elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
        targets = [node.target]
    elif isinstance(node, ast.Delete):
        targets = node.targets
    else:
        return []
    findings: list[Finding] = []
    for target_node in targets:
        if not isinstance(target_node, ast.Attribute):
            continue
        receiver = dotted_name(target_node.value)
        receiver_root = receiver.partition(".")[0]
        runtime_patch = bool(
            receiver_root in patch_owners
            or receiver.endswith(".__class__")
            or (
                isinstance(target_node.value, ast.Call)
                and dotted_name(target_node.value.func) == "type"
            )
        )
        if not runtime_patch:
            continue
        findings.append(
            parsed.facts.make_finding(
                target_node,
                "QG186",
                f"生产代码在运行时修改类或模块契约 `{receiver}.{target_node.attr}`。",
                symbol=parsed.facts.module,
                severity="critical",
                confidence="high",
                suggestion=(
                    "禁止 monkey patch、运行时替换方法或修改导入模块/类属性；"
                    "应修改权威定义、显式注入依赖或使用正式扩展接口。"
                ),
                evidence={
                    "receiver": receiver,
                    "member_name": target_node.attr,
                    "operation": type(node).__name__,
                    "test_context": False,
                },
            )
        )
    return findings


def _class_written_fields(node: ast.ClassDef) -> set[str]:
    """从直接方法的赋值目标收集当前类确实拥有的实例字段。"""
    written: set[str] = set()
    methods = (
        item
        for item in node.body
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
    )
    for method in methods:
        writes = (
            item
            for item in ast.walk(method)
            if isinstance(item, (ast.Assign, ast.AnnAssign, ast.AugAssign))
        )
        for assignment in writes:
            targets = (
                assignment.targets
                if isinstance(assignment, ast.Assign)
                else [assignment.target]
            )
            written.update(
                field.attr
                for target in targets
                for field in ast.walk(target)
                if isinstance(field, ast.Attribute)
                and isinstance(field.value, ast.Name)
                and field.value.id in {"self", "cls"}
            )
    return written


def _class_owned_members(node: ast.ClassDef) -> frozenset[str]:
    """汇总当前类直接定义的成员，而不是把继承的成员视为自己拥有。"""
    names = {
        statement.name
        for statement in node.body
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }
    names.update(_class_written_fields(node))
    assignments = (
        statement
        for statement in node.body
        if isinstance(statement, (ast.Assign, ast.AnnAssign))
    )
    for assignment in assignments:
        targets = (
            assignment.targets
            if isinstance(assignment, ast.Assign)
            else [assignment.target]
        )
        names.update(
            item.id
            for target in targets
            for item in ast.walk(target)
            if isinstance(item, ast.Name)
        )
    return frozenset(names)


def _static_class_bases(parsed: ParsedModule, node: ast.ClassDef) -> tuple[str, ...]:
    """用当前模块的显式 import 事实解析直接父类，不猜测动态继承。"""
    resolved: list[str] = []
    for base in node.bases:
        raw = dotted_name(base)
        if not raw:
            continue
        root, separator, suffix = raw.partition(".")
        if root in parsed.facts.imports:
            name = parsed.facts.imports[root]
            resolved.append(name + ("." + suffix if separator else ""))
        else:
            resolved.append(parsed.facts.module + "." + raw if not separator else raw)
    return tuple(resolved)


def private_class_ownership(
    modules: list[ParsedModule],
) -> tuple[dict[str, frozenset[str]], dict[str, tuple[str, ...]]]:
    """建立类成员归属与静态父类边，不猜测运行时类型。

    Args:
        modules: 仓库内已解析模块及其直接所有权事实。

    Returns:
        类限定名到自身成员和直接父类的索引。
    """
    members: dict[str, frozenset[str]] = {}
    bases: dict[str, tuple[str, ...]] = {}
    for parsed in modules:
        for node in parsed.nodes:
            if not isinstance(node, ast.ClassDef):
                continue
            prefix = _lexical_class_id(parsed, node) or parsed.facts.module
            name = f"{prefix}.{node.name}"
            members[name] = _class_owned_members(node)
            bases[name] = _static_class_bases(parsed, node)
    return members, bases


def _private_inherited(
    name: str,
    member: str,
    members: dict[str, frozenset[str]],
    bases: dict[str, tuple[str, ...]],
) -> bool:
    """仅在父类实际声明该 private 而当前类未拥有时判为越界。"""
    if name in members and member in members[name]:
        return False
    pending = list(bases[name]) if name in bases else []
    seen = {name}
    while pending:
        base = pending.pop()
        if base in seen:
            continue
        seen.add(base)
        if base in members and member in members[base]:
            return True
        if base in bases:
            pending.extend(bases[base])
    return False


def _lexical_class_id(parsed: ParsedModule, node: ast.AST) -> str:
    """返回节点所在的词法类限定名。

    Args:
        parsed: 节点所属已解析模块。
        node: 当前语法节点。

    Returns:
        所属类的模块限定名；模块级节点为空字符串。
    """
    owners: list[str] = []
    current: ast.AST | None = node
    while current in parsed.parents:
        current = parsed.parents[current]
        if isinstance(current, ast.ClassDef):
            owners.append(current.name)
    return ".".join((parsed.facts.module, *reversed(owners))) if owners else ""


@dataclass(frozen=True)
class PrivateOwnershipContext:
    """One already-parsed private-boundary event and its shared ownership facts.

    Fields: parsed, node, project_name, ownership, reflection."""

    parsed: ParsedModule
    node: ast.AST
    project_name: str
    ownership: tuple[dict[str, frozenset[str]], dict[str, tuple[str, ...]]] | None = (
        None
    )
    reflection: _ReflectionCallFacts | None = None


class PrivateOwnershipRule(CoreQualityRule[PrivateOwnershipContext]):
    """QG149 exclusively owns import, member, reflection and export judgments.

    The rule evaluates its supplied analysis context and reports evidence-backed findings."""

    code = "QG149"

    def evaluate(self, context: PrivateOwnershipContext) -> list[Finding]:
        """Re-use parser facts while preserving the visitor's discovery order.

        Args:
            context: Precollected typed analysis facts for this rule.

        Returns:
            Findings backed by the supplied evidence, or an empty list."""
        node = context.node
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            return self._import_findings(context.parsed, node, context.project_name)
        if isinstance(node, ast.Attribute):
            return self._attribute_findings(
                context.parsed, node, context.ownership, context.project_name
            )
        if isinstance(node, ast.Call) and context.reflection is not None:
            return self._test_reflection_findings(
                context.parsed, node, context.reflection, context.project_name
            )
        if isinstance(node, ast.Module):
            return self._export_findings(context.parsed, context.project_name)
        return []

    def _export_findings(
        self, parsed: ParsedModule, project_name: str = ""
    ) -> list[Finding]:
        """拒绝把模块的私有定义通过 __all__ 或公开别名发布。"""
        declared_private = {
            statement.name
            for statement in parsed.tree.body
            if isinstance(
                statement, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
            )
            and single_private_name(statement.name)
        }
        declared_private.update(
            target.id
            for statement in parsed.tree.body
            if isinstance(statement, (ast.Assign, ast.AnnAssign))
            for target in (
                statement.targets
                if isinstance(statement, ast.Assign)
                else [statement.target]
            )
            if isinstance(target, ast.Name) and single_private_name(target.id)
        )
        findings: list[Finding] = []
        for statement in parsed.tree.body:
            if not isinstance(statement, (ast.Assign, ast.AnnAssign)):
                continue
            targets = (
                statement.targets
                if isinstance(statement, ast.Assign)
                else [statement.target]
            )
            if statement.value is None:
                continue
            findings.extend(
                self._all_exports(parsed, targets, statement.value, project_name)
            )
            findings.extend(
                self._alias_exports(
                    parsed, statement, targets, declared_private, project_name
                )
            )
        return findings

    def _all_exports(
        self,
        parsed: ParsedModule,
        targets: list[ast.expr],
        value: ast.expr,
        project_name: str,
    ) -> list[Finding]:
        """将 __all__ 中静态可证明的私有导出逐项报告。"""
        if not any(
            isinstance(target, ast.Name) and target.id == "__all__"
            for target in targets
        ):
            return []
        if not isinstance(value, (ast.List, ast.Tuple, ast.Set)):
            return []
        items = [
            item
            for item in value.elts
            if isinstance(item, ast.Constant)
            and isinstance(item.value, str)
            and single_private_name(item.value)
        ]
        return [
            parsed.facts.make_finding(
                item,
                "QG149",
                f"__all__ 不得对外暴露私有符号 `{item.value}`。",
                symbol=parsed.facts.module,
                severity="warning"
                if (
                    parsed.facts.test_context
                    or is_test_path(parsed.facts.path, project_name)
                )
                else "critical",
                confidence="high",
                suggestion="私有符号必须保持模块内部所有权；需要导出的定义须使用公开名称。",
                evidence={"private_name": item.value, "export": "__all__"},
            )
            for item in items
        ]

    def _alias_exports(
        self,
        parsed: ParsedModule,
        statement: ast.Assign | ast.AnnAssign,
        targets: list[ast.expr],
        declared_private: set[str],
        project_name: str,
    ) -> list[Finding]:
        """拒绝把同一模块的私有变量或定义直接赋值到公开别名。"""
        value = statement.value
        if not isinstance(value, ast.Name) or value.id not in declared_private:
            return []
        exported = [
            target
            for target in targets
            if isinstance(target, ast.Name) and not single_private_name(target.id)
        ]
        return [
            parsed.facts.make_finding(
                statement,
                "QG149",
                f"公开别名 `{target.id}` 重导出模块私有定义 `{value.id}`。",
                symbol=parsed.facts.module,
                severity="warning"
                if (
                    parsed.facts.test_context
                    or is_test_path(parsed.facts.path, project_name)
                )
                else "critical",
                confidence="high",
                suggestion="不要为私有定义创建公开别名；确有公开契约需求时应正式公开原始定义。",
                evidence={"private_name": value.id, "export": target.id},
            )
            for target in exported
        ]

    def _import_findings(
        self,
        parsed: ParsedModule,
        node: ast.Import | ast.ImportFrom,
        project_name: str = "",
    ) -> list[Finding]:
        """检查导入语句是否跨模块依赖单下划线 private 符号。

        Args:
            parsed: 当前已解析模块及其静态事实。
            node: 待检查的 import 或 from-import 语句。
            project_name: Profile 显式声明的非阻断路径归属。

        Returns:
            当前导入语句产生的 private 边界发现。
        """
        findings: list[Finding] = []
        for alias in node.names:
            local_name = alias.asname or alias.name.split(".", 1)[0]
            private_parts = []
            if isinstance(node, ast.ImportFrom):
                private_parts.extend(
                    part
                    for part in (node.module or "").split(".")
                    if single_private_name(part)
                )
            private_parts.extend(
                part for part in alias.name.split(".") if single_private_name(part)
            )
            if not private_parts:
                continue
            test_context = parsed.facts.test_context or is_test_path(
                parsed.facts.path, project_name
            )
            findings.append(
                parsed.facts.make_finding(
                    node,
                    "QG149",
                    f"跨模块导入私有符号 `{alias.name}`。",
                    symbol=parsed.facts.module,
                    severity="warning" if test_context else "critical",
                    confidence="high",
                    suggestion=(
                        "测试代码仅可为验证内部不变量或回归行为有限访问私有符号，"
                        "不要为测试新增生产 public API；运行时代码需要正式公开接口。"
                        if test_context
                        else "需要被其他模块使用的函数、变量或模块应改为公开名称；"
                        "不得通过 __init__.py、别名或 __all__ 重导出私有实现。"
                    ),
                    evidence={
                        "private_parts": private_parts,
                        "local_name": local_name,
                        "test_context": test_context,
                    },
                )
            )
        return findings

    def _attribute_findings(
        self,
        parsed: ParsedModule,
        node: ast.Attribute,
        ownership: tuple[dict[str, frozenset[str]], dict[str, tuple[str, ...]]] | None,
        project_name: str,
    ) -> list[Finding]:
        """Judge private ownership after QG183 dunder policy has been handled."""
        parents = parsed.parents
        test_context = parsed.facts.test_context or is_test_path(
            parsed.facts.path, project_name
        )
        receiver = dotted_name(node.value)
        current_class = enclosing_class_name(node, parents)
        if not single_private_name(node.attr):
            return []
        allowed, inherited_private, super_access = _private_attribute_allowed(
            parsed, node, parents, ownership or private_class_ownership([parsed])
        )
        if allowed:
            return []
        return [
            parsed.facts.make_finding(
                node,
                "QG149",
                f"外部访问私有成员 `{receiver}.{node.attr}`。",
                symbol=parsed.facts.module,
                severity="warning" if test_context else "critical",
                confidence="high" if receiver else "medium",
                suggestion=(
                    "测试代码仅可为验证内部不变量或回归行为有限访问私有成员，"
                    "优先集中在 Test 类、fixture 或测试模块中，不要为测试新增生产 public API。"
                    if test_context
                    else "单下划线方法和变量只能在定义类或模块内部使用；"
                    "若需要被其他类或模块调用，应移除下划线并把它作为正式公开接口维护。"
                ),
                evidence={
                    "receiver": receiver,
                    "attribute": node.attr,
                    "current_class": current_class,
                    "inherited_private": inherited_private,
                    "super_access": super_access,
                    "test_context": test_context,
                },
            )
        ]

    def _test_reflection_findings(
        self,
        parsed: ParsedModule,
        node: ast.Call,
        facts: _ReflectionCallFacts,
        project_name: str,
    ) -> list[Finding]:
        """Own the QG149 test-only dynamic private-access judgment."""
        parents = parsed.parents
        target, receiver, member_name = facts.target, facts.receiver, facts.member_name
        private_member = facts.private_member
        current_class = enclosing_class_name(node, parents)
        allowed_private = receiver in {"self", "cls"} or bool(
            current_class and receiver == current_class
        )
        if not private_member or allowed_private:
            return []
        return [
            parsed.facts.make_finding(
                node,
                "QG149",
                f"测试代码通过 `{target}` 动态访问私有符号 `{receiver}.{member_name}`。",
                symbol=parsed.facts.module,
                severity="warning",
                confidence="high" if receiver else "medium",
                suggestion="测试代码只可在明确回归场景中有限访问 private；不要新增测试专用 public API。",
                evidence={
                    "accessor": target,
                    "receiver": receiver,
                    "private_name": member_name,
                    "current_class": current_class,
                    "test_context": True,
                    "reflection": True,
                },
            )
        ]


# One stateless rule instance shared across the whole scanner and legacy entry points.
PRIVATE_OWNERSHIP_RULE = PrivateOwnershipRule()


def _certified_direct_receiver_accesses(
    parsed: ParsedModule, receiver_facts
) -> set[tuple[int, int, str]]:
    """Select N06 field sites owned by an unmodified formal receiver.

    Args:
        parsed: Source view containing the original field site.
        receiver_facts: Normalized method identities and exact field locations by file.

    Returns:
        Source positions with an authored field write by the same class owner.
    """
    if receiver_facts is None:
        return set()
    symbols, facts_by_path = receiver_facts
    path = parsed.facts.path.as_posix()
    facts = facts_by_path.get(path, ())
    if not facts:
        return set()
    digest = hashlib.sha256(parsed.facts.source.encode()).hexdigest()
    classes = {
        node.lineno: node for node in parsed.tree.body if isinstance(node, ast.ClassDef)
    }
    by_position = {
        (node.lineno, node.col_offset + 1, node.attr): node
        for node in parsed.nodes
        if isinstance(node, ast.Attribute)
    }
    safe_methods = {}
    accepted = {}
    written_fields = set()
    for fact in facts:
        if fact.path.as_posix() != path or fact.source_sha256 != digest:
            continue
        owner = symbols.get(fact.owner_symbol_id)
        method = symbols.get(fact.method_symbol_id)
        if (
            owner is None
            or method is None
            or owner.kind != "class"
            or method.kind != "method"
            or owner.path != fact.path
            or method.path != fact.path
            or method.owner_id != owner.symbol_id
        ):
            continue
        cls = classes.get(owner.line)
        if (
            cls is None
            or cls.name != owner.name
            or cls.bases
            or cls.keywords
            or cls.decorator_list
        ):
            continue
        key = (fact.method_symbol_id, fact.receiver_parameter_index)
        if key not in safe_methods:
            method_node = next(
                (
                    n
                    for n in cls.body
                    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and n.lineno == method.line
                    and n.name == method.name
                ),
                None,
            )
            safe_receiver = None
            if (
                method_node is not None
                and not method_node.decorator_list
                and fact.receiver_parameter_index == 0
            ):
                parameters = (*method_node.args.posonlyargs, *method_node.args.args)
                if parameters and not any(
                    isinstance(
                        n,
                        (
                            ast.FunctionDef,
                            ast.AsyncFunctionDef,
                            ast.ClassDef,
                            ast.Lambda,
                            ast.Match,
                            ast.ExceptHandler,
                            ast.Global,
                            ast.Nonlocal,
                            ast.Import,
                            ast.ImportFrom,
                        ),
                    )
                    for statement in method_node.body
                    for n in ast.walk(statement)
                ):
                    receiver = parameters[0].arg
                    _, _, _, _, writes = function_scope_facts(method_node)
                    if writes.get(receiver) == 1:
                        safe_receiver = receiver
            safe_methods[key] = safe_receiver
        receiver = safe_methods[key]
        position = (fact.line, fact.column, fact.member)
        node = by_position.get(position)
        if (
            receiver
            and node is not None
            and isinstance(node.value, ast.Name)
            and node.value.id == receiver
        ):
            owner_field = (owner.symbol_id, fact.member)
            accepted[position] = owner_field
            if fact.operation in {"WRITE", "READ_WRITE"}:
                written_fields.add(owner_field)
    return {
        position
        for position, owner_field in accepted.items()
        if owner_field in written_fields
    }


def check_private_boundary_rules(
    parsed: ParsedModule,
    ownership: tuple[dict[str, frozenset[str]], dict[str, tuple[str, ...]]]
    | None = None,
    project_name: str = "",
    receiver_facts=None,
    reflection_members: tuple[ContractFact, ...] = (),
) -> list[Finding]:
    """检查 private 所有权、生产反射和模块常量命名。

    Args:
        parsed: 当前已解析模块及其静态事实。
        ownership: 全仓静态类成员所有权与继承关系。
        project_name: Profile 显式声明的非阻断路径归属。
        receiver_facts: 可选的按路径索引的实例字段观察事实及其符号。

    Returns:
        private 越界、生产反射和模块常量命名相关发现。
    """
    findings: list[Finding] = []
    parents = parsed.parents
    direct_receiver_accesses = _certified_direct_receiver_accesses(
        parsed, receiver_facts
    )
    (
        alias_lookup,
        invoked_reflections,
        constant_lookup,
        patch_owners,
    ) = _reflection_context(parsed, parents)
    production_module = not (
        parsed.facts.test_context or is_test_path(parsed.facts.path, project_name)
    )
    if ownership is None:
        ownership = private_class_ownership([parsed])
    for node in parsed.nodes:
        if production_module and isinstance(
            node, (ast.Call, ast.Assign, ast.AnnAssign, ast.AugAssign, ast.Delete)
        ):
            findings.extend(
                _runtime_contract_patch_findings(parsed, node, patch_owners)
            )
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            findings.extend(
                PRIVATE_OWNERSHIP_RULE.evaluate(
                    PrivateOwnershipContext(parsed, node, project_name)
                )
            )
            continue
        finding = None
        if isinstance(node, ast.Attribute):
            finding = check_private_attribute_access(
                parsed, node, parents, ownership, project_name, direct_receiver_accesses
            )
        elif isinstance(node, ast.Call):
            finding = check_dynamic_private_access(
                parsed,
                node,
                alias_lookup,
                invoked_reflections,
                constant_lookup,
                patch_owners,
                project_name,
                reflection_members,
            )
        if finding is not None:
            findings.append(finding)

    findings.extend(ModuleConstantNamingRule().evaluate(parsed))
    findings.extend(
        PRIVATE_OWNERSHIP_RULE.evaluate(
            PrivateOwnershipContext(parsed, parsed.tree, project_name)
        )
    )
    return findings


def check_private_import(
    parsed: ParsedModule, node: ast.Import | ast.ImportFrom, project_name: str = ""
) -> list[Finding]:
    """Check an import node for illegal cross-owner private references.

    Args:
        parsed: Module AST and source identity of the importing module.
        node: The concrete import or from-import AST node to classify.
        project_name: Optional Profile project identity for ownership evidence.

    Returns:
        QG149 Findings from the sole private-ownership evaluator; references
        within a proven shared owner are accepted.
    """
    return PRIVATE_OWNERSHIP_RULE.evaluate(
        PrivateOwnershipContext(parsed, node, project_name)
    )


def _same_class_typed_receiver(
    node: ast.AST, receiver: str, owner: str, parents: dict[ast.AST, ast.AST]
) -> bool:
    """仅由显式精确类型证明同类实例私有访问，未知类型不猜测。"""
    if not owner or not receiver or "." in receiver:
        return False
    current: ast.AST | None = node
    while current in parents:
        current = parents[current]
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = [
                *current.args.posonlyargs,
                *current.args.args,
                *current.args.kwonlyargs,
            ]
            for arg in args:
                if arg.arg != receiver or arg.annotation is None:
                    continue
                annotation = arg.annotation
                if isinstance(annotation, ast.Constant) and isinstance(
                    annotation.value, str
                ):
                    return annotation.value in {owner, owner.rsplit(".", 1)[-1]}
                return dotted_name(annotation) in {owner, owner.rsplit(".", 1)[-1]}
            return False
    return False


def _private_attribute_allowed(
    parsed: ParsedModule,
    node: ast.Attribute,
    parents: dict[ast.AST, ast.AST],
    ownership: tuple[dict[str, frozenset[str]], dict[str, tuple[str, ...]]],
) -> tuple[bool, bool, bool]:
    """计算词法 owner、父类私有成员和精确类型证明的可访问性。"""
    receiver = dotted_name(node.value)
    current_class = enclosing_class_name(node, parents)
    member_index, base_index = ownership
    owner_id = _lexical_class_id(parsed, node)
    inherited_private = bool(
        owner_id
        and receiver in {"self", "cls", current_class}
        and _private_inherited(owner_id, node.attr, member_index, base_index)
    )
    super_access = isinstance(node.value, ast.Call) and (
        isinstance(node.value.func, ast.Name) and node.value.func.id == "super"
    )
    same_owner_instance = _same_class_typed_receiver(node, receiver, owner_id, parents)
    allowed = (
        not inherited_private
        and not super_access
        and (
            receiver in {"self", "cls"}
            or bool(current_class and receiver == current_class)
            or same_owner_instance
        )
    )
    return allowed, inherited_private, super_access


def check_private_attribute_access(
    parsed: ParsedModule,
    node: ast.Attribute,
    parents: dict[ast.AST, ast.AST],
    ownership: tuple[dict[str, frozenset[str]], dict[str, tuple[str, ...]]]
    | None = None,
    project_name: str = "",
    direct_receiver_accesses: set[tuple[int, int, str]] | None = None,
) -> Finding | None:
    """检查 private 属性越界和 dunder 反射。

    Args:
        parsed: 当前已解析模块及其静态事实。
        node: 待检查的属性访问节点。
        parents: AST 子节点到直接父节点的映射。
        ownership: 全仓静态类成员所有权与继承关系。
        project_name: Profile 显式声明的非阻断路径归属。
        direct_receiver_accesses: 已核对来源与 receiver 的实例字段观察位置。

    Returns:
        命中 private 越界或 dunder 反射时返回 Finding，否则返回 None。
    """
    test_context = parsed.facts.test_context or is_test_path(
        parsed.facts.path, project_name
    )
    receiver = dotted_name(node.value)
    if receiver == "os" and node.attr == "_exit":
        return None
    if node.attr in REFLECTION_DUNDER_ATTRIBUTES:
        parent = parents.get(node)
        if isinstance(parent, ast.Call) and parent.func is node:
            return None
        if test_context:
            return None
        return parsed.facts.make_finding(
            node,
            "QG183",
            f"生产代码通过 `{node.attr}` 绕过静态成员契约。",
            symbol=parsed.facts.module,
            severity="critical",
            confidence="high",
            suggestion=(
                "禁止通过 __dict__/__getattribute__/MRO 等反射路径发现或调用成员；"
                "改为显式 public 接口、Protocol 或由正确所有者直接调用。"
            ),
            evidence={
                "receiver": receiver,
                "attribute": node.attr,
                "reflection": True,
                "test_context": False,
            },
        )
    if (
        direct_receiver_accesses
        and (node.lineno, node.col_offset + 1, node.attr) in direct_receiver_accesses
    ):
        return None
    results = PRIVATE_OWNERSHIP_RULE.evaluate(
        PrivateOwnershipContext(parsed, node, project_name, ownership)
    )
    return results[0] if results else None


def _is_frozen_dataclass_init_assignment(
    node: ast.Call,
    parents: dict[ast.AST, ast.AST],
    target: str,
    receiver: str,
    member_name: str,
) -> bool:
    """识别 frozen dataclass 在构造/后置构造中对声明字段的赋值。

    Args:
        node: 当前 ``object.__setattr__`` 调用节点。
        parents: AST 子节点到直接父节点的映射。
        target: 已解析的反射调用名称。
        receiver: 调用接收者的静态名称。
        member_name: 可静态恢复的目标字段名。

    Returns:
        仅当调用属于 frozen dataclass 的固定字段初始化时返回 True。
    """
    if target != "object.__setattr__" or receiver != "self" or not member_name:
        return False
    current: ast.AST | None = node
    function: ast.FunctionDef | ast.AsyncFunctionDef | None = None
    owner: ast.ClassDef | None = None
    while current in parents:
        current = parents[current]
        match current:
            case ast.FunctionDef() | ast.AsyncFunctionDef() if function is None:
                function = current
                continue
            case ast.ClassDef() if function is not None:
                owner = current
                break
    match function, owner:
        case (
            (ast.FunctionDef(name="__init__") | ast.AsyncFunctionDef(name="__init__")),
            ast.ClassDef(),
        ):
            pass
        case (
            (
                ast.FunctionDef(name="__post_init__")
                | ast.AsyncFunctionDef(name="__post_init__")
            ),
            ast.ClassDef(),
        ):
            # Frozen derived/index state can only be assigned to an explicitly
            # declared dataclass field. Unknown attribute names still BLOCK.
            if not any(
                isinstance(statement, ast.AnnAssign)
                and isinstance(statement.target, ast.Name)
                and statement.target.id == member_name
                for statement in owner.body
            ):
                return False
        case _:
            return False
    if not any(
        isinstance(statement, ast.AnnAssign)
        and isinstance(statement.target, ast.Name)
        and statement.target.id == member_name
        for statement in owner.body
    ):
        return False
    for decorator in owner.decorator_list:
        match decorator:
            case ast.Call(func=func, keywords=keywords) if (
                dotted_name(func).rsplit(".", 1)[-1] == "dataclass"
            ):
                return any(
                    keyword.arg == "frozen"
                    and isinstance(keyword.value, ast.Constant)
                    and keyword.value.value is True
                    for keyword in keywords
                )
    return False


def check_dynamic_private_access(
    parsed: ParsedModule,
    node: ast.Call,
    alias_lookup: dict[str, str],
    invoked_reflections: set[int],
    constant_lookup: dict[str, str],
    patch_owners: frozenset[str],
    project_name: str = "",
    reflection_members: tuple[ContractFact, ...] = (),
) -> Finding | None:
    """检查生产反射、反射调用和 tests 中的动态 private 访问。

    Args:
        parsed: 当前已解析模块及其静态事实。
        node: 待检查的调用节点。
        alias_lookup: 反射 API 局部别名到标准名称的查找表。
        invoked_reflections: 已确认被调用或注册为回调的反射调用节点标识。
        constant_lookup: 可静态还原的字符串名称查找表。
        patch_owners: 导入模块、导入类和本模块类形成的运行时契约所有者。
        project_name: Profile 显式声明的非阻断路径归属。

    Returns:
        命中生产反射或 tests 动态 private 访问时返回 Finding，否则返回 None。
    """
    parents = parsed.parents
    facts = _reflection_call_facts(
        parsed, node, alias_lookup, invoked_reflections, constant_lookup
    )
    if facts is None:
        return None
    target = facts.target
    leaf = target.removeprefix("builtins.")
    if (
        leaf in {"hasattr", "getattr", "setattr", "delattr"}
        and reflection_builtin(node, parsed.tree, parents) != leaf
    ):
        return None
    receiver = facts.receiver
    member_name = facts.member_name
    if _is_frozen_dataclass_init_assignment(
        node,
        parents,
        target,
        receiver,
        member_name,
    ):
        return None
    test_context = parsed.facts.test_context or is_test_path(
        parsed.facts.path, project_name
    )
    if test_context:
        results = PRIVATE_OWNERSHIP_RULE.evaluate(
            PrivateOwnershipContext(parsed, node, project_name, reflection=facts)
        )
        return results[0] if results else None

    return _production_reflection_finding(
        parsed, node, facts, patch_owners, reflection_members
    )


def _production_reflection_finding(
    parsed: ParsedModule,
    node: ast.Call,
    facts: _ReflectionCallFacts,
    patch_owners: frozenset[str],
    reflection_members: tuple[ContractFact, ...],
) -> Finding | None:
    """为生产反射选择最高优先级规则并记录静态接收者证据。

    私有成员、调用、广域反射和动态契约修改均阻断；仅动态探测已知公开
    契约使用 Error。没有静态契约证据的普通探测不生成发现。
    """
    target = facts.target
    receiver = facts.receiver
    receiver_node = facts.receiver_node
    receiver_root = receiver.partition(".")[0]
    contract = member_contract_at(
        reflection_members,
        node.lineno,
        receiver,
        target.removeprefix("builtins."),
        facts.member_name,
    )
    statically_typed = (
        contract is not None and contract.ownership is ContractOwnership.INTERNAL_FORMAL
    )
    patch_owner = bool(
        target.rsplit(".", 1)[-1] in {"setattr", "delattr"}
        and (
            receiver_root in patch_owners
            or receiver.endswith(".__class__")
            or (
                isinstance(receiver_node, ast.Call)
                and dotted_name(receiver_node.func) == "type"
            )
        )
    )
    context = ProductionReflectionContext(
        parsed,
        node,
        facts,
        statically_typed,
        patch_owner,
        contract,
    )
    for rule in (
        RuntimeContractPatchRule(),
        PrivateReflectionRule(),
        TypedReflectionRule(),
    ):
        findings = rule.evaluate(context)
        if findings:
            return findings[0]
    return None


@dataclass(frozen=True)
class ProductionReflectionContext:
    """Once-resolved reflection target, owner and lexical type evidence.

    Fields: parsed, node, reflection, statically_typed, patch_owner."""

    parsed: ParsedModule
    node: ast.Call
    reflection: _ReflectionCallFacts
    statically_typed: bool
    patch_owner: bool
    member_contract: ContractFact | None = None


def _reflection_finding(
    context: ProductionReflectionContext,
    code: str,
    message: str,
) -> Finding:
    """Render the unchanged observable envelope shared by reflection owners."""
    parsed, node, facts = context.parsed, context.node, context.reflection
    dynamic_review = (
        code == "QG183"
        and facts.invoked
        and not facts.private_member
        and facts.target.removeprefix("builtins.") == "getattr"
        and not facts.broad_reflection
        and not context.statically_typed
    )
    is_critical = code != "QG184" and not dynamic_review
    return parsed.facts.make_finding(
        node,
        code,
        message,
        symbol=parsed.facts.module,
        severity="info" if dynamic_review else "critical" if is_critical else "error",
        confidence="low"
        if dynamic_review
        else "high"
        if facts.member_name
        or facts.invoked
        or facts.broad_reflection
        or context.statically_typed
        else "medium",
        suggestion=(
            "核实动态分派的 selector 来源和明确插件协议；若为固定成员则改为直接调用。"
            if dynamic_review
            else "运行时改类/模块契约、反射调用和 private 反射不可解释保留；"
            "必须改为直接调用正式 public 接口，或将能力迁回正确所有者。"
            if is_critical
            else "静态类型对象不得用反射猜测固定成员；请直接访问公开字段/方法，"
            "或用 Protocol、联合类型和显式 Optional 契约表达可选性。"
        ),
        evidence={
            "accessor": facts.target,
            "receiver": facts.receiver,
            "member_name": facts.member_name,
            "private_member": facts.private_member,
            "invoked": facts.invoked,
            "broad_reflection": facts.broad_reflection,
            "statically_typed": context.statically_typed,
            "runtime_contract_patch": context.patch_owner,
            **(
                {"member_contract": list(context.member_contract.evidence)}
                if context.member_contract is not None
                else {}
            ),
            **(
                {
                    "semantic_review_required": True,
                    "semantic_review_question": "Q4,Q6",
                    "semantic_review_kind": "contract-ownership",
                    "contract_ownership": "unknown",
                }
                if dynamic_review
                else {}
            ),
            "test_context": False,
        },
    )


class RuntimeContractPatchRule(CoreQualityRule[ProductionReflectionContext]):
    """QG186 owns proven runtime modification of a class/module contract.

    The rule evaluates its supplied analysis context and reports evidence-backed findings."""

    code = "QG186"

    def evaluate(self, context: ProductionReflectionContext) -> list[Finding]:
        """Evaluate QG186 using the supplied rule evidence.

        Args:
            context: Precollected typed analysis facts for this rule.

        Returns:
            Findings backed by the supplied evidence, or an empty list."""
        if not context.patch_owner:
            return []
        target = context.reflection.target
        return [
            _reflection_finding(
                context,
                self.code,
                f"生产代码通过 `{target}` 在运行时修改类或模块契约。",
            )
        ]


class PrivateReflectionRule(CoreQualityRule[ProductionReflectionContext]):
    """QG183 owns private, invoked and broad reflection under one priority.

    The rule evaluates its supplied analysis context and reports evidence-backed findings."""

    code = "QG183"

    def evaluate(self, context: ProductionReflectionContext) -> list[Finding]:
        """Evaluate QG183 using the supplied rule evidence.

        Args:
            context: Precollected typed analysis facts for this rule.

        Returns:
            Findings backed by the supplied evidence, or an empty list."""
        facts = context.reflection
        if (
            context.member_contract is not None
            and "member_origin=undeclared_slot" in context.member_contract.evidence
        ):
            message = f"生产代码写入未声明的 slots 成员 `{facts.receiver}.{facts.member_name}`。"
        elif facts.private_member:
            message = f"生产代码通过反射访问 private 成员 `{facts.receiver}.{facts.member_name}`。"
        elif facts.invoked:
            if (
                context.statically_typed
                and facts.target.removeprefix("builtins.") == "getattr"
                and not facts.broad_reflection
            ):
                return []
            message = f"生产代码通过 `{facts.target}` 动态取得并调用成员。"
        elif facts.broad_reflection:
            message = f"生产代码使用 `{facts.target}` 枚举或绕过静态成员契约。"
        else:
            return []
        return [_reflection_finding(context, self.code, message)]


class TypedReflectionRule(CoreQualityRule[ProductionReflectionContext]):
    """QG184 owns reflection on an explicitly constrained receiver.

    The rule evaluates its supplied analysis context and reports evidence-backed findings."""

    code = "QG184"

    def evaluate(self, context: ProductionReflectionContext) -> list[Finding]:
        """Evaluate QG184 using the supplied rule evidence.

        Args:
            context: Precollected typed analysis facts for this rule.

        Returns:
            Findings backed by the supplied evidence, or an empty list."""
        if not context.statically_typed:
            return []
        operation = context.reflection.target.removeprefix("builtins.")
        if operation == "hasattr" or (
            operation == "getattr" and len(context.node.args) >= 3
        ):
            return []
        return [
            _reflection_finding(
                context,
                self.code,
                f"生产代码对静态契约对象使用 `{context.reflection.target}` 动态探测或修改成员。",
            )
        ]


def single_private_name(name: str) -> bool:
    """判断名称是否为单下划线 private，而不是双下划线协议名。

    Args:
        name: 待检查的属性、函数、类或模块片段名称。

    Returns:
        名称以单下划线开头且不是 dunder 协议名时返回 True。
    """
    dunder = (
        len(name) >= MIN_DUNDER_NAME_LENGTH
        and name.startswith("__")
        and name.endswith("__")
    )
    return name.startswith("_") and not dunder
