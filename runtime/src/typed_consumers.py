"""Source-bound TypedDict consumer observations on the shared topology.

The implementation records structural operations and syntactic guards.  It does
not infer that an arbitrary call, developer name, or type annotation certifies
runtime values, nor does it supply a global MUST/dominance verdict.
"""

from __future__ import annotations

import ast
import hashlib
from dataclasses import astuple, dataclass, replace
from collections import defaultdict
from pathlib import Path

from .typed_guard_flow import presence_witnesses
from .analysis_snapshot import RepositoryAnalysisSnapshot
from .local_material import source_fact_partitions
from .python_import_resolution import python_module_name, resolve_local_import_symbol
from .topology_facts import (
    RepositoryTopology,
    TypedConsumerFact,
    TypedSchemaFieldFact,
    UsageKind,
)
from .model import Finding
from .ast_utils import parent_nodes


def _relative_module(path: str, stmt: ast.ImportFrom) -> str | None:
    """Resolve import syntax within repository package boundaries."""
    if not stmt.level:
        return stmt.module or ""
    module = python_module_name(path)
    package = (
        module
        if path.endswith("/__init__.py") or path == "__init__.py"
        else module.rpartition(".")[0]
    )
    parts = [part for part in package.split(".") if part]
    if stmt.level - 1 > len(parts):
        return None
    return ".".join(
        parts[: len(parts) - (stmt.level - 1)] + ([stmt.module] if stmt.module else [])
    )


def rebound_module_names(tree: ast.Module) -> set[str]:
    """Identify names that cannot keep their original module binding.

    Args:
        tree: Parsed module whose authored bindings are being inspected.

    Returns:
        Names whose module-scope binding may be reassigned or ambiguous.
    """

    class Bindings(ast.NodeVisitor):
        """Collect imported and assigned names at module lexical scope, without entering nested definitions.

        All observations remain local to the parsed source; runtime execution is not inferred.
        """

        def __init__(self) -> None:
            """Create independent imported-name and assigned-name collections.

            Returns:
                None; updates the collector state or intentionally skips this lexical scope.
            """
            self.imported: set[str] = set()
            self.assigned: set[str] = set()

        def visit_Import(self, node: ast.Import) -> None:
            """Record the locally bound names from direct import statements.

            Args:
                node: Authored ast.Import under examination; no user code is executed.

            Returns:
                None; updates the collector state or intentionally skips this lexical scope.
            """
            for item in node.names:
                self.imported.add(item.asname or item.name.split(".", 1)[0])

        def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
            """Record local bindings introduced by from-import declarations.

            Args:
                node: Authored ast.ImportFrom under examination; no user code is executed.

            Returns:
                None; updates the collector state or intentionally skips this lexical scope.
            """
            for item in node.names:
                self.imported.add(item.asname or item.name)

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            """Treat a function definition as one assignment to its name, not its body.

            Args:
                node: Authored ast.FunctionDef under examination; no user code is executed.

            Returns:
                None; updates the collector state or intentionally skips this lexical scope.
            """
            self.assigned.add(node.name)

        visit_AsyncFunctionDef = visit_FunctionDef
        visit_ClassDef = visit_FunctionDef

        def visit_Lambda(self, node: ast.Lambda) -> None:
            """Do not treat bindings inside lambda expressions as module bindings.

            Args:
                node: Authored ast.Lambda under examination; no user code is executed.

            Returns:
                None; updates the collector state or intentionally skips this lexical scope.
            """
            return

        def visit_Name(self, node: ast.Name) -> None:
            """Record assignment or deletion targets for module-bound name conflict checks.

            Args:
                node: Authored ast.Name under examination; no user code is executed.

            Returns:
                None; updates the collector state or intentionally skips this lexical scope.
            """
            if isinstance(node.ctx, (ast.Store, ast.Del)):
                self.assigned.add(node.id)

    collector = Bindings()
    for stmt in tree.body:
        collector.visit(stmt)
    return collector.imported & collector.assigned


def _imports(path: str, tree: ast.Module, redefined: set[str]) -> dict[str, str]:
    """Use only unambiguous top-level authored import bindings."""
    imports: dict[str, str] = {}
    all_bindings: set[str] = set()
    duplicates: set[str] = set()
    for stmt in tree.body:
        if isinstance(stmt, (ast.ImportFrom, ast.Import)):
            module = (
                _relative_module(path, stmt)
                if isinstance(stmt, ast.ImportFrom)
                else None
            )
            for item in stmt.names:
                alias = item.asname or item.name.split(".", 1)[0]
                if alias in all_bindings:
                    duplicates.add(alias)
                all_bindings.add(alias)
                if (
                    isinstance(stmt, ast.ImportFrom)
                    and module is not None
                    and item.name != "*"
                ):
                    imports[alias] = f"{module}.{item.name}".strip(".")
    return {
        a: target for a, target in imports.items() if a not in duplicates | redefined
    }


