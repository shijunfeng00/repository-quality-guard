"""Conservative source-bound argument binding for uniquely declared Python functions.

No project module is imported or executed. Only an explicit module-level
function or an explicit repository-local import is eligible; decorators,
rebindings, unresolved imports, dynamic splats and methods remain open-world.
"""

from __future__ import annotations

import ast
import hashlib
import inspect
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict

from .relation_partitions import RelationPartitions

from .analysis_snapshot import RepositoryAnalysisSnapshot
from .core_rule_contract import CoreQualityRule
from .model import Finding
from .ast_utils import parent_nodes
from .typed_receiver_graph import (
    builtin_contract_accepts,
    declared_builtin_type,
    declared_parameter_annotation,
    function_binding_writes,
)
from .python_import_resolution import python_module_name


def source_function_signature(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> inspect.Signature:
    """从源码函数声明构造共享绑定签名，不执行默认值或注解。

    Args:
        node: 已解析源码中的普通或异步函数声明。

    Returns:
        保留参数种类、原始注解与默认表达式 AST 的签名；不求值默认表达式。
        省略实参和显式 None 始终可区分，源码规则与 witness 共用同一绑定合同。
    """
    args = node.args
    positional = (*args.posonlyargs, *args.args)
    default_start = len(positional) - len(args.defaults)
    params = [
        inspect.Parameter(
            arg.arg,
            (
                inspect.Parameter.POSITIONAL_ONLY
                if index < len(args.posonlyargs)
                else inspect.Parameter.POSITIONAL_OR_KEYWORD
            ),
            default=(
                args.defaults[index - default_start]
                if index >= default_start
                else inspect.Parameter.empty
            ),
            annotation=arg.annotation
            if arg.annotation is not None
            else inspect.Parameter.empty,
        )
        for index, arg in enumerate(positional)
    ]
    if args.vararg:
        params.append(
            inspect.Parameter(
                args.vararg.arg,
                inspect.Parameter.VAR_POSITIONAL,
                annotation=args.vararg.annotation
                if args.vararg.annotation is not None
                else inspect.Parameter.empty,
            )
        )
    params.extend(
        inspect.Parameter(
            arg.arg,
            inspect.Parameter.KEYWORD_ONLY,
            default=(default if default is not None else inspect.Parameter.empty),
            annotation=arg.annotation
            if arg.annotation is not None
            else inspect.Parameter.empty,
        )
        for arg, default in zip(args.kwonlyargs, args.kw_defaults)
    )
    if args.kwarg:
        params.append(
            inspect.Parameter(
                args.kwarg.arg,
                inspect.Parameter.VAR_KEYWORD,
                annotation=args.kwarg.annotation
                if args.kwarg.annotation is not None
                else inspect.Parameter.empty,
            )
        )
    return inspect.Signature(params)


def join_none_domains(domains: list[str]) -> str:
    """合并调用观察到的值域，并保留不确定性。
    Args:
        domains: 各个调用点推导出的值域名称。

    Returns:
        全部相同时返回该值域；包含 UNKNOWN 时返回 UNKNOWN；
        其余混合情况返回 MAYBE。
    """
    values = set(domains)
    if not values or "UNKNOWN" in values:
        return "UNKNOWN"
    if len(values) == 1:
        return values.pop()
    return "MAYBE"


def none_identity_test(test: ast.expr) -> tuple[ast.Name, bool] | None:
    """识别单个名称与 None 之间的 `is` 或 `is not` 比较。
    Args:
        test: 待分析的条件表达式。

    Returns:
        被比较的名称及条件为真时名称是否非空；不符合形式时返回 None。
    """
    if not isinstance(test, ast.Compare) or len(test.ops) != 1:
        return None
    op = test.ops[0]
    if not isinstance(op, (ast.Is, ast.IsNot)):
        return None
    left, right = test.left, test.comparators[0]
    if isinstance(left, ast.Constant) and left.value is None:
        left, right = right, left
    if (
        isinstance(left, ast.Name)
        and isinstance(right, ast.Constant)
        and right.value is None
    ):
        return left, isinstance(op, ast.IsNot)
    return None


def _formal_guard_domain(
    expression: ast.Name,
    tree: ast.Module,
    parents: dict[ast.AST, ast.AST] | None = None,
) -> str:
    """消费词法写入事实和祖先真/假分支；不猜重绑定或跨过程来源。"""
    parents = parent_nodes(tree) if parents is None else parents
    current = expression
    guards = []
    while current in parents:
        parent = parents[current]
        if isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if expression.id not in {
                arg.arg
                for arg in (
                    *parent.args.posonlyargs,
                    *parent.args.args,
                    *parent.args.kwonlyargs,
                )
            }:
                return "UNKNOWN"
            if function_binding_writes(parent)[expression.id]:
                return "UNKNOWN"
            # 动态名字空间操作可能改变实际值；保留开放边界。
            if any(
                isinstance(part, ast.Name)
                and isinstance(part.ctx, ast.Load)
                and part.id in {"locals", "globals", "vars", "eval", "exec"}
                for part in ast.walk(parent)
            ):
                return "UNKNOWN"
            return guards[0] if guards and len(set(guards)) == 1 else "UNKNOWN"
        if isinstance(
            parent,
            (
                ast.ClassDef,
                ast.Lambda,
                ast.ListComp,
                ast.SetComp,
                ast.DictComp,
                ast.GeneratorExp,
            ),
        ):
            return "UNKNOWN"
        if isinstance(parent, ast.If):
            test = none_identity_test(parent.test)
            if test is not None and test[0].id == expression.id:
                if current in parent.body:
                    guards.append("NON_NONE" if test[1] else "NONE")
                elif current in parent.orelse:
                    guards.append("NONE" if test[1] else "NON_NONE")
        current = parent
    return "UNKNOWN"


def source_value_domain(
    expression: ast.expr,
    tree: ast.Module | None = None,
    *,
    resolve: Callable[[ast.expr], str] | None = None,
    parents: dict[ast.AST, ast.AST] | None = None,
) -> str:
    """投影正常求值后的字面量、已认证内置转换、条件值及受限局部 guard。"""
    if isinstance(expression, ast.Constant):
        return "NONE" if expression.value is None else "NON_NONE"
    if isinstance(expression, (ast.List, ast.Tuple, ast.Dict, ast.Set, ast.JoinedStr)):
        return "NON_NONE"
    if isinstance(expression, ast.IfExp):
        return join_none_domains(
            [
                source_value_domain(
                    expression.body, tree, resolve=resolve, parents=parents
                ),
                source_value_domain(
                    expression.orelse, tree, resolve=resolve, parents=parents
                ),
            ]
        )
    if tree is not None:
        if (
            isinstance(expression, ast.Call)
            and declared_builtin_type(tree, expression.func) is not None
        ):
            return "NON_NONE"
        if isinstance(expression, ast.Name):
            guarded = _formal_guard_domain(expression, tree, parents)
            if guarded != "UNKNOWN":
                return guarded
    return resolve(expression) if resolve is not None else "UNKNOWN"


def source_parameter_bindings(
    declaration: ast.FunctionDef | ast.AsyncFunctionDef,
    call: ast.Call,
    source: str,
    tree: ast.Module | None = None,
    *,
    resolve: Callable[[ast.expr], str] | None = None,
    parents: dict[ast.AST, ast.AST] | None = None,
) -> dict[str, object]:
    """投影原参数绑定器的实际供参及字面量值域；动态表达式保留 UNKNOWN。

    Args:
        declaration: 已由调用身份 owner 确认的函数声明。
        call: 同一源码快照内的实际调用；本函数不选择或猜测调用目标。
        source: 调用所在文件的原始源码，用于保留实参文本。
        tree: 同源模块 AST，用于已认证的转换及局部 guard。

    Returns:
        逐形参的 explicit/default/empty_variadic 绑定；动态展开或非法调用
        保留 UNKNOWN/CONFLICT，显式 None 仍属于 explicit。
    """
    signature = source_function_signature(declaration)
    if any(isinstance(arg, ast.Starred) for arg in call.args) or any(
        keyword.arg is None for keyword in call.keywords
    ):
        return {
            "status": "UNKNOWN",
            "reason": "dynamic_argument_expansion",
            "parameters": [],
        }
    names = [keyword.arg for keyword in call.keywords]
    if len(names) != len(set(names)):
        return {"status": "CONFLICT", "reason": "duplicate_keyword", "parameters": []}
    try:
        bound = signature.bind(
            *call.args, **{keyword.arg: keyword.value for keyword in call.keywords}
        )
    except TypeError as error:
        return {"status": "CONFLICT", "reason": str(error), "parameters": []}
    positions = {argument: index for index, argument in enumerate(call.args)}
    keywords = {keyword.value: keyword.arg for keyword in call.keywords}
    rows = []
    for name, formal in signature.parameters.items():
        supplied = name in bound.arguments
        value = bound.arguments.get(name)
        if formal.kind is inspect.Parameter.VAR_POSITIONAL:
            actuals = tuple(value or ())
        elif formal.kind is inspect.Parameter.VAR_KEYWORD:
            actuals = tuple((value or {}).values())
        else:
            actuals = (value,) if supplied else ()
        default = formal.default if isinstance(formal.default, ast.expr) else None
        rows.append(
            {
                "parameter": name,
                "parameter_kind": formal.kind.name.lower(),
                "binding": "explicit"
                if supplied
                else ("default" if default is not None else "empty_variadic"),
                "actuals": [
                    {
                        "source": ast.get_source_segment(source, actual),
                        "span": python_source_span(actual),
                        "position": positions.get(actual),
                        "keyword": keywords.get(actual),
                        "literal_none": isinstance(actual, ast.Constant)
                        and actual.value is None,
                        "value_domain": source_value_domain(
                            actual, tree, resolve=resolve, parents=parents
                        ),
                    }
                    for actual in actuals
                ],
                "default": (
                    {
                        "source": ast.unparse(default),
                        "span": python_source_span(default),
                        "value_domain": source_value_domain(default),
                    }
                    if default is not None
                    else None
                ),
            }
        )
    return {"status": "COMPLETE", "reason": "", "parameters": rows}


def _actual_builtin_type(expression: ast.expr, tree: ast.Module) -> str | None:
    """只读取字面量、明确构造及仍有效的形参声明，不推测动态值。"""
    if isinstance(expression, ast.Constant):
        return (
            type(expression.value).__name__
            if type(expression.value)
            in {
                str,
                bytes,
                int,
                float,
                complex,
                bool,
                type(None),
            }
            else None
        )
    literals = {
        ast.List: "list",
        ast.Tuple: "tuple",
        ast.Dict: "dict",
        ast.Set: "set",
        ast.JoinedStr: "str",
    }
    if type(expression) in literals:
        return literals[type(expression)]
    if isinstance(expression, ast.UnaryOp) and isinstance(
        expression.op, (ast.UAdd, ast.USub)
    ):
        operand = _actual_builtin_type(expression.operand, tree)
        return (
            "int"
            if operand == "bool"
            else operand
            if operand in {"int", "float", "complex"}
            else None
        )
    if isinstance(expression, ast.Call):
        return declared_builtin_type(tree, expression.func)
    if not isinstance(expression, ast.Name):
        return None
    parents = parent_nodes(tree)
    owner: ast.AST | None = expression
    while owner is not None and not isinstance(
        owner, (ast.FunctionDef, ast.AsyncFunctionDef)
    ):
        if isinstance(owner, ast.Lambda):
            return None
        owner = parents.get(owner)
    if owner is None:
        return None
    annotation = declared_parameter_annotation(owner, expression, parents)
    return declared_builtin_type(tree, annotation) if annotation is not None else None


def python_source_span(expression: ast.AST) -> dict[str, int]:
    """投影 Python 源码节点的位置，供调用证据生成与核验共同使用。

    Args:
        expression: 具有源码起止位置的已解析 Python AST 节点。

    Returns:
        一基行号和 UTF-8 字节列坐标，结束位置不包含在节点范围内。
    """
    return {
        "line": expression.lineno,
        "column": expression.col_offset + 1,
        "end_line": expression.end_lineno,
        "end_column": expression.end_col_offset + 1,
    }


def _argument_type_findings(
    snapshot: RepositoryAnalysisSnapshot,
    path: str,
    call: ast.Call,
    target: str,
    declaration_path: str,
    declaration: ast.FunctionDef | ast.AsyncFunctionDef,
    bound: inspect.BoundArguments,
) -> list[Finding]:
    """使用既有参数绑定，把明确内置类型违约定位到调用方实际表达式。"""
    unit, callee = snapshot.units[path], snapshot.units[declaration_path]
    findings: list[Finding] = []
    for name, value in bound.arguments.items():
        parameter = bound.signature.parameters[name]
        annotation = parameter.annotation
        if not isinstance(annotation, ast.expr):
            continue
        formal = declared_builtin_type(callee.tree, annotation)
        if formal is None:
            continue
        actuals = (
            value
            if parameter.kind == inspect.Parameter.VAR_POSITIONAL
            else (
                tuple(value.values())
                if parameter.kind == inspect.Parameter.VAR_KEYWORD
                else (value,)
            )
        )
        for actual in actuals:
            inferred = _actual_builtin_type(actual, unit.tree)
            if inferred is None or builtin_contract_accepts(inferred, formal):
                continue
            findings.append(
                Finding(
                    code="QG209",
                    severity="warning",
                    confidence="medium",
                    path=path,
                    line=actual.lineno,
                    column=actual.col_offset + 1,
                    symbol=target,
                    message=f"调用实参的 `{inferred}` 类型与形参 `{name}: {ast.unparse(annotation)}` 声明合同不相容。",
                    suggestion="核对调用方提供的值与正式形参类型；按真实业务合同同步修正生产方和调用方。",
                    evidence={
                        "kind": "UNIQUE_SOURCE_CALL",
                        "capability": "SOURCE_UNIQUE_MODULE_DECLARATION_OPEN_RUNTIME",
                        "dispatch": "OPEN_WORLD",
                        "conflict_kind": "argument_type",
                        "caller_sha256": hashlib.sha256(
                            unit.source.encode()
                        ).hexdigest(),
                        "callee_sha256": hashlib.sha256(
                            callee.source.encode()
                        ).hexdigest(),
                        "callee_path": declaration_path,
                        "parameter": name,
                        "actual_type": inferred,
                        "formal_type": formal,
                        "annotation": ast.unparse(annotation),
                        "actual_span": python_source_span(actual),
                        "call_span": python_source_span(call),
                        "declaration_span": python_source_span(annotation),
                    },
                    source="source-bound-call-contract",
                )
            )
    return findings


def _module_call_facts(
    tree: ast.Module,
) -> tuple[frozenset[str], bool, tuple[ast.Call, ...]]:
    """Collect lexical rebinding, wildcard imports and calls in one AST walk."""
    unsafe: set[str] = set()
    wildcard_import = False
    dynamic_global = False
    calls: list[ast.Call] = []
    top_level = set(tree.body)
    for part in ast.walk(tree):
        if isinstance(part, ast.Name) and isinstance(part.ctx, (ast.Store, ast.Del)):
            unsafe.add(part.id)
            continue
        if isinstance(part, ast.arg):
            unsafe.add(part.arg)
            continue
        if isinstance(part, (ast.Import, ast.ImportFrom)):
            wildcard_import = wildcard_import or (
                isinstance(part, ast.ImportFrom)
                and any(alias.name == "*" for alias in part.names)
            )
            if part not in top_level:
                if isinstance(part, ast.Import):
                    unsafe.update(
                        alias.asname or alias.name.split(".")[0] for alias in part.names
                    )
                else:
                    unsafe.update(alias.asname or alias.name for alias in part.names)
            continue
        if isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if part not in top_level:
                unsafe.add(part.name)
            continue
        if isinstance(part, (ast.Global, ast.Nonlocal)):
            unsafe.update(part.names)
            continue
        if isinstance(part, ast.Call):
            calls.append(part)
            dynamic_global = dynamic_global or (
                isinstance(part.func, ast.Name)
                and part.func.id in {"exec", "eval", "globals", "locals"}
            )
    if dynamic_global:
        unsafe.add("*")
    return frozenset(unsafe), wildcard_import, tuple(calls)


class SourceBoundCallRule(CoreQualityRule[RepositoryAnalysisSnapshot]):
    """Recognize QG209 source-certified invalid direct argument bindings.

    Only uniquely resolved module-level functions and statically bound calls
    qualify; ambiguous imports, shadowing and dynamic invocation remain open.
    """

    code = "QG209"

    def evaluate(
        self,
        snapshot: RepositoryAnalysisSnapshot,
        selected_paths: set[str] | frozenset[str] | None = None,
    ) -> list[Finding]:
        """Bind unambiguous local signatures; report only concrete argument conflicts.

        The result is a review-level source witness, not proof of runtime closure.

        Args:
            snapshot: Frozen parsed source and module units used to reconstruct lexical obligations.
            selected_paths: Optional repository-relative paths to evaluate; None scans every parsed unit.

        Returns:
            Source-certified invalid direct calls; dynamic dispatch remains open-world."""
        declarations: dict[str, tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]] = {}
        counts: Counter[str] = Counter()
        for path in snapshot.paths:
            tree = snapshot.units[path].tree
            if tree is None:
                continue
            module = python_module_name(path)
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    name = f"{module}.{node.name}".lstrip(".")
                    counts[name] += 1
                    if not node.decorator_list:
                        declarations[name] = (path, node)

        # Eliminate module-name collisions and decorated/overloaded declarations.
        module_counts = Counter(python_module_name(path) for path in snapshot.paths)
        declarations = {
            symbol: value
            for symbol, value in declarations.items()
            if counts[symbol] == 1 and module_counts[python_module_name(value[0])] == 1
        }
        results: list[Finding] = []
        signatures = {
            symbol: source_function_signature(node)
            for symbol, (_path, node) in declarations.items()
        }
        for path in snapshot.paths:
            if selected_paths is not None and path not in selected_paths:
                continue
            unit = snapshot.units[path]
            tree = unit.tree
            if tree is None:
                continue
            unsafe, wildcard_import, calls = _module_call_facts(tree)
            if "*" in unsafe or wildcard_import:
                continue
            module = python_module_name(path)
            imports: dict[str, set[str]] = {}
            module_aliases: dict[str, set[str]] = {}
            for statement in tree.body:
                if isinstance(statement, ast.ImportFrom) and statement.level == 0:
                    for alias in statement.names:
                        if alias.name == "*":
                            continue
                        binding = alias.asname or alias.name
                        imports.setdefault(binding, set()).add(
                            f"{statement.module}.{alias.name}"
                        )
                elif isinstance(statement, ast.Import):
                    for alias in statement.names:
                        if alias.asname:
                            binding = alias.asname
                            target = alias.name
                        else:
                            binding = alias.name.split(".")[0]
                            target = binding
                        module_aliases.setdefault(binding, set()).add(target)
            import_counts: Counter[str] = Counter()
            for statement in tree.body:
                if isinstance(statement, (ast.ImportFrom, ast.Import)):
                    import_counts.update(
                        alias.asname
                        or (
                            alias.name.split(".")[0]
                            if isinstance(statement, ast.Import)
                            else alias.name
                        )
                        for alias in statement.names
                    )
            for call in calls:
                if any(isinstance(arg, ast.Starred) for arg in call.args) or any(
                    kw.arg is None for kw in call.keywords
                ):
                    continue
                target: str | None = None
                binding: str
                if isinstance(call.func, ast.Name):
                    binding = call.func.id
                    if binding in unsafe or import_counts[binding] > 1:
                        continue
                    local = f"{module}.{binding}".lstrip(".")
                    if local in declarations and import_counts[binding]:
                        # The module also imports this name: runtime order is
                        # not a uniquely authored declaration binding.
                        continue
                    candidates = set(imports.get(binding, ()))
                    if local in declarations:
                        candidates.add(local)
                    if len(candidates) == 1:
                        target = next(iter(candidates))
                elif isinstance(call.func, ast.Attribute) and isinstance(
                    call.func.value, ast.Name
                ):
                    binding = call.func.value.id
                    if (
                        binding in unsafe
                        or import_counts[binding] != 1
                        or len(module_aliases.get(binding, ())) != 1
                    ):
                        continue
                    imported_module = next(iter(module_aliases[binding]))
                    target = f"{imported_module}.{call.func.attr}"
                if target not in declarations:
                    continue
                declaration_path, declaration = declarations[target]
                # A second assignment or module import of the same global binding
                # makes runtime target selection ambiguous even if syntax matches.
                if (
                    isinstance(call.func, ast.Name)
                    and len(imports.get(call.func.id, ())) > 1
                ):
                    continue
                try:
                    bound = signatures[target].bind(
                        *call.args,
                        **{keyword.arg: keyword.value for keyword in call.keywords},
                    )
                except TypeError as error:
                    results.append(
                        Finding(
                            code="QG209",
                            severity="warning",
                            confidence="medium",
                            path=path,
                            line=call.lineno,
                            column=call.col_offset + 1,
                            symbol=target,
                            message="仓库内唯一源码函数声明与调用实参不匹配；运行时重绑定仍开放。",
                            suggestion="核对真实入口与调用契约；本规则不证明动态派发封闭。",
                            evidence={
                                "kind": "UNIQUE_SOURCE_CALL",
                                "capability": "SOURCE_UNIQUE_MODULE_DECLARATION_OPEN_RUNTIME",
                                "dispatch": "OPEN_WORLD",
                                "caller_sha256": hashlib.sha256(
                                    unit.source.encode()
                                ).hexdigest(),
                                "callee_sha256": hashlib.sha256(
                                    snapshot.units[declaration_path].source.encode()
                                ).hexdigest(),
                                "callee_path": declaration_path,
                                "signature_conflict": str(error),
                            },
                            source="source-bound-call-contract",
                        )
                    )
                else:
                    results.extend(
                        _argument_type_findings(
                            snapshot,
                            path,
                            call,
                            target,
                            declaration_path,
                            declaration,
                            bound,
                        )
                    )
        return list(sorted(results, key=lambda row: (row.path, row.line, row.column)))


