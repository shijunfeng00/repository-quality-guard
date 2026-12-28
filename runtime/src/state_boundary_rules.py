from __future__ import annotations

import ast
from collections.abc import Iterable
from dataclasses import dataclass

from .ast_utils import dotted_name, enclosing_class_name
from .config import GuardConfig
from .core_rule_contract import CoreQualityRule
from .facts import ModuleFacts
from .lexical_scope_facts import call_evaluation_scopes
from .lexical_scope_facts import (
    resolve_lexical_expression_identity as resolve_lexical_expression_identity,
)
from .model import Finding
from .policy_common import ParsedModule, all_parameters, annotation_names


def _instance_receiver_name(
    function: ast.FunctionDef | ast.AsyncFunctionDef,
) -> str | None:
    """Return the positional receiver only for an instance-method declaration."""
    decorator_leaves = {
        dotted_name(
            decorator.func if isinstance(decorator, ast.Call) else decorator
        ).rsplit(".", 1)[-1]
        for decorator in function.decorator_list
    }
    if decorator_leaves & {"staticmethod", "classmethod"}:
        return None
    parameters = function.args.posonlyargs + function.args.args
    return parameters[0].arg if parameters else None


def _profile_settings(config: GuardConfig) -> dict[str, object]:
    """Normalize optional profile settings into one total state-boundary contract map."""
    settings: dict[str, object] = {
        "state_boundary_type": "",
        "absolute_boundary_name": "",
        "state_boundary_suggestion": "",
        "dynamic_execution_nonblocking_hint": "",
    }
    settings.update(config.profile_settings)
    return settings


_BUILTIN_DYNAMIC_EXECUTION_NAMES = frozenset({"__import__", "compile", "eval", "exec"})
_DYNAMIC_EXECUTION_IMPORTS = frozenset(
    {
        "builtins.__import__",
        "builtins.compile",
        "builtins.eval",
        "builtins.exec",
        "importlib.import_module",
    }
)


def _postponed_annotation(
    call: ast.Call,
    tree: ast.Module,
    parents: dict[ast.AST, ast.AST],
) -> bool:
    """Recognize an explicitly postponed annotation without hiding defaults."""
    child: ast.AST = call
    while (parent := parents.get(child)) is not None:
        annotation = (
            isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef))
            and child is parent.returns
        ) or (
            isinstance(parent, (ast.arg, ast.AnnAssign)) and child is parent.annotation
        )
        if annotation:
            return any(
                isinstance(statement, ast.ImportFrom)
                and statement.level == 0
                and statement.module == "__future__"
                and any(alias.name == "annotations" for alias in statement.names)
                for statement in tree.body
            )
        child = parent
    return False


def resolve_lexical_call_identity(
    call: ast.Call,
    facts: ModuleFacts,
    parents: dict[ast.AST, ast.AST],
    implicit_builtins: frozenset[str],
) -> str | None:
    """Resolve source-backed imports, local aliases and implicit builtin bindings.

    Args:
        call: Source-backed call whose target identity is needed.
        facts: Module AST and file facts for the call.
        parents: Parent index for that same AST.
        implicit_builtins: Builtin names this consumer can classify.

    Returns:
        The qualified callee identity when established, otherwise None.
    """
    if facts.tree is None or _postponed_annotation(call, facts.tree, parents):
        return None
    return resolve_lexical_expression_identity(
        call.func, call, facts.tree, parents, implicit_builtins
    )


@dataclass(frozen=True, slots=True)
class _StateBoundaryContract:
    """保存唯一 Profile 输入边界已解析的状态写约束。

    同一仓库的函数分析器共享不可变契约；局部别名与发现仍由各分析器持有。
    """

    state_type: str
    boundary_name: str
    suggestion: str
    profile_name: str