def _keys(node: ast.AST, parameters: set[str]) -> tuple[str, str] | None:
    """Match a literal-string indexed read whose receiver is a declared parameter; ignore other expressions."""
    if (
        isinstance(node, ast.Subscript)
        and isinstance(node.value, ast.Name)
        and node.value.id in parameters
        and isinstance(node.slice, ast.Constant)
        and isinstance(node.slice.value, str)
    ):
        return node.value.id, node.slice.value
    return None


def _membership(test: ast.expr, parameters: set[str]) -> tuple[str, str, bool] | None:
    """Extract the polarity and literal key of an authored membership test on a parameter."""
    if (
        isinstance(test, ast.Compare)
        and len(test.ops) == 1
        and isinstance(test.ops[0], (ast.In, ast.NotIn))
        and len(test.comparators) == 1
        and isinstance(test.comparators[0], ast.Name)
        and test.comparators[0].id in parameters
        and isinstance(test.left, ast.Constant)
        and isinstance(test.left.value, str)
    ):
        return test.comparators[0].id, test.left.value, isinstance(test.ops[0], ast.In)
    return None


class _DirectReads(ast.NodeVisitor):
    """Find direct indexing reads without descending into nested lexical scopes."""

    def __init__(self, parameters: set[str]) -> None:
        """Initialize the exact parameter set and source-located direct-read observations.

        Args:
            parameters: Lexically bound parameter names allowed as receiver identities.

        Returns:
            None; updates the collector state or intentionally skips this lexical scope.
        """
        self.parameters = parameters
        self.rows: list[tuple[str, str, int, int, str]] = []

    def visit_Subscript(self, node: ast.Subscript) -> None:
        """Record parameter key reads in load context, then visit their child expressions.

        Args:
            node: Authored ast.Subscript under examination; no user code is executed.

        Returns:
            None; updates the collector state or intentionally skips this lexical scope.
        """
        match = _keys(node, self.parameters)
        if match is not None and isinstance(node.ctx, ast.Load):
            self.rows.append(
                (
                    match[0],
                    match[1],
                    node.lineno,
                    node.col_offset,
                    "DIRECT_SUBSCRIPT_READ",
                )
            )
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        """Record direct literal-key mapping access in the current function.

        Args:
            node: Call expression considered for a schema-bound mapping read.

        Returns:
            None; visit appends read records to the visitor state.
        """
        if (
            isinstance(node.func, ast.Attribute)
            and node.func.attr == "get"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id in self.parameters
            and len(node.args) in {1, 2}
            and not node.keywords
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            self.rows.append(
                (
                    node.func.value.id,
                    node.args[0].value,
                    node.lineno,
                    node.col_offset,
                    "GET_DEFAULT" if len(node.args) == 2 else "GET_NO_DEFAULT",
                )
            )
        self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        """Stop descent at nested functions to preserve the immediate lexical owner.

        Args:
            node: Authored ast.FunctionDef under examination; no user code is executed.

        Returns:
            None; updates the collector state or intentionally skips this lexical scope.
        """
        return

    visit_AsyncFunctionDef = visit_FunctionDef
    visit_Lambda = visit_FunctionDef
    visit_ClassDef = visit_FunctionDef


def candidate_reads(
    node: ast.AST, parameters: set[str]
) -> list[tuple[str, str, int, int, str]]:
    """收集当前词法所有者内针对指定形参的直接字面量键读取。

    Args:
        node: 已解析的语法节点；收集器不进入其内部嵌套函数或类。
        parameters: 可以成为键读取接收者的形参名称集合。

    Returns:
        形参名、键名、行号、列号和读取形式组成的候选记录；候选本身不证明
        值流、分支必达或 Schema 字段存在。
    """
    visitor = _DirectReads(parameters)
    visitor.visit(node)
    return visitor.rows


def _literal_guard(stmt: ast.If, params: set[str]) -> tuple[str, str, str] | None:
    """Return an observed membership or exact-builtin type guard, not MUST proof."""
    member = _membership(stmt.test, params)
    if member is not None:
        return (
            member[0],
            member[1],
            "KEY_PRESENT_BRANCH" if member[2] else "KEY_ABSENT_BRANCH",
        )

    return None


def _guard_observations(
    declaration: ast.FunctionDef | ast.AsyncFunctionDef, params: set[str]
) -> tuple[tuple[str, str, str, int], ...]:
    """Collect matching syntactic guards without treating them as dominance proof."""
    rows: list[tuple[str, str, str, int]] = []

    class GuardVisitor(ast.NodeVisitor):
        def visit_If(self, node: ast.If) -> None:
            guard = _literal_guard(node, params)
            if guard is not None:
                rows.append((*guard, node.lineno))
            self.generic_visit(node)

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            return

        visit_AsyncFunctionDef = visit_FunctionDef
        visit_ClassDef = visit_FunctionDef
        visit_Lambda = visit_FunctionDef

    visitor = GuardVisitor()
    for statement in declaration.body:
        visitor.visit(statement)
    return tuple(sorted(rows, key=lambda row: (row[3], row[0], row[1], row[2])))


@dataclass(frozen=True, slots=True)
class TypedConsumerBindingFact:
    """A schema-bound function parameter, independent of whether a field is read."""

    schema_symbol_id: str
    consumer_symbol_id: str
    path: Path
    line: int
    column: int
    source_sha256: str
    receiver: str
    declared_type: str


def typed_consumer_bindings(
    snapshot: RepositoryAnalysisSnapshot,
    topology: RepositoryTopology,
    *,
    native_bindings: dict[tuple[str, str, str], NativeSchemaBinding] | None = None,
) -> tuple[TypedConsumerBindingFact, ...]:
    """提取 TypedDict 形参声明，不推断函数体内的值身份连续性。

    Args:
        snapshot: 包含源码和 AST 的不可变快照。
        topology: 已绑定源码符号与 TypedDict 字段合同。
        native_bindings: 若提供，仅提取由原生引用认证的形参。

    Returns:
        带精确源码位置的形参声明；函数体内的重绑定不撤销调用时的交付边界。
    """
    fields = {fact.schema_symbol_id for fact in topology.typed_schema_fields}
    functions = {
        (symbol.path.as_posix(), symbol.line): symbol
        for symbol in topology.symbols
        if symbol.language == "python"
        and symbol.kind in {"function", "method"}
        and not symbol.foreign
    }
    imported_by_module: dict[str, dict[str, str]] = {}
    trees: dict[str, ast.Module] = {}
    native_paths = (
        {path for path, _, receiver in native_bindings if receiver}
        if native_bindings is not None
        else None
    )
    for path in snapshot.paths:
        if native_paths is not None and path not in native_paths:
            continue
        unit = snapshot.units[path]
        if unit.tree is None:
            continue
        trees[path] = unit.tree
        if native_bindings is None:
            imported_by_module[python_module_name(path)] = _imports(
                path, unit.tree, rebound_module_names(unit.tree)
            )
    rows: set[TypedConsumerBindingFact] = set()
    for path, tree in trees.items():
        schema_for_alias: dict[str, str] = {}
        if native_bindings is None:
            module = python_module_name(path)
            for alias, target in imported_by_module[module].items():
                resolved = resolve_local_import_symbol(
                    target, imported_by_module, fields
                )
                if resolved is not None:
                    schema_for_alias[alias] = resolved
            for schema_id in fields:
                if schema_id.rpartition(".")[0] == module:
                    schema_for_alias[schema_id.rpartition(".")[2]] = schema_id
        digest = hashlib.sha256(snapshot.units[path].source.encode()).hexdigest()
        declarations: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
        for statement in tree.body:
            if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
                declarations.append(statement)
            elif isinstance(statement, ast.ClassDef):
                declarations.extend(
                    child
                    for child in statement.body
                    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                )
        for declaration in declarations:
            symbol = functions.get((path, declaration.lineno))
            if symbol is None or declaration.decorator_list:
                continue
            for argument in (
                *declaration.args.posonlyargs,
                *declaration.args.args,
                *declaration.args.kwonlyargs,
            ):
                if native_bindings is not None:
                    binding = native_bindings.get(
                        (path, symbol.symbol_id, argument.arg)
                    )
                    schema_id = (
                        binding.schema_symbol_id if binding is not None else None
                    )
                else:
                    annotation = argument.annotation
                    schema_id = (
                        schema_for_alias.get(annotation.id)
                        if isinstance(annotation, ast.Name)
                        else None
                    )
                if schema_id is None:
                    continue
                # 声明身份与后续字段读取分离；重绑定不撤销调用时的交付边界。
                rows.add(
                    TypedConsumerBindingFact(
                        schema_symbol_id=schema_id,
                        consumer_symbol_id=symbol.symbol_id,
                        path=Path(path),
                        line=argument.lineno,
                        column=argument.col_offset,
                        source_sha256=digest,
                        receiver=argument.arg,
                        declared_type=ast.unparse(argument.annotation),
                    )
                )
    return tuple(
        sorted(
            rows,
            key=lambda row: (
                row.path.as_posix(),
                row.line,
                row.column,
                row.schema_symbol_id,
                row.consumer_symbol_id,
            ),
        )
    )


@dataclass(frozen=True, slots=True)
class NativeSchemaBinding:
    """A native certified reference to the authored schema declaration."""

    schema_symbol_id: str
    declaration_id: str
    consumer_declaration_id: str
    snapshot_sha256: str
    provider_run_sha256: str
    start_byte: int
    end_byte: int


def _evaluate_typed_consumer_facts(
    snapshot: RepositoryAnalysisSnapshot,
    topology: RepositoryTopology,
    bindings: tuple[TypedConsumerBindingFact, ...],
    selected_paths: set[str],
    *,
    include_guard_observations: bool = True,
) -> tuple[TypedConsumerFact, ...]:
    """Bind literal-key reads to authored TypedDict fields without assuming runtime dominance.

    Args:
        snapshot: Immutable parsed source and its paths.
        topology: Existing symbol identities and authenticated schema field facts.
    include_guard_observations: Whether to run the legacy Python guard/read
        observation pass. Native Graph contract input sets this to ``False``;
        Bifrost owns Guard and dominance proof.
        bindings: Selected schema-bound formal parameters from the shared domain projection.

    Returns:
        Source-bound consumer facts including optional syntactic guard observations.
    """
    fields: dict[str, dict[str, TypedSchemaFieldFact]] = {}
    for fact in topology.typed_schema_fields:
        fields.setdefault(fact.schema_symbol_id, {})[fact.field] = fact
    functions = {
        (s.path.as_posix(), s.line): s
        for s in topology.symbols
        if s.language == "python" and s.kind in {"function", "method"} and not s.foreign
    }
    parameters_by_function: dict[tuple[str, str], dict[str, str]] = {}
    for binding in bindings:
        parameters_by_function.setdefault(
            (binding.path.as_posix(), binding.consumer_symbol_id), {}
        )[binding.receiver] = binding.schema_symbol_id
    rows: set[TypedConsumerFact] = set()
    for path in snapshot.paths:
        if path not in selected_paths:
            continue
        unit = snapshot.units[path]
        tree = unit.tree
        if tree is None:
            continue
        digest = hashlib.sha256(unit.source.encode()).hexdigest()
        declaration_nodes: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
        for stmt in tree.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                declaration_nodes.append(stmt)
            elif isinstance(stmt, ast.ClassDef):
                declaration_nodes.extend(
                    x
                    for x in stmt.body
                    if isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef))
                )
        for declaration in declaration_nodes:
            symbol = functions.get((path, declaration.lineno))
            if symbol is None or declaration.decorator_list:
                continue
            params = parameters_by_function.get((path, symbol.symbol_id), {}).copy()
            if not params:
                continue
            # Legacy syntax-only findings cannot establish value identity across
            # a reassignment. Native requests instead carry every authored read
            # anchor: the Bifrost value-flow/guard proof decides which reads
            # observe the original delivered value, including reads before kills.
            if include_guard_observations:
                modified = {
                    node.id
                    for body_node in declaration.body
                    for node in ast.walk(body_node)
                    if isinstance(node, ast.Name)
                    and node.id in params
                    and isinstance(node.ctx, (ast.Store, ast.Del))
                }
                for name in modified:
                    params.pop(name, None)
            if not params:
                continue
            names = set(params)
            validated_reads = (
                presence_witnesses(declaration, names)
                if include_guard_observations
                else {}
            )
            guard_observations = (
                _guard_observations(declaration, names)
                if include_guard_observations
                else ()
            )
            for stmt in declaration.body:
                guard = (
                    _literal_guard(stmt, names)
                    if include_guard_observations and isinstance(stmt, ast.If)
                    else None
                )
                # Condition is observed; branch execution / guard dominance is
                # deliberately not inferred from textual order.
                parts: list[tuple[ast.AST, str]] = []
                if not include_guard_observations:
                    # Native Graph decides whether a syntactic read is reachable.
                    parts.append((stmt, "DIRECT_STATEMENT"))
                elif isinstance(stmt, ast.If):
                    parts.append((stmt.test, "IF_TEST"))
                    parts.extend((child, "IF_BRANCH_OPEN") for child in stmt.body)
                    parts.extend((child, "ELSE_BRANCH_OPEN") for child in stmt.orelse)
                elif isinstance(
                    stmt,
                    (ast.Return, ast.Expr, ast.Assign, ast.AnnAssign, ast.AugAssign),
                ):
                    parts.append((stmt, "DIRECT_STATEMENT"))
                for part, context in parts:
                    for name, key, line, column, operation in candidate_reads(
                        part, names
                    ):
                        declaration_fact = fields[params[name]].get(key)
                        if declaration_fact is None:
                            continue
                        correlated = (
                            guard is not None
                            and guard[:2] == (name, key)
                            and context == "IF_BRANCH_OPEN"
                            and guard[2] != "KEY_ABSENT_BRANCH"
                        )
                        matching_guards = tuple(
                            item
                            for item in guard_observations
                            if item[0] == name and item[1] == key
                        )
                        guard_observation = (
                            guard[2]
                            if correlated
                            else "OBSERVED"
                            if matching_guards
                            else "NONE"
                        )
                        guard_line = (
                            stmt.lineno
                            if correlated
                            else matching_guards[0][3]
                            if matching_guards
                            else 0
                        )
                        rows.add(
                            TypedConsumerFact(
                                schema_symbol_id=params[name],
                                consumer_symbol_id=symbol.symbol_id,
                                path=Path(path),
                                line=line,
                                column=column,
                                source_sha256=digest,
                                receiver=name,
                                field=key,
                                required=declaration_fact.required,
                                declared_type=declaration_fact.annotation,
                                observation=operation,
                                guard_observation=guard_observation,
                                guard_line=guard_line,
                                presence_witness_line=(
                                    validated_reads.get((line, column, name, key), 0)
                                    if operation == "DIRECT_SUBSCRIPT_READ"
                                    else 0
                                ),
                            )
                        )
    return tuple(
        sorted(
            rows,
            key=lambda f: (
                f.path.as_posix(),
                f.line,
                f.column,
                f.schema_symbol_id,
                f.consumer_symbol_id,
            ),
        )
    )