def source_bound_call_findings(
    snapshot: RepositoryAnalysisSnapshot,
    selected_paths: set[str] | frozenset[str] | None = None,
) -> tuple[Finding, ...]:
    """Check source-bound calls against uniquely resolved function signatures.

    Args:
        snapshot: Canonical parsed module source and import graph input;
            no second source scan or runtime invocation is performed.
        selected_paths: Optional repository-relative paths to evaluate; None scans every parsed unit.

    Returns:
        Stable ordered QG209 conditional Findings for direct calls with
        deterministically incompatible positional or keyword arguments.
    """
    partitions = RelationPartitions(snapshot, "source-call")
    partitions.read_call_imports(snapshot)
    partitions.load()
    paths = [
        path
        for path in snapshot.paths
        if selected_paths is None or path in selected_paths
    ]
    refresh = {
        path
        for path in paths
        if path not in partitions.answers.get(partitions.owners[path], {})
    }
    if refresh:
        fresh = SourceBoundCallRule().evaluate(snapshot, refresh)
        for path in refresh:
            partitions.answers.setdefault(partitions.owners[path], {})[path] = []
        for finding in fresh:
            partitions.answers[partitions.owners[finding.path]][finding.path].append(
                asdict(finding)
            )
        partitions.save()
    return tuple(
        Finding(**data)
        for path in paths
        for data in partitions.answers[partitions.owners[path]][path]
    )