class StateBoundaryEvaluator:
    """按 Profile 声明检查状态写边界与动态代码执行逃逸。

    评估器在仓库范围解析一次可选配置并收集状态持有字段，再将冻结的状态
    约束交给逐函数分析器。动态执行检查使用同一 Profile 的独立能力开关。
    """

    def __init__(
        self,
        modules: list[ParsedModule],
        config: GuardConfig,
    ) -> None:
        """初始化评估器并收集 Profile state 持有者字段。

        Args:
            modules: 已解析的仓库模块及其 AST。
            config: 当前项目质量配置。

        Returns:
            None。
        """
        settings = _profile_settings(config)
        self._state_enabled = "state-write-boundary" in config.profile_capabilities
        self._dynamic_enabled = (
            "dynamic-execution-blocker" in config.profile_capabilities
        )
        self._enabled = self._state_enabled or self._dynamic_enabled
        self.config_name = config.project_name
        state_type = str(settings["state_boundary_type"] or "")
        self._state_contract = _StateBoundaryContract(
            state_type=state_type,
            profile_name=config.project_name,
            boundary_name=str(
                settings["absolute_boundary_name"] or state_type or "state"
            ),
            suggestion=str(
                settings["state_boundary_suggestion"]
                or "Use the profile-declared canonical state transition API; do not mutate state directly or through reflection."
            ),
        )
        self._dynamic_hint = str(
            settings["dynamic_execution_nonblocking_hint"]
            or "test/nonblocking paths remain separately audited"
        )
        self._holders = (
            _collect_state_holder_fields(modules, state_type)
            if self._state_enabled and state_type
            else set()
        )

    def check_module(self, module: ParsedModule) -> list[Finding]:
        """检查模块中的状态写旁路与动态执行入口。

        Args:
            module: 已解析的当前模块。

        Returns:
            当前模块命中的 QG189/QG190 Critical 列表。
        """
        if not self._enabled:
            return []
        context = StateBoundaryRuleContext(module, self._state_contract, self._holders)
        findings: list[Finding] = []
        if self._dynamic_enabled:
            findings.extend(
                DynamicExecutionBoundaryRule().evaluate(
                    DynamicExecutionContext(
                        module.facts,
                        module.nodes,
                        module.parents,
                        self._dynamic_hint,
                        self.config_name,
                    )
                )
            )
        if self._state_enabled:
            findings.extend(StateMutationBoundaryRule().evaluate(context))
        return findings