def typed_consumer_facts(
    snapshot: RepositoryAnalysisSnapshot,
    topology: RepositoryTopology,
    bindings: tuple[TypedConsumerBindingFact, ...],
    *,
    include_guard_observations: bool = True,
) -> tuple[TypedConsumerFact, ...]:
    """按实际 schema 绑定和消费路径复用守卫与字段读取事实。"""
    fields_by_schema = defaultdict(list)
    for fact in topology.typed_schema_fields:
        fields_by_schema[fact.schema_symbol_id].append(
            tuple(str(v) if isinstance(v, Path) else v for v in astuple(fact))
        )
    inputs = defaultdict(list)
    for binding in bindings:
        path = binding.path.as_posix()
        inputs[path].append(
            (
                "binding",
                *(str(v) if isinstance(v, Path) else v for v in astuple(binding)),
            )
        )
        inputs[path].append(
            ("fields", tuple(fields_by_schema[binding.schema_symbol_id]))
        )
    for path, dependencies in inputs.items():
        dependencies.append(("guards", include_guard_observations))
    for symbol in topology.symbols:
        path = symbol.path.as_posix()
        if (
            path in inputs
            and symbol.language == "python"
            and symbol.kind in {"function", "method"}
            and not symbol.foreign
        ):
            inputs[path].append(("function", symbol.symbol_id, symbol.line))
    return source_fact_partitions(
        snapshot,
        "typed-consumers",
        ("typed_consumers", "typed_guard_flow", "ast_utils"),
        TypedConsumerFact,
        inputs,
        lambda dirty: _evaluate_typed_consumer_facts(
            snapshot,
            topology,
            bindings,
            dirty,
            include_guard_observations=include_guard_observations,
        ),
        lambda f: (
            f.path.as_posix(),
            f.line,
            f.column,
            f.schema_symbol_id,
            f.consumer_symbol_id,
        ),
    )


