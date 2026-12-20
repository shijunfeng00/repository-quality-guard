from __future__ import annotations

import ast
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache

from .ast_utils import dotted_name, enclosing_class_name, parent_nodes
from .config import GuardConfig
from .core_rule_contract import CoreQualityRule
from .facts import ModuleFacts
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


def _default_expressions(arguments: ast.arguments) -> Iterable[ast.expr]:
    """枚举定义时求值的实参默认表达式，跳过无默认值的关键字形参。"""
    yield from arguments.defaults
    yield from (default for default in arguments.kw_defaults if default is not None)


def _call_evaluation_scopes(
    anchor: ast.AST,
    parents: dict[ast.AST, ast.AST],
) -> list[ast.AST]:
    """Walk lexical evaluation scopes without treating callable headers as bodies."""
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


def resolve_lexical_expression_identity(
    expression: ast.expr,
    anchor: ast.expr,
    tree: ast.Module,
    parents: dict[ast.AST, ast.AST],
    implicit_builtins: frozenset[str],
) -> str | None:
    """在真实求值作用域中解析表达式，并保留导入与成员改写边界。

    参数注解、类型判别与调用目标共用同一绑定账本；字符串前向引用和
    无唯一来源的名字保持未知。anchor 是原 AST 中实际使用表达式的位置。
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
    scopes = _call_evaluation_scopes(anchor, parents)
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
        if kind is not None:
            self._report(
                node,
                f"通过赋值或删除直接修改 {self._contract.boundary_name} {kind}对象 `{_node_text(target)}`",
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
        value_is_state = _is_state_value(value, local_states, state_type)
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


def _is_state_value(
    value: ast.AST | None, local_states: set[str], state_type: str
) -> bool:
    """仅跟踪已验证的同函数局部状态别名；构造器调用仍是未知。"""
    if isinstance(value, ast.Name):
        return value.id in local_states
    return False  # Constructor identity needs a resolved TypeChecker declaration.


def _node_text(node: ast.AST) -> str:
    """把 AST 节点转换为可读源码文本。"""
    try:
        return ast.unparse(node)
    except (AttributeError, ValueError):
        return node.__class__.__name__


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
                    for scope in _call_evaluation_scopes(node, parents)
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