class _FunctionMutationAnalyzer:
    """跟踪单个函数内的 Profile state 根对象、子对象和局部别名。"""

    def __init__(
        self,
        facts: ModuleFacts,
        function: ast.FunctionDef | ast.AsyncFunctionDef,
        owner: str,
        holder_fields: set[tuple[str, str, str]],
        contract: _StateBoundaryContract,
    ) -> None:
        """初始化单函数状态写分析器。

        Args:
            facts: 当前模块静态事实。
            function: 待分析函数或异步函数。
            owner: 函数所属类名；模块函数为空字符串。
            holder_fields: 全仓可静态证明持有 Profile state 的字段。
            contract: Profile 输入边界已解析的不可变状态写约束。

        Returns:
            None。
        """
        self._facts = facts
        self._function = function
        self._owner = owner
        self._contract = contract
        self._aliases: dict[str, str] = {}
        self._findings: list[Finding] = []
        self._reported_nodes: set[int] = set()
        self._holder_fields = {
            attribute
            for module, class_name, attribute in holder_fields
            if module == facts.module and class_name == owner
        }
        self._receiver_name = _instance_receiver_name(function) if owner else None
        for argument in all_parameters(function):
            annotated = self._contract.state_type in annotation_names(
                argument.annotation
            )
            if annotated:
                self._aliases[argument.arg] = "state"

    def run(self) -> list[Finding]:
        """按源码顺序分析当前函数。

        Returns:
            当前函数命中的 QG189 Critical 列表。
        """
        self._visit_block(self._function.body)
        return self._findings

    def _visit_block(self, statements: Iterable[ast.stmt]) -> None:
        """按顺序访问一个语句块并维护局部别名状态。"""
        for statement in statements:
            self._visit_statement(statement)

    def _visit_statement(self, statement: ast.stmt) -> None:
        """访问一条语句并阻止别名穿透嵌套定义边界。"""
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            return
        if self._visit_assignment_statement(statement):
            return
        if self._visit_control_statement(statement):
            return
        for child in ast.iter_child_nodes(statement):
            if isinstance(child, ast.stmt):
                self._visit_statement(child)

    def _visit_assignment_statement(self, statement: ast.stmt) -> bool:
        """处理赋值、增量赋值和删除语句并返回是否已消费。"""
        if isinstance(statement, ast.Assign):
            for target in statement.targets:
                self._check_target(target, statement)
            if len(statement.targets) == 1:
                self._bind_target(statement.targets[0], statement.value)
            return True
        if isinstance(statement, ast.AnnAssign):
            if statement.value is not None:
                self._check_target(statement.target, statement)
            annotated = self._contract.state_type in annotation_names(
                statement.annotation
            )
            if annotated and isinstance(statement.target, ast.Name):
                self._aliases[statement.target.id] = "state"
            elif statement.value is None:
                self._drop_bound_names(statement.target)
            else:
                self._bind_target(statement.target, statement.value)
            return True
        if isinstance(statement, ast.AugAssign):
            self._check_target(statement.target, statement)
            return True
        if isinstance(statement, ast.Delete):
            for target in statement.targets:
                self._check_target(target, statement)
            return True
        return False

    def _visit_control_statement(self, statement: ast.stmt) -> bool:
        """处理控制流语句并在分支汇合处保留共同别名。"""
        handled = False
        if isinstance(statement, ast.If):
            self._visit_branches(statement.body, statement.orelse)
            handled = True
        if isinstance(statement, (ast.For, ast.AsyncFor)):
            self._drop_bound_names(statement.target)
            self._visit_branches(statement.body, statement.orelse)
            handled = True
        if isinstance(statement, ast.While):
            self._visit_branches(statement.body, statement.orelse)
            handled = True
        if isinstance(statement, (ast.With, ast.AsyncWith)):
            for item in statement.items:
                if item.optional_vars is not None:
                    self._bind_target(item.optional_vars, item.context_expr)
            self._visit_block(statement.body)
            handled = True
        if isinstance(statement, ast.Try):
            branches = [statement.body, statement.orelse, statement.finalbody]
            branches.extend(handler.body for handler in statement.handlers)
            self._visit_many_branches(branches)
            handled = True
        if isinstance(statement, ast.Match):
            self._visit_many_branches([case.body for case in statement.cases])
            handled = True
        return handled

    def _visit_branches(self, first: list[ast.stmt], second: list[ast.stmt]) -> None:
        """分析两个控制流分支。"""
        self._visit_many_branches([first, second])

    def _visit_many_branches(self, branches: list[list[ast.stmt]]) -> None:
        """分析多分支并只保留所有出口一致的别名。"""
        original = dict(self._aliases)
        branch_aliases: list[dict[str, str]] = []
        for branch in branches:
            self._aliases = dict(original)
            self._visit_block(branch)
            branch_aliases.append(dict(self._aliases))
        if not branch_aliases:
            self._aliases = original
            return
        common = set.intersection(*(set(aliases) for aliases in branch_aliases))
        self._aliases = {
            name: branch_aliases[0][name]
            for name in common
            if all(
                aliases[name] == branch_aliases[0][name] for aliases in branch_aliases
            )
        }

    def _bind_target(self, target: ast.expr, value: ast.expr) -> None:
        """把赋值目标绑定为状态、子对象或普通值。"""
        kind = self._origin(value)
        if isinstance(target, ast.Name):
            if kind is None:
                if target.id in self._aliases:
                    del self._aliases[target.id]
            else:
                self._aliases[target.id] = kind
            return
        if isinstance(target, (ast.Tuple, ast.List)):
            self._drop_bound_names(target)

    def _drop_bound_names(self, target: ast.expr) -> None:
        """删除循环或解包目标已有的状态别名。"""
        if isinstance(target, ast.Name):
            if target.id in self._aliases:
                del self._aliases[target.id]
            return
        if isinstance(target, (ast.Tuple, ast.List)):
            for item in target.elts:
                self._drop_bound_names(item)

    def _check_target(self, target: ast.expr, node: ast.AST) -> None:
        """检查赋值或删除目标是否属于状态及其嵌套对象。"""
        if isinstance(target, (ast.Tuple, ast.List)):
            for item in target.elts:
                self._check_target(item, node)
            return
        receiver = (
            target.value if isinstance(target, (ast.Attribute, ast.Subscript)) else None
        )
        if receiver is None:
            return
        kind = self._origin(receiver)
        if kind is None:
            return
        try:
            target_text = ast.unparse(target)
        except (AttributeError, ValueError):
            target_text = target.__class__.__name__
        self._report(
            node,
            f"通过赋值或删除直接修改 {self._contract.boundary_name} {kind}对象 `{target_text}`",
        )

    def _origin(self, expression: ast.AST | None) -> str | None:
        """只沿显式字段、下标与局部别名追踪来源；调用结果未知。"""
        if isinstance(expression, ast.Name):
            return (
                self._aliases[expression.id] if expression.id in self._aliases else None
            )
        if isinstance(expression, ast.Attribute):
            if (
                self._receiver_name is not None
                and isinstance(expression.value, ast.Name)
                and expression.value.id == self._receiver_name
                and expression.attr in self._holder_fields
            ):
                return "state"
            return "child" if self._origin(expression.value) is not None else None
        if isinstance(expression, ast.Subscript):
            return "child" if self._origin(expression.value) is not None else None
        return None

    def _report(self, node: ast.AST, detail: str) -> None:
        """追加一次去重后的 QG189 Critical。"""
        identity = id(node)
        if identity in self._reported_nodes:
            return
        self._reported_nodes.add(identity)
        self._findings.append(
            self._facts.make_finding(
                node,
                "QG189",
                f"{detail}；{self._contract.boundary_name} 必须保持 Profile 声明的只读/受控写边界。",
                symbol=_qualname(self._facts.module, self._owner, self._function.name),
                severity="critical",
                suggestion=self._contract.suggestion,
                evidence={
                    "absolute_blocker": True,
                    "profile": self._contract.profile_name,
                },
            )
        )


