"""Source-bound checks for observable TestCase registrations and oracles.

Only explicit imports of the published framework authorize test-specific
findings. Identical user-defined class names do not authorize a finding.
"""

from __future__ import annotations

import ast
from copy import deepcopy
from functools import cached_property
from pathlib import Path
from dataclasses import dataclass, field, replace

from .core_rule_contract import CoreQualityRule
from .case_contract_source_identity import (
    bound_names,
    entrypoint_call_witness,
    entrypoint_return_bindings,
    outer_definition_expressions,
    stable_reference,
    straight_line_entrypoint_reference,
)
from .config import is_test_source_path

from .model import Finding
from .topology_facts import RepositoryTopology, SymbolFact, UsageKind

_FRAMEWORK = "rqgtest"


def is_case_test_path(path: Path) -> bool:
    """Check the configured test-directory contract through the core classifier.

    Args:
        path: Repository-relative Python source file to classify.

    Returns:
        Whether the file resides inside an authenticated unit-test root.
    """
    return is_test_source_path(path)


_ROOT_METHODS = {
    "TestCase": frozenset(
        {"get_enterpoint", "get_input_data", "get_output_data", "equals"}
    ),
    "StatefulTestCase": frozenset(
        {"get_enterpoint", "get_input_data", "get_output_data", "equals"}
    ),
}


class _CachedParents(dict[ast.AST, ast.AST]):
    """Cache scope bindings only for one immutable test AST analysis.

    This definition supplies reusable typed behavior to its callers."""

    def __init__(self, relations: dict[ast.AST, ast.AST]) -> None:
        """Construct parent links and an initially empty lexical binding cache.

        Args:
            relations: Parent AST node indexed by each child from the same
                parsed module; no child node is reparsed or reparented.

        Returns:
            None; bound_names() populates the cache only when queried.
        """
        super().__init__(relations)
        self._bindings: dict[ast.AST, set[str]] = {}

    def bound_names(
        self, scope: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
    ) -> set[str]:
        """Return lexical bindings, reusing the initial walk for each AST scope.

        Ignore nested definitions' internal names so unrelated inner bindings
        cannot be mistaken for local shadows of an authenticated import.

        Args:
            scope: Function, async function or class whose immediate body
                contributes names to the shadowing and import-binding rules.

        Returns:
            Names bound directly in the requested lexical scope.
        """
        if scope not in self._bindings:
            self._bindings[scope] = bound_names(scope.body, skip_nested=True)
        return self._bindings[scope]