def typed_required_get_findings(
    topology: RepositoryTopology,
    audited_paths: frozenset[str],
    snapshot: RepositoryAnalysisSnapshot,
    bindings: dict[tuple[str, str, str], NativeSchemaBinding],
):
    """Report fallback reads of proven required TypedDict fields.

    Args:
        topology: Shared repository graph with typed-consumer evidence.
        audited_paths: Paths currently authorized for audit findings.
        snapshot: Source snapshot for certified schema references.
        bindings: Certified native annotation identities from the scanner.

    Returns:
        Findings for verified required-field reads using .get().
    """
    from .model import Finding

    native_consumers = (
        typed_consumer_facts(
            snapshot,
            topology,
            typed_consumer_bindings(snapshot, topology, native_bindings=bindings),
        )
        if bindings
        else ()
    )
    findings = []
    # Prefer the authenticated domain identity when it exists; do not attach
    # a native receipt to a conflicting legacy schema observation. Preserve
    # the existing structural findings when native coverage is unavailable.
    legacy_consumers = (
        record
        for record in topology.typed_consumers
        if (record.path.as_posix(), record.consumer_symbol_id, record.receiver)
        not in bindings
    )
    for record in (*legacy_consumers, *native_consumers):
        if (
            record.path.as_posix() not in audited_paths
            or record.observation not in {"GET_DEFAULT", "GET_NO_DEFAULT"}
            or not record.required
        ):
            continue
        rule = "QG004" if record.observation == "GET_DEFAULT" else "QG003"
        binding = bindings.get(
            (record.path.as_posix(), record.consumer_symbol_id, record.receiver)
        )
        native_evidence = (
            {
                "native_schema_reference": {
                    "declaration_id": binding.declaration_id,
                    "consumer_declaration_id": binding.consumer_declaration_id,
                    "source_snapshot_sha256": binding.snapshot_sha256,
                    "provider_run_sha256": binding.provider_run_sha256,
                    "start_byte": binding.start_byte,
                    "end_byte": binding.end_byte,
                    "proof": "proven",
                }
            }
            if binding is not None
            else {}
        )
        findings.append(
            Finding(
                code=rule,
                severity="warning",
                confidence="high",
                path=record.path.as_posix(),
                line=record.line,
                column=record.column,
                symbol=record.consumer_symbol_id,
                message=f"已认证 TypedDict `{record.schema_symbol_id}` 的必需键 `{record.field}` 使用 .get() 兜底。",
                suggestion="直接读取必需字段；如允许缺失，应修改真实 TypedDict 声明。",
                evidence={
                    "schema_symbol_id": record.schema_symbol_id,
                    "consumer_symbol_id": record.consumer_symbol_id,
                    "requiredness": "PROVEN_REQUIRED",
                    "field": record.field,
                    "topology_resolution": "authenticated-cross-module-schema",
                    **native_evidence,
                },
                source="source-bound-typed-consumer",
            )
        )
    return findings