def _collect_state_holder_fields(
    modules: list[ParsedModule],
    state_type: str,
) -> set[tuple[str, str, str]]:
    """收集类中可静态证明持有 Profile state 的字段。"""
    holders: set[tuple[str, str, str]] = set()
    for module in modules:
        facts = module.facts
        for node in module.nodes:
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                owner = enclosing_class_name(node, module.parents)
                if owner and state_type in annotation_names(node.annotation):
                    holders.add((facts.module, owner, node.target.id))
                continue
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                holders.update(
                    _function_holder_fields(facts, node, module.parents, state_type)
                )
    return holders


def _function_holder_fields(
    facts: ModuleFacts,
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    parents: dict[ast.AST, ast.AST],
    state_type: str,
) -> set[tuple[str, str, str]]:
    """收集单个类方法内赋值形成的 Profile state 持有字段。"""
    owner = enclosing_class_name(node, parents)
    if not owner:
        return set()
    receiver_name = _instance_receiver_name(node)
    local_states = {
        argument.arg
        for argument in all_parameters(node)
        if state_type in annotation_names(argument.annotation)
    }
    holders: set[tuple[str, str, str]] = set()
    for statement in ast.walk(node):
        if not isinstance(statement, (ast.Assign, ast.AnnAssign)):
            continue
        if isinstance(statement, ast.AnnAssign):
            target = statement.target
        else:
            target = statement.targets[0] if len(statement.targets) == 1 else None
        value = statement.value
        # Only references proven local are tracked, since calls may return another owner.
        value_is_state = isinstance(value, ast.Name) and value.id in local_states
        if isinstance(target, ast.Name) and value_is_state:
            local_states.add(target.id)
            continue
        receiver_attribute = (
            receiver_name is not None
            and isinstance(target, ast.Attribute)
            and isinstance(target.value, ast.Name)
            and target.value.id == receiver_name
        )
        if receiver_attribute and value_is_state:
            holders.add((facts.module, owner, target.attr))
    return holders