def case_contract_findings(
    path: Path,
    tree: ast.Module,
    repository_root: Path | None = None,
    topology: RepositoryTopology | None = None,
    test_roots: tuple[str, ...] = (),
    *,
    entrypoint_evidence: list[dict[str, object]] | None = None,
) -> list[Finding]:
    """Check registered test class contracts only with authenticated imports.

    Tests that merely reuse framework-like class or decorator names are not
    enough evidence. Shadowed imports and opaque callbacks remain unresolved.

    Args:
        path: Repository path for the file under analysis and Finding location.
        tree: Already parsed module whose imports and test classes are checked.
        repository_root: Repository source boundary for authenticated entrypoint origins.
        topology: Shared, already built repository relation graph, when available.
        test_roots: Additional explicitly configured repository-relative test roots.
        entrypoint_evidence: Optional sink for non-gating callable ownership observations.

    Returns:
        Proven TestUnit contract findings for directly bound framework APIs;
        ambiguous or unrelated local class definitions produce no finding.
    """
    aliases: dict[str, str] = {}
    module_aliases: dict[str, str] = {}
    certified_imports: set[ast.stmt] = set()
    for statement in tree.body:
        if isinstance(statement, ast.ImportFrom) and statement.module in {
            _FRAMEWORK,
            "rqgtest.core.unit",
        }:
            for alias in statement.names:
                if alias.name in {*_ROOT_METHODS, "TestUnit", "ITestCase"} and (
                    statement.module == _FRAMEWORK or alias.name == "TestUnit"
                ):
                    aliases[alias.asname or alias.name] = alias.name
                    certified_imports.add(statement)
        elif isinstance(statement, ast.Import):
            for alias in statement.names:
                if alias.name in {_FRAMEWORK, "rqgtest.core.unit"}:
                    root = alias.asname or alias.name.split(".")[0]
                    module_aliases[root] = alias.name if alias.asname else _FRAMEWORK
                    certified_imports.add(statement)
    # Abstract decorators must also have authenticated provenance: an unrelated
    # decorator named "abstractmethod" does not make a Case abstract.
    abstract_names: set[str] = set()
    abc_modules: set[str] = set()
    for statement in tree.body:
        if isinstance(statement, ast.ImportFrom) and statement.module == "abc":
            abstract_names.update(
                alias.asname or alias.name
                for alias in statement.names
                if alias.name == "abstractmethod"
            )
        elif isinstance(statement, ast.Import):
            abc_modules.update(
                alias.asname or "abc"
                for alias in statement.names
                if alias.name == "abc"
            )
    abc_shadowed: set[str] = set()
    for statement in tree.body:
        if isinstance(statement, ast.ImportFrom) and statement.module == "abc":
            abc_shadowed.update(
                alias.asname or alias.name
                for alias in statement.names
                if alias.name != "abstractmethod"
            )
        elif isinstance(statement, ast.Import):
            abc_shadowed.update(
                alias.asname or alias.name.split(".")[0]
                for alias in statement.names
                if alias.name != "abc"
            )
        else:
            abc_shadowed.update(bound_names([statement], skip_nested=True))
    # Two distinct canonical exports assigned the same local identifier are
    # ambiguous as well, so neither is certified as an abstract decorator.
    abc_shadowed.update(abstract_names & abc_modules)
    abstract_names.difference_update(abc_shadowed)
    abc_modules.difference_update(abc_shadowed)
    builtin_shadowed = bound_names(tree.body, skip_nested=True)
    property_names: set[str] = set()
    builtins_modules: set[str] = set()
    property_shadowed: set[str] = set()
    for statement in tree.body:
        if isinstance(statement, ast.ImportFrom) and statement.module == "builtins":
            for alias in statement.names:
                local = alias.asname or alias.name
                if alias.name == "property":
                    property_names.add(local)
                else:
                    property_shadowed.add(local)
        elif isinstance(statement, ast.Import):
            for alias in statement.names:
                local = alias.asname or alias.name.split(".")[0]
                if alias.name == "builtins":
                    builtins_modules.add(local)
                else:
                    property_shadowed.add(local)
        else:
            property_shadowed.update(bound_names([statement], skip_nested=True))
    property_shadowed.update(property_names & builtins_modules)
    property_names.difference_update(property_shadowed)
    builtins_modules.difference_update(property_shadowed)

    # Authentication is source-specific. Other imports or assignments that bind
    # the same symbol conservatively invalidate that framework provenance.
    shadowed = bound_names(
        [statement for statement in tree.body if statement not in certified_imports],
        skip_nested=True,
    )
    aliases = {
        name: meaning for name, meaning in aliases.items() if name not in shadowed
    }
    module_aliases = {
        name: meaning
        for name, meaning in module_aliases.items()
        if name not in shadowed
    }
    # An in-repository lookalike shadows the published rqgtest distribution.
    # A spelling match is not enough to authenticate framework identity.
    if repository_root is not None:
        search_dirs = (
            repository_root,
            path.parent if path.is_absolute() else repository_root / path.parent,
        )
        for directory in search_dirs:
            if (directory / "rqgtest.py").is_file() or (
                directory / "rqgtest" / "__init__.py"
            ).is_file():
                aliases.clear()
                module_aliases.clear()
                break
    parents = _CachedParents(
        {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    )
    context = TestContractContext(
        path=path,
        tree=tree,
        aliases=aliases,
        module_aliases=module_aliases,
        parents=parents,
        test_roots=test_roots,
        abstract_names=abstract_names,
        abc_modules=abc_modules,
        builtin_shadowed=builtin_shadowed,
        property_names=property_names,
        builtins_modules=builtins_modules,
        topology=topology,
    )
    findings: list[Finding] = []
    for statement in ast.walk(tree):
        node_context = replace(context, statement=statement)
        if not isinstance(statement, ast.ClassDef):
            continue
        bases = [
            _certified_symbol(base, aliases, module_aliases, parents)
            for base in statement.bases
        ]
        if len(bases) != 1 or bases[0] not in _ROOT_METHODS:
            continue
        declared = {
            method.name: method
            for method in statement.body
            if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        class_context = replace(node_context, declared=declared, base=bases[0])
        if (
            entrypoint_evidence is not None
            and (entry := declared.get("get_enterpoint")) is not None
        ):
            entrypoint_evidence.append(
                _case_entrypoint_evidence(class_context, statement, entry)
            )
        findings.extend(CaseInterfaceRule().evaluate(class_context))
        findings.extend(EmptyTestUnitRule().evaluate(class_context))
        findings.extend(AlwaysTrueOracleRule().evaluate(class_context))
        findings.extend(OracleIndependenceRule().evaluate(class_context))
        findings.extend(ProductionEntrypointIsolationRule().evaluate(class_context))
    return findings


@dataclass(frozen=True)
class TestContractContext:
    """Authenticated imports and AST are shared across all unit-test QG owners.

    Fields: path, tree, aliases, module_aliases, parents, abstract_names, abc_modules, builtin_shadowed."""

    path: Path
    tree: ast.Module
    aliases: dict[str, str]
    module_aliases: dict[str, str]
    parents: dict[ast.AST, ast.AST]
    test_roots: tuple[str, ...]
    abstract_names: set[str]
    abc_modules: set[str]
    builtin_shadowed: set[str]
    property_names: set[str]
    builtins_modules: set[str]
    statement: ast.AST | None = None
    declared: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] | None = None
    base: str = ""
    topology: RepositoryTopology | None = None
    entrypoints: _EntrypointTopology | None = field(
        default=None, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        """Keep the index only when the test path and topology are unchanged.

        Returns:
            None. A replaced context shares only a matching module index.
        """
        if self.topology is None:
            if self.entrypoints is not None:
                object.__setattr__(self, "entrypoints", None)
        elif (
            self.entrypoints is None
            or self.entrypoints.topology is not self.topology
            or self.entrypoints.path != self.path
        ):
            object.__setattr__(
                self, "entrypoints", _EntrypointTopology(self.topology, self.path)
            )


class EmptyTestUnitRule(CoreQualityRule[TestContractContext]):
    """QG243 rejects provably empty Case input streams under rqgtest 0.2.

    The executor never receives a Case collection from a user-written runner:
    the production Case itself supplies samples via get_input_data().
    """

    code = "QG243"

    def evaluate(self, context: TestContractContext) -> list[Finding]:
        """Report a definite empty data source without executing user Case code.

        Args:
            context: Source-authenticated Case and its parsed input method.

        Returns:
            One QG243 finding for an empty stream, otherwise no findings.
        """
        owner = context.statement
        if not isinstance(owner, ast.ClassDef):
            raise TypeError("QG243 requires an authenticated concrete Case class")
        source = (context.declared or {}).get("get_input_data")
        if source is None:
            return []
        body = list(source.body)
        if (
            body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            body = body[1:]
        if len(body) != 1:
            return []
        statement = body[0]
        empty = False
        if isinstance(statement, ast.Return):
            value = statement.value
            empty = _provably_empty_cases(value) if value is not None else True
            if (
                isinstance(value, ast.Call)
                and isinstance(value.func, ast.Name)
                and value.func.id == "iter"
                and len(value.args) == 1
                and not value.keywords
                and "iter" not in context.builtin_shadowed
            ):
                empty = _provably_empty_cases(value.args[0])
        elif isinstance(statement, ast.Expr) and isinstance(
            statement.value, ast.YieldFrom
        ):
            empty = _provably_empty_cases(statement.value.value)
        if not empty:
            return []
        return [
            _finding(
                context.path,
                source,
                "QG243",
                "Case 的 get_input_data 返回确定为空的样本流，不能形成有效执行。",
                f"{owner.name}.get_input_data",
            )
        ]


class CaseInterfaceRule(CoreQualityRule[TestContractContext]):
    """QG241 owns required Case methods and their executable signatures.

    The rule evaluates its supplied analysis context and reports evidence-backed findings."""

    code = "QG241"

    def evaluate(self, context: TestContractContext) -> list[Finding]:
        """Evaluate QG241 using the supplied rule evidence.

        Args:
            context: Precollected typed analysis facts for this rule.

        Returns:
            Findings backed by the supplied evidence, or an empty list."""
        path, tree, parents = context.path, context.tree, context.parents
        statement, declared, base = context.statement, context.declared, context.base
        findings: list[Finding] = []
        required_names = _ROOT_METHODS[base]
        missing = sorted(required_names - declared.keys())
        if missing and not _is_asserted_rejection(
            statement, tree, parents, "TypeError"
        ):
            findings.append(
                _finding(
                    path,
                    statement,
                    "QG241",
                    "Case 缺少必需的公开行为方法：" + ", ".join(missing),
                    statement.name,
                )
            )
        required = {"get_enterpoint": 0, "equals": 2}
        required.update({"get_input_data": 0, "get_output_data": 0})
        for method_name, required_args in required.items():
            method = declared.get(method_name)
            if method is None:
                continue
            property_required = False
            if _invalid_case_override(
                method, required_args, property_required, context
            ):
                findings.append(
                    _finding(
                        path,
                        method,
                        "QG241",
                        "标准 Case 方法不满足实例绑定、同步调用、参数个数或 property 契约："
                        + method_name,
                        statement.name,
                    )
                )
            elif method_name == "get_enterpoint":
                findings.extend(_entrypoint_value_findings(context, method))
        return findings


def _entrypoint_value_findings(
    context: TestContractContext,
    method: ast.FunctionDef | ast.AsyncFunctionDef,
) -> list[Finding]:
    """按执行器的 Callable 返回合同检查确定值，保留动态结果的分析边界。

    确定违约只采用未包装方法的直接字面量返回；局部引用复用既有绑定身份，
    控制流、工厂调用和运行时重绑定保留具体未知原因。
    """
    result: ast.AST | None = None
    location: ast.AST = method
    reason = (
        "DECORATED_RETURN_UNRESOLVED"
        if method.decorator_list
        else "IMPLICIT_NONE_RETURN"
    )
    case = context.statement
    definitions = [
        statement
        for statement in case.body
        if method.name in bound_names([statement], skip_nested=True)
    ]
    if case.decorator_list or definitions != [method]:
        reason = "CASE_METHOD_IDENTITY_UNRESOLVED"
    for statement in () if reason.endswith("UNRESOLVED") else method.body:
        if isinstance(statement, ast.Return):
            location = statement.value or statement
            result = statement.value
            reason = "RETURN_VALUE"
            break
        if isinstance(
            statement,
            (
                ast.Assign,
                ast.AnnAssign,
                ast.Import,
                ast.ImportFrom,
                ast.FunctionDef,
                ast.AsyncFunctionDef,
                ast.Pass,
            ),
        ):
            continue
        if isinstance(statement, ast.Expr) and isinstance(
            statement.value, ast.Constant
        ):
            continue
        location = statement
        reason = "RETURN_CONTROL_FLOW_UNRESOLVED"
        break

    unknown = reason.endswith("UNRESOLVED")
    if reason not in {"DECORATED_RETURN_UNRESOLVED", "CASE_METHOD_IDENTITY_UNRESOLVED"}:
        pending = list(method.body)
        while pending:
            node = pending.pop()
            if isinstance(
                node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
            ):
                pending.extend(outer_definition_expressions(node))
                continue
            if isinstance(node, (ast.Yield, ast.YieldFrom)):
                location, result, reason = node, None, "GENERATOR_ENTRYPOINT_RETURN"
                unknown = False
                break
            pending.extend(ast.iter_child_nodes(node))
    if not unknown and isinstance(result, (ast.Name, ast.Attribute, ast.Lambda)):
        if (
            isinstance(result, ast.Name)
            and result.id in bound_names(method.body, skip_nested=True)
            and not entrypoint_return_bindings(method, context.tree)
        ):
            unknown = True
            reason = "LOCAL_VALUE_CALLABILITY_UNRESOLVED"
        else:
            # 引用本身不构成违约；真实调用身份仍由既有拓扑与执行器验证。
            return []
    non_callable = not unknown and (
        result is None
        or isinstance(result, (ast.Constant, ast.List, ast.Tuple, ast.Set, ast.Dict))
    )
    finding = _finding(
        context.path,
        location,
        "QG241",
        "get_enterpoint 的确定返回值不可调用，无法满足 TestUnit 的 Callable 合同。"
        if non_callable
        else "get_enterpoint 的动态返回值尚未证明可调用，需核对工厂或控制流的返回合同。",
        f"{context.statement.name}.get_enterpoint",
    )
    finding.evidence.update(
        {
            "contract": "callable_return",
            "resolution": "NON_CALLABLE" if non_callable else "UNKNOWN",
            "reason": reason
            if reason != "RETURN_VALUE"
            else (
                "LITERAL_NON_CALLABLE"
                if non_callable
                else "DYNAMIC_RESULT_CALLABILITY_UNRESOLVED"
            ),
        }
    )
    if non_callable:
        return [finding]
    return [
        replace(
            finding,
            severity="info",
            confidence="low",
            evidence={
                **finding.evidence,
                "kind": "UNRESOLVED_TEST_CONTRACT",
                "absolute_blocker": False,
            },
        )
    ]


class AlwaysTrueOracleRule(CoreQualityRule[TestContractContext]):
    """QG242 owns provably unconditional output acceptance.

    The rule evaluates its supplied analysis context and reports evidence-backed findings."""

    code = "QG242"

    def evaluate(self, context: TestContractContext) -> list[Finding]:
        """Evaluate QG242 using the supplied rule evidence.

        Args:
            context: Precollected typed analysis facts for this rule.

        Returns:
            Findings backed by the supplied evidence, or an empty list."""
        path, statement, declared = context.path, context.statement, context.declared
        method = declared.get("equals")
        if method is not None and _always_true_comparator(method):
            return [
                _finding(
                    path,
                    method,
                    "QG242",
                    "equals 无条件通过，无法检出错误输出。",
                    statement.name,
                )
            ]
        return []


class OracleIndependenceRule(CoreQualityRule[TestContractContext]):
    """QG244 owns output observation and forbidden implementation-shape oracles.

    The rule evaluates its supplied analysis context and reports evidence-backed findings."""

    code = "QG244"

    def evaluate(self, context: TestContractContext) -> list[Finding]:
        """Evaluate QG244 using the supplied rule evidence.

        Args:
            context: Precollected typed analysis facts for this rule.

        Returns:
            Findings backed by the supplied evidence, or an empty list."""
        path, statement, declared = context.path, context.statement, context.declared
        tree, parents = context.tree, context.parents
        findings: list[Finding] = []
        method = declared.get("equals")
        if (
            method is not None
            and not _always_true_comparator(method)
            and _ignores_observed_output(method)
        ):
            findings.append(
                _finding(
                    path,
                    method,
                    "QG244",
                    "equals 未读取被测接口实际输出，无法依据观察值判断正确性。",
                    statement.name,
                )
            )
        for method_name in ("equals", "get_output_data"):
            method = declared.get(method_name)
            if method is None:
                continue
            entry = declared.get("get_enterpoint")
            target_refs = (
                entrypoint_return_bindings(entry, tree) if entry is not None else set()
            )
            witness = _source_shape_witness(method, tree, parents, target_refs)
            if witness is not None:
                findings.append(
                    _finding(
                        path,
                        witness,
                        "QG244",
                        "行为 Oracle 从受测入口读取函数源码/字节码形状，"
                        "而不是约束公开调用结果。",
                        statement.name,
                    )
                )
        return findings


class ProductionEntrypointIsolationRule(CoreQualityRule[TestContractContext]):
    """QG245 阻止 Case 自行执行已证明相同的受测入口。

    普通入口沿用来源绑定与共享图；进程启动器还须证明实际命令相同，
    不能将同一 subprocess.run 执行的输入准备命令当作被测 CLI。
    """

    code = "QG245"

    def evaluate(self, context: TestContractContext) -> list[Finding]:
        """Find calls that execute the same production target a Case declares.

        Args:
            context: A concrete Case class with its source and topology bindings.

        Returns:
            QG245 findings for provable entrypoint calls inside Case methods.
        """
        declared = context.declared or {}
        entry = declared.get("get_enterpoint")
        if entry is None:
            return []
        root_refs = entrypoint_return_bindings(entry, context.tree)
        owner = context.statement
        if not isinstance(owner, ast.ClassDef):
            return []
        if root_refs == {"import:subprocess.run"}:
            return _process_entrypoint_findings(context, root_refs)
        result: list[Finding] = []
        for method_name in _ROOT_METHODS[context.base]:
            method = declared.get(method_name)
            if method is None:
                continue
            witness = entrypoint_call_witness(method, root_refs, context.tree)
            if witness is None:
                witness = _graph_entrypoint_call_witness(
                    method, entry, context.entrypoints
                )
            if witness is not None:
                result.append(
                    _finding(
                        context.path,
                        witness,
                        "QG245",
                        "Case 的四个合同方法禁止自行执行被测生产入口；"
                        "必须由 TestUnit 调用，并使用独立输入与 Oracle。",
                        f"{owner.name}.{method_name}",
                    )
                )
        return result


def _literal_process_command(
    arguments: list[ast.expr], keywords: list[ast.keyword]
) -> tuple[str, ...] | None:
    """读取未覆盖进程派发环境的静态 argv；动态命令保持未知。

    Args:
        arguments: subprocess.run 或 TestUnit 提供的位置参数。
        keywords: 同一调用的关键字参数；check 等结果控制项不改变命令身份。

    Returns:
        字面量命令向量；参数动态、重复或改变 cwd/env/executable/shell 时返回 None。
    """
    command_keywords = [item.value for item in keywords if item.arg == "args"]
    if len(arguments) == 1 and not command_keywords:
        expression = arguments[0]
    elif not arguments and len(command_keywords) == 1:
        expression = command_keywords[0]
    else:
        return None
    for item in keywords:
        if item.arg is None:
            return None
        if item.arg in {"cwd", "env", "executable", "shell"}:
            expected = False if item.arg == "shell" else None
            if (
                not isinstance(item.value, ast.Constant)
                or item.value.value is not expected
            ):
                return None
    try:
        command = ast.literal_eval(expression)
    except (ValueError, TypeError):
        return None
    if (
        isinstance(command, (list, tuple))
        and command
        and all(isinstance(item, str) for item in command)
    ):
        return tuple(command)
    return None


def _process_entrypoint_findings(
    context: TestContractContext, targets: set[str]
) -> list[Finding]:
    """用 TestUnit 的真实命令输入区分提前执行和其他进程准备工作。

    Args:
        context: 已认证为 subprocess.run 入口的 Case 及其共享源码上下文。
        targets: 已由现有来源解析器确认的启动器身份。

    Returns:
        同命令的确定违规，或无法区分动态命令的非阻断候选；不同目标不报违规。
    """
    declared = context.declared or {}
    source = declared.get("get_input_data")
    commands: set[tuple[str, ...]] = set()
    unknown_inputs = source is None
    pending = list(source.body) if source is not None else []
    while pending:
        node = pending.pop()
        if isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
        ):
            continue
        if isinstance(node, ast.YieldFrom):
            unknown_inputs = True
        elif isinstance(node, ast.Yield):
            sample = node.value
            command = None
            if isinstance(sample, ast.Tuple) and len(sample.elts) == 2:
                args, kwargs = sample.elts
                if (
                    isinstance(args, ast.Tuple)
                    and isinstance(kwargs, ast.Dict)
                    and all(
                        isinstance(key, ast.Constant) and isinstance(key.value, str)
                        for key in kwargs.keys
                    )
                ):
                    command = _literal_process_command(
                        args.elts,
                        [
                            ast.keyword(arg=key.value, value=value)
                            for key, value in zip(kwargs.keys, kwargs.values)
                        ],
                    )
            if command is None:
                unknown_inputs = True
            else:
                commands.add(command)
        pending.extend(ast.iter_child_nodes(node))
    unknown_inputs = unknown_inputs or not commands
    findings: list[Finding] = []
    for name in _ROOT_METHODS[context.base]:
        method = declared.get(name)
        if method is None:
            continue
        probe = deepcopy(method)
        uncertain = None
        matched = None
        saw_invocation = False
        while (
            witness := entrypoint_call_witness(probe, targets, context.tree)
        ) is not None:
            saw_invocation = True
            command = _literal_process_command(witness.args, witness.keywords)
            if command is not None and command in commands:
                matched = witness
                break
            if (
                command is None
                or unknown_inputs
                or any(command[0] == target[0] for target in commands)
            ):
                uncertain = witness
            # 只在私有副本屏蔽已处理的调用，保留所有原绑定和后续调用。
            # 否则首个 git init 会掩盖随后真正提前执行的受测命令。
            witness.func = ast.Tuple(elts=[witness.func], ctx=ast.Load())
        if not saw_invocation:
            uncertain = _graph_entrypoint_call_witness(
                method, declared["get_enterpoint"], context.entrypoints
            )
        witness = matched if matched is not None else uncertain
        if witness is None:
            continue
        finding = _finding(
            context.path,
            witness,
            "QG245",
            "Case 提前执行了交给 TestUnit 的同一被测命令；应由 TestUnit 独占执行。",
            f"{context.statement.name}.{name}",
        )
        if matched is None:
            finding = replace(
                finding,
                severity="info",
                confidence="low",
                message="Case 调用了进程启动器，但命令目标身份无法静态确认；尚未证明提前执行被测命令。",
                suggestion="核对准备命令与 TestUnit 的实际命令、派发环境及调用路径。",
                evidence={
                    "framework": _FRAMEWORK,
                    "kind": "UNRESOLVED_COMMAND_IDENTITY",
                    "absolute_blocker": False,
                },
            )
        findings.append(finding)
    return findings


class _EntrypointTopology:
    """Reuse symbol lookup and reverse call proofs within one test module."""

    def __init__(self, topology: RepositoryTopology, path: Path) -> None:
        """Bind an immutable repository topology to one test module.

        Args:
            topology: Resolved symbols and direct calls for the current revision.
            path: Relative path of the test module being evaluated.
        Returns:
            None. Symbol lookup is deferred until the first graph proof.
        """
        self.topology = topology
        self.path = path
        self._last_proof: (
            tuple[ast.FunctionDef | ast.AsyncFunctionDef, set[str]] | None
        ) = None

    @cached_property
    def _symbols(self) -> tuple[dict[int, set[str]], dict[str, SymbolFact]]:
        callables: dict[int, set[str]] = {}
        symbols: dict[str, SymbolFact] = {}
        for symbol in self.topology.symbols:
            symbols[symbol.symbol_id] = symbol
            if symbol.kind in {"method", "function"} and symbol.path == self.path:
                callables.setdefault(symbol.line, set()).add(symbol.symbol_id)
        return callables, symbols

    def callable_id(self, line: int) -> str | None:
        """Resolve a callable only when one identity occupies the line.

        Args:
            line: Declaration line in the current test module.
        Returns:
            The unique symbol ID or None when absent or ambiguous.
        """
        ids = self._symbols[0].get(line)
        return next(iter(ids)) if ids is not None and len(ids) == 1 else None

    def source_owner(
        self, declaration_line: int, site: ast.Return
    ) -> SymbolFact | None:
        """Resolve one high-confidence return reference to an authored callable.

        Args:
            declaration_line: Source line of the Case getter.
            site: Proven direct reference return inside that getter.

        Returns:
            One authoritative definition, or None for ambiguous source evidence.
        """
        caller = self.callable_id(declaration_line)
        if caller is None:
            return None
        symbols = self._symbols[1]
        value = site.value
        if value is None:
            return None
        targets = {
            edge.target_id
            for edge in self.topology.outgoing(caller, (UsageKind.CALLABLE_REFERENCE,))
            if edge.path == self.path
            and edge.line == value.lineno
            and edge.confidence == "high"
            and (
                not isinstance(value, ast.Attribute)
                or symbols[edge.target_id].name == value.attr
            )
        }
        if len(targets) != 1:
            return None
        owner = symbols[next(iter(targets))]
        if owner.kind not in {"function", "method", "class"} or owner.decorators:
            return None
        return owner

    def reachable(
        self, entry: ast.FunctionDef | ast.AsyncFunctionDef, entry_id: str
    ) -> set[str]:
        """Find the direct-call closure of the returned callable.

        Args:
            entry: The Case method returning the production callable.
            entry_id: Unambiguous symbol of that method in this topology.
        Returns:
            The proven target symbols and their transitive callers.
        """
        if self._last_proof is not None and self._last_proof[0] is entry:
            return self._last_proof[1]
        # An Attribute's parent can also have a CALLABLE_REFERENCE edge.
        # For a returned Class.method only the leaf qualifies.
        returns = {
            node.lineno: node.value
            for node in ast.walk(entry)
            if isinstance(node, ast.Return)
            and isinstance(node.value, (ast.Name, ast.Attribute))
        }
        symbols = self._symbols[1]
        reachable = {
            edge.target_id
            for edge in self.topology.outgoing(
                entry_id, (UsageKind.CALLABLE_REFERENCE,)
            )
            if edge.path == self.path
            and edge.confidence == "high"
            and edge.line in returns
            and (
                isinstance(returns[edge.line], ast.Name)
                or symbols[edge.target_id].name == returns[edge.line].attr
            )
        }
        frontier = list(reachable)
        while frontier:
            target = frontier.pop()
            for edge in self.topology.incoming(target, (UsageKind.DIRECT_CALL,)):
                if edge.confidence == "high" and edge.source_id not in reachable:
                    reachable.add(edge.source_id)
                    frontier.append(edge.source_id)
        self._last_proof = (entry, reachable)
        return reachable


def _case_entrypoint_evidence(
    context: TestContractContext,
    case: ast.ClassDef,
    entry: ast.FunctionDef | ast.AsyncFunctionDef,
) -> dict[str, object]:
    """Project source ownership independently of QG findings or gate severity."""
    result: dict[str, object] = {
        "path": context.path.as_posix(),
        "line": entry.lineno,
        "case": case.name,
        "status": "UNKNOWN",
        "reason": "return_binding_unverified",
    }
    if case.decorator_list or [
        statement
        for statement in case.body
        if entry.name in bound_names([statement], skip_nested=True)
    ] != [entry]:
        return result
    site = straight_line_entrypoint_reference(entry, context.tree)
    if site is None:
        return result
    result["reason"] = "source_owner_unverified"
    if context.entrypoints is None:
        return result
    owner = context.entrypoints.source_owner(entry.lineno, site)
    if owner is None:
        return result
    path = owner.path
    result.update(
        status=(
            "TEST_SOURCE"
            if is_test_source_path(path, context.test_roots)
            else "OUTSIDE_TEST_SOURCE"
        ),
        reason="authored_callable_reference",
        definition={
            "path": path.as_posix(),
            "line": owner.line,
            "symbol": owner.symbol_id,
        },
    )
    return result


def _graph_entrypoint_call_witness(
    method: ast.FunctionDef | ast.AsyncFunctionDef,
    entry: ast.FunctionDef | ast.AsyncFunctionDef,
    index: _EntrypointTopology | None,
) -> ast.Call | None:
    """Prove that a high-confidence direct call reaches the Case entrypoint."""
    if index is None:
        return None
    entry_id = index.callable_id(entry.lineno)
    caller_id = index.callable_id(method.lineno)
    if entry_id is None or caller_id is None:
        return None
    reachable = index.reachable(entry, entry_id)
    if not reachable:
        return None
    lines = {
        edge.line
        for edge in index.topology.outgoing(caller_id, (UsageKind.DIRECT_CALL,))
        if edge.path == index.path
        and edge.confidence == "high"
        and edge.target_id in reachable
    }
    for node in ast.walk(method):
        if isinstance(node, ast.Call) and node.lineno in lines:
            return node
    return None


def _certified_symbol(
    expression: ast.expr,
    aliases: dict[str, str],
    module_aliases: dict[str, str],
    parents: dict[ast.AST, ast.AST],
) -> str | None:
    """Resolve only explicit canonical imports, including module-qualified uses."""
    if isinstance(expression, ast.Name):
        if _locally_bound(expression.id, expression, parents):
            return None
        return aliases.get(expression.id)
    if not isinstance(expression, ast.Attribute):
        return None
    parts: list[str] = []
    node = expression
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name) or _locally_bound(node.id, expression, parents):
        return None
    bound_module = module_aliases.get(node.id)
    if bound_module is None:
        return None
    qualified = bound_module + "." + ".".join(reversed(parts))
    if qualified.startswith(_FRAMEWORK + "."):
        symbol = qualified[len(_FRAMEWORK) + 1 :]
        if symbol in {*_ROOT_METHODS, "TestUnit", "ITestCase"}:
            return symbol
        if symbol == "core.unit.TestUnit":
            return "TestUnit"
    return None


def _provably_empty_cases(value: ast.expr) -> bool:
    """An empty Case batch remains empty under a pure conditional selection."""
    if isinstance(value, (ast.List, ast.Tuple)):
        return not value.elts
    if isinstance(value, ast.IfExp):
        return _provably_empty_cases(value.body) and _provably_empty_cases(value.orelse)
    return False


def _invalid_case_override(
    method: ast.FunctionDef | ast.AsyncFunctionDef,
    required_args: int,
    property_required: bool,
    context: TestContractContext,
) -> bool:
    """Reject an incompatible override using one authenticated Case context."""
    abstract_names = context.abstract_names
    abc_modules = context.abc_modules
    parents = context.parents
    builtin_shadowed = context.builtin_shadowed
    property_names = context.property_names
    builtins_modules = context.builtins_modules
    proven_decorators: set[str] = set()
    for decorator in method.decorator_list:
        canonical: str | None = None
        if isinstance(decorator, ast.Name) and not _locally_bound(
            decorator.id, decorator, parents
        ):
            if decorator.id in {"property", "staticmethod", "classmethod"}:
                if decorator.id not in builtin_shadowed:
                    canonical = decorator.id
            elif decorator.id in abstract_names:
                canonical = "abstractmethod"
            elif decorator.id in property_names:
                canonical = "property"
        elif (
            isinstance(decorator, ast.Attribute)
            and isinstance(decorator.value, ast.Name)
            and not _locally_bound(decorator.value.id, decorator, parents)
        ):
            if decorator.attr == "abstractmethod" and decorator.value.id in abc_modules:
                canonical = "abstractmethod"
            elif (
                decorator.attr == "property" and decorator.value.id in builtins_modules
            ):
                canonical = "property"
        if canonical is None:
            return False  # A wrapper may change binding, arity or abstraction.
        proven_decorators.add(canonical)
    if proven_decorators & {"classmethod", "staticmethod", "abstractmethod"}:
        return True
    if ("property" in proven_decorators) != property_required:
        return True
    if isinstance(method, ast.AsyncFunctionDef):
        return True
    body = [
        statement
        for statement in method.body
        if not (
            isinstance(statement, ast.Expr)
            and isinstance(statement.value, ast.Constant)
            and isinstance(statement.value.value, str)
        )
    ]
    if len(body) == 1:
        statement = body[0]
        if isinstance(statement, ast.Raise) and statement.exc is not None:
            raised = (
                statement.exc.func
                if isinstance(statement.exc, ast.Call)
                else statement.exc
            )
            if isinstance(raised, ast.Name) and raised.id == "NotImplementedError":
                return True
        if isinstance(statement, ast.Return) and isinstance(statement.value, ast.Name):
            if statement.value.id == "NotImplemented":
                return True
    args = method.args
    positions = [*args.posonlyargs, *args.args]
    expected = required_args + 1  # Python passes the bound instance.
    required_positional = len(positions) - len(args.defaults)
    if required_positional > expected:
        return True
    if len(positions) < expected and args.vararg is None:
        return True
    if any(default is None for default in args.kw_defaults):
        return True  # Required keyword-only args are never supplied by TestUnit.
    return False


def _expr_always_true(node: ast.expr | None) -> bool:
    """Only simplify identities that are literally true regardless of runtime data."""
    if isinstance(node, ast.Constant):
        return node.value is True
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        # Negating the literal False has no target-specific side effects.
        return isinstance(node.operand, ast.Constant) and node.operand.value is False
    if isinstance(node, ast.IfExp):
        return _expr_always_true(node.body) and _expr_always_true(node.orelse)
    if isinstance(node, ast.BoolOp):
        if isinstance(node.op, ast.And):
            return all(_expr_always_true(value) for value in node.values)
        if isinstance(node.op, ast.Or):
            for value in node.values:
                if _expr_always_true(value):
                    return True
                if not isinstance(value, ast.Constant) or value.value is not False:
                    break
            return False
    return False


def _always_true_comparator(method: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Recognize unconditional acceptance, without guessing target semantics."""
    statements = [
        stmt
        for stmt in method.body
        if not (
            isinstance(stmt, ast.Expr)
            and isinstance(stmt.value, ast.Constant)
            and isinstance(stmt.value.value, str)
        )
    ]
    if len(statements) == 1 and isinstance(statements[0], ast.Return):
        return _expr_always_true(statements[0].value)
    if len(statements) == 1 and isinstance(statements[0], ast.If):
        branch = statements[0]
        return (
            len(branch.body) == 1
            and len(branch.orelse) == 1
            and isinstance(branch.body[0], ast.Return)
            and isinstance(branch.orelse[0], ast.Return)
            and _expr_always_true(branch.body[0].value)
            and _expr_always_true(branch.orelse[0].value)
        )
    if len(statements) == 2 and isinstance(statements[0], ast.If):
        branch, fallback = statements
        return (
            not branch.orelse
            and len(branch.body) == 1
            and isinstance(branch.body[0], ast.Return)
            and isinstance(fallback, ast.Return)
            and _expr_always_true(branch.body[0].value)
            and _expr_always_true(fallback.value)
        )
    return False


def _ignores_observed_output(method: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """A comparator must read its second argument; caller only passes two observations."""
    if len(method.args.posonlyargs) + len(method.args.args) != 3:
        return False  # Unknown signature: QG241 owns incompatible signatures.
    actual_name = [*method.args.posonlyargs, *method.args.args][2].arg
    # Only the method body can observe the value supplied by TestUnit.
    # Defining an unused nested function does not execute its body; a live
    # reference to that function (or dynamic lookup) keeps execution UNKNOWN.
    executable: list[ast.AST] = []
    nested_readers: list[ast.AST] = []
    pending: list[ast.AST] = list(method.body)
    while pending:
        node = pending.pop()
        if isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
        ):
            if any(
                isinstance(child, ast.Name)
                and isinstance(child.ctx, ast.Load)
                and child.id == actual_name
                for child in ast.walk(node)
            ):
                nested_readers.append(node)
            continue
        executable.append(node)
        pending.extend(ast.iter_child_nodes(node))
    if any(
        isinstance(node, ast.Name)
        and isinstance(node.ctx, ast.Load)
        and node.id == actual_name
        for node in executable
    ):
        return False
    if not nested_readers:
        return True
    # Nested lambdas and classes, decorators, or indirectly invoked closures
    # are not statically certified as unexecuted; avoid blocking on a guess.
    if any(
        not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        or node.decorator_list
        for node in nested_readers
    ):
        return False
    unused_names = {node.name for node in nested_readers}
    return not any(
        isinstance(node, ast.Name)
        and isinstance(node.ctx, ast.Load)
        and node.id in unused_names
        or isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in {"locals", "globals", "vars", "eval", "exec"}
        for node in executable
    )


def _source_shape_witness(
    method: ast.FunctionDef | ast.AsyncFunctionDef,
    tree: ast.Module,
    parents: dict[ast.AST, ast.AST],
    target_refs: set[str],
) -> ast.AST | None:
    """Find only explicitly bound introspection of this Case's public entry point."""
    inspect_aliases = {
        alias.asname or "inspect"
        for stmt in tree.body
        if isinstance(stmt, ast.Import)
        for alias in stmt.names
        if alias.name == "inspect"
    }
    introspection_aliases = {
        alias.asname or alias.name
        for stmt in tree.body
        if isinstance(stmt, ast.ImportFrom) and stmt.module == "inspect"
        for alias in stmt.names
        if alias.name in {"getsource", "getsourcelines"}
    }
    source_names = {"getsource", "getsourcelines"}
    shadowed = bound_names(
        [
            stmt
            for stmt in tree.body
            if not (
                isinstance(stmt, ast.Import)
                and any(alias.name == "inspect" for alias in stmt.names)
                or isinstance(stmt, ast.ImportFrom)
                and stmt.module == "inspect"
            )
        ],
        skip_nested=True,
    )
    inspect_aliases.difference_update(shadowed)
    introspection_aliases.difference_update(shadowed)

    def is_entry(expr: ast.expr) -> bool:
        """Recognize the canonical no-argument TestCase entrypoint accessor call.

        Args:
            expr: AST expression tested for direct self.get_enterpoint() invocation.

        Returns:
            True only for an unqualified, no-argument accessor call on self."""
        return (
            isinstance(expr, ast.Call)
            and not expr.args
            and not expr.keywords
            and isinstance(expr.func, ast.Attribute)
            and expr.func.attr == "get_enterpoint"
            and isinstance(expr.func.value, ast.Name)
            and expr.func.value.id == "self"
        )

    # Track an unambiguous, never-reassigned local alias to the entry point.
    writes: dict[str, int] = {}
    for node in ast.walk(method):
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            writes[node.id] = writes.get(node.id, 0) + 1
    entry_aliases = {
        stmt.targets[0].id
        for stmt in method.body
        if isinstance(stmt, ast.Assign)
        and len(stmt.targets) == 1
        and isinstance(stmt.targets[0], ast.Name)
        and is_entry(stmt.value)
        and writes.get(stmt.targets[0].id) == 1
    }

    def is_source_target(expr: ast.expr) -> bool:
        """Recognize the entrypoint call or its unique non-reassigned local alias.

        Args:
            expr: AST expression that may represent the observed entrypoint.

        Returns:
            True for the direct accessor or a proven single-assignment alias;
            never treats arbitrary local names as entrypoint evidence."""
        if is_entry(expr) or (isinstance(expr, ast.Name) and expr.id in entry_aliases):
            return True
        if isinstance(expr, (ast.Name, ast.Attribute)):
            base = expr
            while isinstance(base, ast.Attribute):
                base = base.value
            # A shadowed import name does not authenticate the production target.
            if isinstance(base, ast.Name) and _locally_bound(base.id, expr, parents):
                return False
            return stable_reference(expr, tree) in target_refs
        return False

    # Nested functions and lambdas can be declared without being invoked.
    # Reading source only inside such a declaration is not proof that the
    # running comparator has inspected its entry point. Preserve UNKNOWN.
    body_nodes = list(reversed(method.body))
    while body_nodes:
        node = body_nodes.pop()
        if isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
        ):
            continue
        body_nodes.extend(reversed(list(ast.iter_child_nodes(node))))
        if isinstance(node, ast.Attribute) and node.attr in {"__code__", "__closure__"}:
            if is_source_target(node.value):
                return node
        if (
            not isinstance(node, ast.Call)
            or not node.args
            or not is_source_target(node.args[0])
        ):
            continue
        func = node.func
        if isinstance(func, ast.Attribute):
            if (
                func.attr in source_names
                and isinstance(func.value, ast.Name)
                and func.value.id in inspect_aliases
                and not _locally_bound(func.value.id, node, parents)
            ):
                return node
        if isinstance(func, ast.Name):
            if func.id in introspection_aliases and not _locally_bound(
                func.id, node, parents
            ):
                return node
    return None


def _is_asserted_rejection(
    node: ast.AST, tree: ast.Module, parents: dict[ast.AST, ast.AST], error: str
) -> bool:
    """Do not report a broken Case that an actual pytest guard expects to reject."""
    pytest_imports: set[ast.stmt] = set()
    pytest_aliases: set[str] = set()
    raises_aliases: set[str] = set()
    foreign_names: set[str] = set()
    for statement in tree.body:
        if isinstance(statement, ast.Import):
            for alias in statement.names:
                local = alias.asname or alias.name.split(".")[0]
                if alias.name == "pytest":
                    pytest_aliases.add(local)
                    pytest_imports.add(statement)
                else:
                    foreign_names.add(local)
            continue
        if not isinstance(statement, ast.ImportFrom):
            continue
        for alias in statement.names:
            local = alias.asname or alias.name
            if statement.module == "pytest" and alias.name == "raises":
                raises_aliases.add(local)
                pytest_imports.add(statement)
            else:
                foreign_names.add(local)
    # A foreign import, global assignment or duplicate binding means the
    # advertised pytest.raises guard is not source-proven anymore.
    shadowed = (
        bound_names(
            [statement for statement in tree.body if statement not in pytest_imports],
            skip_nested=True,
        )
        | foreign_names
        | (pytest_aliases & raises_aliases)
    )
    pytest_aliases.difference_update(shadowed)
    raises_aliases.difference_update(shadowed)
    current = parents.get(node)
    while current is not None and not isinstance(current, ast.Module):
        if not isinstance(current, ast.With):
            current = parents.get(current)
            continue
        for item in current.items:
            ctx = item.context_expr
            if not (
                isinstance(ctx, ast.Call) and len(ctx.args) == 1 and not ctx.keywords
            ):
                continue
            expected = ctx.args[0]
            if not isinstance(expected, ast.Name) or expected.id != error:
                continue
            name = ctx.func
            if (
                isinstance(name, ast.Name)
                and name.id in raises_aliases
                and not _locally_bound(name.id, ctx, parents)
            ):
                return True
            if (
                isinstance(name, ast.Attribute)
                and name.attr == "raises"
                and isinstance(name.value, ast.Name)
                and name.value.id in pytest_aliases
                and not _locally_bound(name.value.id, ctx, parents)
            ):
                return True
        current = parents.get(current)
    return False


def _locally_bound(name: str, node: ast.AST, parents: dict[ast.AST, ast.AST]) -> bool:
    """Fail conservative when an enclosing lexical scope replaces the import."""
    current = parents.get(node)
    crossed_function = False
    while current is not None and not isinstance(current, ast.Module):
        if isinstance(current, ast.ClassDef) and not crossed_function:
            bound = (
                parents.bound_names(current)
                if isinstance(parents, _CachedParents)
                else bound_names(current.body, skip_nested=True)
            )
            if name in bound:
                return True
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            crossed_function = True
            parameters = current.args
            named = [*parameters.posonlyargs, *parameters.args, *parameters.kwonlyargs]
            if any(arg.arg == name for arg in named):
                return True
            if any(
                arg is not None and arg.arg == name
                for arg in (parameters.vararg, parameters.kwarg)
            ):
                return True
            body = current.body if not isinstance(current, ast.Lambda) else []
            bound = (
                (
                    parents.bound_names(current)
                    if isinstance(parents, _CachedParents)
                    else bound_names(body, skip_nested=True)
                )
                if not isinstance(current, ast.Lambda)
                else set()
            )
            if name in bound:
                return True
        current = parents.get(current)
    return False


def _finding(
    path: Path, node: ast.AST, code: str, message: str, symbol: str
) -> Finding:
    """Keep each witness tied to its real source location."""
    return Finding(
        code=code,
        severity="critical"
        if code in {"QG241", "QG242", "QG244", "QG245"}
        else "error",
        confidence="high",
        path=path.as_posix(),
        line=node.lineno,
        column=node.col_offset + 1,
        symbol=symbol,
        message=message,
        suggestion="修复当前行为 Case 的可执行合同；不约束被测业务函数的内部实现。",
        evidence={
            "framework": _FRAMEWORK,
            "kind": "PROVEN_TEST_CONTRACT",
            "absolute_blocker": True,
        },
        source="test-contract",
    )