def _projection_consumer(
    literal: ast.Dict,
    call: ast.Call,
    owner: ast.FunctionDef | ast.AsyncFunctionDef,
    declaration: ast.FunctionDef,
    receiver: str,
    copied: set[str],
    parents: dict[ast.AST, ast.AST],
) -> tuple[str, tuple[str, ...] | None, tuple[str, ...]] | None:
    """用现有签名绑定器核对交付实参，并识别刚建立字典的纯读取消费。"""
    from .source_call_contracts import source_function_signature
    from .lexical_scope_facts import function_scope_facts

    if any(isinstance(arg, ast.Starred) for arg in call.args) or any(
        keyword.arg is None for keyword in call.keywords
    ):
        return None
    signature = source_function_signature(declaration)
    try:
        bound = signature.bind(*call.args, **{kw.arg: kw.value for kw in call.keywords})
    except TypeError:
        return None
    parameters = [name for name, value in bound.arguments.items() if value is literal]
    if len(parameters) != 1:
        return None
    parameter = parameters[0]
    statement = parents[call]
    body = declaration.body
    if ast.get_docstring(declaration, clean=False) is not None:
        body = body[1:]
    if not (
        isinstance(call.func, ast.Name)
        and isinstance(statement, ast.Return)
        and statement.value is call
        and statement in owner.body[1:]
        and receiver in function_scope_facts(owner)[0]
        and len(call.args) + len(call.keywords) == len(signature.parameters) == 1
        and len(body) == 1
        and isinstance(body[0], ast.Return)
    ):
        return parameter, None, ()
    previous = owner.body[owner.body.index(statement) - 1]
    if not (
        isinstance(previous, ast.Assign)
        and len(previous.targets) == 1
        and isinstance(previous.targets[0], ast.Name)
        and previous.targets[0].id == receiver
        and isinstance(previous.value, ast.Dict)
    ):
        return parameter, None, ()
    keys = tuple(
        key.value
        for key in previous.value.keys
        if isinstance(key, ast.Constant) and isinstance(key.value, str)
    )
    expression = body[0].value
    reads = expression.elts if isinstance(expression, ast.Tuple) else [expression]
    if not (
        len(keys) == len(previous.value.keys) == len(set(keys))
        and set(keys) == copied
        and reads
        and all(
            isinstance(read, ast.Subscript)
            and isinstance(read.value, ast.Name)
            and read.value.id == parameter
            and isinstance(read.slice, ast.Constant)
            and isinstance(read.slice.value, str)
            and read.slice.value in copied
            for read in reads
        )
    ):
        return parameter, None, ()
    return parameter, keys, tuple(sorted({read.slice.value for read in reads}))