def _qualname(module: str, owner: str, function: str) -> str:
    """拼接稳定的模块、类和函数限定名。"""
    return ".".join(part for part in (module, owner, function) if part)


@dataclass(slots=True, frozen=True)
class StateBoundaryRuleContext:
    """Share state ownership facts across function-level mutation checks.

    Fields:
        module: Parsed source and parent maps of the module under review.
        contract: Configured authoritative state owner and allowed write paths.
        holders: Known state-bearing variable/field relationships collected once."""

    module: ParsedModule
    contract: _StateBoundaryContract
    holders: set[tuple[str, str, str]]


class StateMutationBoundaryRule(CoreQualityRule[StateBoundaryRuleContext]):
    """QG189: detect mutation of designated state from unauthorized owners.

    Actual enclosing class identity and tracked state-holder edges determine
    applicability; the configured owning state class is not itself penalized."""

    code = "QG189"

    def evaluate(self, context: StateBoundaryRuleContext) -> list[Finding]:
        """Audit state-mutating operations outside the configured state owner class.

        Args:
            context: Parsed module, state ownership contract and holder facts.

        Returns:
            QG189 findings for functions with provable cross-owner state writes."""
        module = context.module
        findings: list[Finding] = []
        for node in module.nodes:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            owner = enclosing_class_name(node, module.parents)
            if owner == context.contract.state_type:
                continue
            analyzer = _FunctionMutationAnalyzer(
                facts=module.facts,
                function=node,
                owner=owner,
                holder_fields=context.holders,
                contract=context.contract,
            )
            findings.extend(analyzer.run())
        return findings


@dataclass(slots=True, frozen=True)
class DynamicExecutionContext:
    """Share dynamic call candidates and their lexical ownership context.

    Fields:
        facts: Module source and Finding constructor.
        nodes: AST nodes to check for execution/import calls.
        parents: AST-to-parent map for resolving the nearest lexical callable.
        nonblocking_hint: Configured rule-report explanation for selected scopes.
        profile_name: Profile enabling this dynamic execution check."""

    facts: ModuleFacts
    nodes: tuple[ast.AST, ...]
    parents: dict[ast.AST, ast.AST]
    nonblocking_hint: str
    profile_name: str


class DynamicExecutionBoundaryRule(CoreQualityRule[DynamicExecutionContext]):
    """QG190: report eval/exec/dynamic-import calls within an enabled Profile.

    This rule resolves lexical builtin/import bindings and uses the nearest
    parsed enclosing callable for source attribution, without evaluating the
    call. Relative imports and open star-import namespaces do not establish a
    standard-library identity."""

    code = "QG190"

    def evaluate(self, context: DynamicExecutionContext) -> list[Finding]:
        """Find prohibited dynamic execution calls and report their lexical owners.

        Args:
            context: Source AST, parent relationships, Profile and blocker policy.

        Returns:
            QG190 findings at the actual dynamic call locations, otherwise []."""
        facts, nodes, parents = context.facts, context.nodes, context.parents
        nonblocking_hint, profile_name = context.nonblocking_hint, context.profile_name
        findings: list[Finding] = []
        for node in nodes:
            if not isinstance(node, ast.Call):
                continue
            name = resolve_lexical_call_identity(
                node, facts, parents, _BUILTIN_DYNAMIC_EXECUTION_NAMES
            )
            if name not in _DYNAMIC_EXECUTION_IMPORTS:
                continue
            owner = next(
                (
                    scope.name
                    for scope in call_evaluation_scopes(node, parents)
                    if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef))
                ),
                "<module>",
            )
            findings.append(
                facts.make_finding(
                    node,
                    "QG190",
                    f"检测到动态执行或动态导入入口 `{name}()`。",
                    symbol=_qualname(facts.module, "", owner),
                    severity="critical",
                    suggestion=(
                        "改用显式解析器、固定分发表或静态 import；"
                        + nonblocking_hint
                        + " 仍单独审计但不进入生产绝对门禁。"
                    ),
                    evidence={"absolute_blocker": True, "profile": profile_name},
                )
            )
        return findings