def projection_contract_findings(
    findings: list[Finding],
    snapshot: RepositoryAnalysisSnapshot,
    topology: RepositoryTopology,
) -> list[Finding]:
    """补充已有 QG153 候选的投影和实际消费者，保留开放运行时义务。"""
    candidates = [index for index, row in enumerate(findings) if row.code == "QG153"]
    if not candidates:
        return findings
    from .facts import manual_projection_field

    symbols = {row.symbol_id: row for row in topology.symbols}
    owners = {
        (row.path.as_posix(), row.line): row
        for row in topology.symbols
        if row.language == "python" and not row.foreign
    }
    fields: dict[str, dict[str, TypedSchemaFieldFact]] = {}
    for field in topology.typed_schema_fields:
        fields.setdefault(field.schema_symbol_id, {})[field.field] = field
    consumers: dict[str, list[TypedConsumerFact]] = {}
    for consumer in topology.typed_consumers:
        consumers.setdefault(consumer.consumer_symbol_id, []).append(consumer)
    returns: dict[str, set[str]] = {}
    for producer in topology.typed_producers:
        if producer.kind == "DECLARED_RETURN":
            returns.setdefault(producer.producer_symbol_id, set()).add(
                producer.schema_symbol_id
            )
    indices: dict[
        str, tuple[dict[ast.AST, ast.AST], dict[tuple[int, int], ast.Dict]]
    ] = {}
    result = list(findings)
    for index in candidates:
        finding = findings[index]
        unit = snapshot.units.get(finding.path)
        if unit is None or unit.tree is None:
            continue
        if finding.path not in indices:
            parents = parent_nodes(unit.tree)
            indices[finding.path] = (
                parents,
                {
                    (node.lineno, node.col_offset + 1): node
                    for node in parents
                    if isinstance(node, ast.Dict)
                },
            )
        parents, literals = indices[finding.path]
        literal = literals.get((finding.line, finding.column))
        if literal is None:
            continue
        receiver = finding.evidence["receiver"]
        copied = set(finding.evidence["fields"])
        keys = [
            key.value
            for key in literal.keys
            if isinstance(key, ast.Constant) and isinstance(key.value, str)
        ]
        closed = len(keys) == len(literal.keys) == len(set(keys))
        pure = closed and all(
            manual_projection_field(key, value) == (receiver, key.value)
            for key, value in zip(literal.keys, literal.values, strict=True)
        )
        evidence = {
            **finding.evidence,
            "output_fields": keys,
            "output_keys_closed": closed,
            "derived_fields": sorted(set(keys) - copied),
            "projection_role": "MIXED_TRANSFORMATION"
            if closed and not pure
            else "UNRESOLVED",
            "replacement_scope": "NOT_PROVEN",
        }
        enclosing = parents[literal]
        owner = enclosing
        while owner in parents and not isinstance(
            owner, (ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            owner = parents[owner]
        symbol = (
            owners.get((finding.path, owner.lineno))
            if isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef))
            else None
        )
        if symbol is not None and isinstance(enclosing, ast.Return):
            evidence["return_callers"] = [
                {
                    "symbol": edge.source_id,
                    "path": edge.path.as_posix(),
                    "line": edge.line,
                    "column": edge.column,
                }
                for edge in topology.incoming(
                    symbol.symbol_id, (UsageKind.DIRECT_CALL,)
                )
                if edge.confidence == "high"
            ]
            # 精确读取位置绑定到同源 schema；同一行的另一个 get 不算该投影证据。
            anchors = {
                (value.lineno, value.col_offset, key.value)
                for key, value in zip(literal.keys, literal.values, strict=True)
                if manual_projection_field(key, value) is not None
                and manual_projection_field(key, value)[0] == receiver
            }
            by_schema: dict[str, set[tuple[int, int, str]]] = {}
            for row in consumers.get(symbol.symbol_id, ()):
                anchor = (row.line, row.column, row.field)
                if (
                    row.receiver == receiver
                    and anchor in anchors
                    and row.observation == "GET_NO_DEFAULT"
                ):
                    by_schema.setdefault(row.schema_symbol_id, set()).add(anchor)
            source_schemas = [
                schema for schema, matched in by_schema.items() if matched == anchors
            ]
            target_schemas = returns.get(symbol.symbol_id, set())
            if len(source_schemas) == len(target_schemas) == 1:
                (source_schema,) = source_schemas
                (target_schema,) = target_schemas
                source_fields, target_fields = (
                    set(fields[source_schema]),
                    set(fields[target_schema]),
                )
                evidence.update(
                    source_schema=source_schema,
                    target_schema=target_schema,
                    source_declared_fields=sorted(source_fields),
                    target_declared_fields=sorted(target_fields),
                    excluded_declared_fields=sorted(source_fields - set(keys))
                    if closed
                    else None,
                    missing_required_fields=sorted(
                        name
                        for name, field in fields[target_schema].items()
                        if field.required and name not in keys
                    )
                    if closed
                    else None,
                )
                if pure and set(keys) == target_fields < source_fields:
                    evidence["projection_role"] = "DECLARED_FIELD_WHITELIST"
        elif symbol is not None and isinstance(enclosing, ast.Call):
            targets = {
                edge.target_id
                for edge in topology.outgoing(
                    symbol.symbol_id, (UsageKind.DIRECT_CALL,)
                )
                if edge.path.as_posix() == finding.path
                and edge.line == enclosing.lineno
                and edge.column == enclosing.col_offset + 1
                and edge.confidence == "high"
            }
            if len(targets) == 1:
                (target_id,) = targets
                target = symbols.get(target_id)
                if (
                    target is not None
                    and target.kind == "function"
                    and not target.decorators
                    and not target.foreign
                ):
                    target_unit = snapshot.units.get(target.path.as_posix())
                    if target_unit is not None and target_unit.tree is not None:
                        declaration = next(
                            (
                                node
                                for node in target_unit.tree.body
                                if isinstance(node, ast.FunctionDef)
                                and node.lineno == target.line
                            ),
                            None,
                        )
                        if declaration is not None:
                            consumer = _projection_consumer(
                                literal,
                                enclosing,
                                owner,
                                declaration,
                                receiver,
                                copied,
                                parents,
                            )
                            if consumer is not None:
                                parameter, source_keys, reads = consumer
                                observed = [
                                    row
                                    for row in consumers.get(target_id, ())
                                    if row.receiver == parameter
                                ]
                                evidence.update(
                                    consumer_symbol=target_id,
                                    consumer_parameter=parameter,
                                    consumer_fields=sorted(
                                        {row.field for row in observed}
                                    ),
                                    consumer_source_sha256=hashlib.sha256(
                                        target_unit.source.encode()
                                    ).hexdigest(),
                                )
                                if pure and source_keys is not None:
                                    evidence.update(
                                        projection_role="EXACT_LOCAL_COPY_CANDIDATE",
                                        replacement_scope="IF_STATIC_TARGET_AND_AUTHORED_BODY_EXECUTE",
                                        source_fields=list(source_keys),
                                        consumer_fields=list(reads),
                                    )
        role = evidence["projection_role"]
        suggestion, obligation = (
            finding.suggestion,
            finding.evidence["unproven_obligation"],
        )
        if role == "MIXED_TRANSFORMATION":
            suggestion = "保留已观察到的字段构造/转换，逐项核对其消费者；不能直接用原映射替换整个投影。"
            derived = "、".join(evidence["derived_fields"])
            callers = "、".join(
                sorted({row["symbol"] for row in evidence.get("return_callers", ())})
            )
            obligation = (
                f"核实派生字段（{derived}）与原始字段的业务消费、缺失语义和输出所有权。"
            )
            if callers:
                obligation += f"静态调用方：{callers}；其实际值消费仍需核实。"
        elif role == "DECLARED_FIELD_WHITELIST":
            suggestion = (
                "保留声明合同的字段裁剪；独立核对必需字段的读取方式及业务缺失语义。"
            )
            obligation = (
                "声明字段白名单已定位；实际输入、输出形状与缺失语义仍需业务证据。"
            )
        elif role == "EXACT_LOCAL_COPY_CANDIDATE":
            suggestion = "在已定位的直接调用和固定键读取合同下，检查直接传入刚构造的字典能否保留行为。"
            obligation = "局部静态形状与消费者读集合相同；运行时派发仍开放，实际替换需要行为回归。"
        result[index] = replace(
            finding,
            suggestion=suggestion,
            evidence={**evidence, "unproven_obligation": obligation},
        )
    return result
