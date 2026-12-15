"""仓库关系图：从统一 RepositoryAnalysisSnapshot 派生符号、调用与影响关系。"""

from __future__ import annotations

import ast
import hashlib
from collections import defaultdict, deque
from dataclasses import astuple, dataclass, replace
from functools import cached_property
from pathlib import Path, PurePosixPath
from typing import Iterable

from .analysis_snapshot import (
    PythonUnit,
    RepositoryAnalysisSnapshot,
)
from .interop_contracts import InteropEndpoint
from .relation_partitions import RelationPartitions
from .local_material import (
    load_local_material,
    local_rule_revision,
    local_material_path,
    save_local_material,
)
from .syntax_projection import SyntaxFact, project_source_syntax
from .graph_source_evidence import (
    materialize_syntax_facts,
    link_clang_llvm_source,
    link_c_compiler_source,
)
from .cpp_build_contract import TranslationUnitBuildSpec
from .ast_utils import decorator_names, inheritance_base_name, parent_nodes
from .docstrings import definition_code_lines, function_parameter_names
from .config import GuardConfig, is_test_path
from .model import InterfaceChange
from .lexical_scope_facts import (
    function_scope_facts,
    lexical_callable_aliases,
)
from .python_dependency_facts import StaticPythonDependencyResolver
from .python_import_resolution import resolve_local_import_symbol
from .relation_topology_projection import project_relation_topology

# Compatibility exports keep callers on the existing graph API.
from .relation_impact_reporting import (
    build_relation_graph_summary as build_relation_graph_summary,
    apply_relation_finding_context as apply_relation_finding_context,
    enrich_findings_with_relations as enrich_findings_with_relations,
    suppress_preserved_direct_edge_findings as suppress_preserved_direct_edge_findings,
)
from .topology_facts import (
    RepositoryTopology,
    UsageKind,
    RelationNode,
    UnresolvedCallFact,
)

_MAX_PATH_DEPTH = 24


def _module_name(path: str) -> str:
    """把仓库相对 Python 路径转换为 import module 名。"""
    module = path[:-3].replace("/", ".")
    if module == "__init__":
        return ""
    return module[: -len(".__init__")] if module.endswith(".__init__") else module


def _class_digest(node: ast.ClassDef) -> str:
    """只对类声明头和非方法直接语句取摘要，避免重复序列化全部方法体。"""
    header = (
        node.name,
        tuple(ast.dump(base, include_attributes=False) for base in node.bases),
        tuple(ast.dump(item, include_attributes=False) for item in node.decorator_list),
        tuple(
            ast.dump(item, include_attributes=False)
            for item in node.body
            if not isinstance(
                item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
            )
        ),
    )
    return hashlib.sha256(repr(header).encode("utf-8")).hexdigest()[:20]


def _dotted(node: ast.AST | None) -> str:
    """把简单 Name/Attribute 表达式转换为点式名称。"""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    return ""


def _resolve_relative_module(path: str, module: str, level: int) -> str:
    """按当前文件路径解析 Python 相对导入模块。"""
    if level == 0:
        return module
    current = _module_name(path)
    package = (
        current
        if path.endswith("/__init__.py") or path == "__init__.py"
        else current.rpartition(".")[0]
    )
    parts = [part for part in package.split(".") if part]
    remove = level - 1
    if remove > len(parts):
        return ""
    base = parts[: len(parts) - remove]
    if module:
        base.extend(module.split("."))
    return ".".join(base)


@dataclass(slots=True, frozen=True)
class _RelationEdge:
    """保存两个仓库节点之间的一条确定静态关系。"""

    source: str
    target: str
    kind: str


@dataclass(slots=True, frozen=True)
class _ResolvedReference:
    """Store one repository-local callable consumption resolved by the graph owner."""

    source: str
    target: str
    line: int
    kind: UsageKind
    column: int = 1


@dataclass(slots=True, frozen=True)
class _ResolvedFieldAccess:
    """Store one authored instance-field access after method-name disambiguation."""

    source: str
    class_id: str
    field_name: str
    line: int


@dataclass(slots=True, frozen=True)
class _ExternalBase:
    """Store one unresolved project inheritance target as a qualified dependency name."""

    class_id: str
    qualified_name: str


@dataclass(slots=True, frozen=True)
class TopologyProjectionSource:
    """提供给基础拓扑投影所有者的不可变关系事实。

    字段保留同一快照的模块归属、显式导出、已解析引用、字段访问、闭包捕获
    和外部继承目标；投影消费者读取这些事实，关系解析仍由原图统一负责。
    """

    module_nodes: tuple[tuple[str, str], ...]
    explicit_exports: tuple[tuple[str, tuple[str, ...]], ...]
    references: tuple[_ResolvedReference, ...]
    field_accesses: tuple[_ResolvedFieldAccess, ...]
    closure_captures: tuple[tuple[str, str, str, int], ...]
    external_bases: tuple[_ExternalBase, ...]


class _Collector(ast.NodeVisitor):
    """从已解析 AST 收集定义、导入和带 caller 上下文的调用表达式。"""

    def __init__(self, path: str, source: str) -> None:
        """初始化单文件 AST 关系收集器。

        Args:
            path: 仓库相对 Python 文件路径。
            source: Snapshot 已读取的源码，仅用于稳定摘要。

        Returns:
            None.
        """
        self.path = path
        self.module = _module_name(path)
        # One immutable repository-relative path is classified once per module;
        # repeated pathlib normalization for every definition dominated the
        # self-scan profile without changing any scope or Profile semantics.
        self.test_path = is_test_path(path)
        self.source_digest = hashlib.sha256(source.encode("utf-8")).hexdigest()[:20]
        self.class_stack: list[str] = []
        self.function_stack: list[str] = []
        self.scope_stack: list[str] = []
        self.function_scopes: list[tuple[str, set[str]]] = []
        self.function_scope_bindings: dict[str, frozenset[str]] = {}
        self.function_imports: dict[str, dict[str, tuple[str, int]]] = {}
        self.nodes: list[RelationNode] = []
        self.imports: dict[str, str] = {}
        self.import_lines: dict[str, int] = {}
        self.module_rebindings: dict[str, list[int]] = defaultdict(list)
        self.ambiguous_imports: set[str] = set()
        self.calls: list[tuple[str, ast.expr]] = []
        self.callable_aliases: list[tuple[str, str, str, int]] = []
        self.references: list[tuple[str, ast.expr, UsageKind]] = []
        self.reference_context: list[UsageKind] = []
        self.field_accesses: list[tuple[str, str, str, int]] = []
        self.closure_captures: list[tuple[str, str, str, int]] = []
        self.classes: dict[str, tuple[str, ...]] = {}
        self.explicit_exports: set[str] = set()
        self._top_level_import_ids: set[int] = set()

    def material(self, expressions: tuple[ast.expr, ...]) -> tuple:
        """Store AST references as indices into the parser's own postorder.

        Args:
            expressions: Parser-owned expression index in deterministic traversal order.
        Returns:
            Raw occurrences, declarations and syntax facts with integer expression references.
        """
        positions = {node: index for index, node in enumerate(expressions)}
        return (
            [astuple(node) for node in self.nodes],
            self.imports,
            self.import_lines,
            dict(self.module_rebindings),
            self.function_scope_bindings,
            self.function_imports,
            self.explicit_exports,
            self.classes,
            self.callable_aliases,
            self.field_accesses,
            self.closure_captures,
            [(owner, positions[node]) for owner, node in self.calls],
            [
                (owner, positions[node], kind.value)
                for owner, node, kind in self.references
            ],
        )

    def restore(self, data: tuple, expressions: tuple[ast.expr, ...]) -> None:
        """Bind references to this snapshot's nodes, never a previous Python AST.

        Args:
            data: Verified module material with references to indexed expressions.
            expressions: Live expression nodes of the matching source unit.
        Returns:
            None. Reconstructed collections belong to this graph.
        """
        (
            nodes,
            self.imports,
            self.import_lines,
            self.module_rebindings,
            self.function_scope_bindings,
            self.function_imports,
            self.explicit_exports,
            self.classes,
            self.callable_aliases,
            self.field_accesses,
            self.closure_captures,
            calls,
            references,
        ) = data
        self.nodes = [RelationNode(*fields) for fields in nodes]
        self.calls = [(owner, expressions[index]) for owner, index in calls]
        self.references = [
            (owner, expressions[index], UsageKind(kind))
            for owner, index, kind in references
        ]

    def collect_or_restore(self, unit: PythonUnit) -> bool:
        """Reuse only raw syntax material. Repository-sensitive links run later.

        Args:
            unit: Current module with optional parser expression index.
        Returns:
            True when visiting the module was necessary. False identifies a restored partition.
        """
        if unit.expressions is None:
            self.collect_module(unit.tree)
            return True
        revision = local_rule_revision(
            (
                "relation_graph",
                "topology_facts",
                "lexical_scope_facts",
                "docstrings",
                "ast_utils",
            )
        )
        cache = local_material_path(
            "relation-material-v2",
            (
                revision,
                self.path,
                self.test_path,
                hashlib.sha256(unit.source.encode()).digest(),
            ),
        )
        stored = load_local_material(cache)
        if stored is not None and stored[0] == cache.stem:
            self.restore(stored[1], unit.expressions)
            return False
        self.collect_module(unit.tree)
        save_local_material(cache, (cache.stem, self.material(unit.expressions)))
        return True

    @property
    def caller(self) -> str:
        """返回当前定义的稳定 node id；模块级表达式归到 module 节点。"""
        qualname = ".".join(self.scope_stack)
        return (
            f"{self.module}.{qualname}"
            if self.module and qualname
            else qualname or f"module:{self.path}"
        )

    def collect_module(self, tree: ast.Module) -> None:
        """记录模块节点并遍历 Snapshot 已解析 AST。

        Args:
            tree: Snapshot 中当前文件的已解析模块 AST。

        Returns:
            None.
        """
        self.nodes.append(
            RelationNode(
                node_id=f"module:{self.path}",
                kind="module",
                path=self.path,
                module=self.module,
                qualname=self.module,
                name=PurePosixPath(self.path).name,
                line=1,
                end_line=max(
                    (item.end_lineno or 1 for item in tree.body),
                    default=1,
                ),
                lines=max(
                    (item.end_lineno or 1 for item in tree.body),
                    default=1,
                ),
                parameter_count=0,
                decorators=(),
                bases=(),
                owner="",
                private=False,
                nested=False,
                test=self.test_path,
                fingerprint=self.source_digest,
            )
        )
        self._top_level_import_ids = {
            id(stmt)
            for stmt in tree.body
            if isinstance(stmt, (ast.Import, ast.ImportFrom))
        }
        self.visit(tree)

    def visit_Import(self, node: ast.Import) -> None:
        """记录普通 import 的本地绑定。

        Args:
            node: 当前 import AST 节点。

        Returns:
            None.
        """
        if id(node) not in self._top_level_import_ids:
            return
        for alias in node.names:
            local = alias.asname or alias.name.split(".", 1)[0]
            self._bind_import(local, alias.name, node.lineno)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        """记录绝对或相对 from-import 的本地绑定。

        Args:
            node: 当前 from-import AST 节点。

        Returns:
            None.
        """
        if id(node) not in self._top_level_import_ids:
            return
        module = _resolve_relative_module(self.path, node.module or "", node.level)
        if not module:
            return
        for alias in node.names:
            if alias.name == "*":
                continue
            local = alias.asname or alias.name
            self._bind_import(local, f"{module}.{alias.name}", node.lineno)

    def _bind_import(self, local: str, target: str, line: int) -> None:
        """Record one import binding or deliberately leave a conflicting alias open.

        Multiple imported targets for the same local spelling cannot prove a
        call target.  Dropping the binding prevents every downstream graph rule
        from selecting whichever import happened to be visited last.
        """
        if self.scope_stack:
            return  # Lexical imports must not escape into module or sibling scopes.
        existing = self.imports.get(local)
        if local in self.ambiguous_imports:
            return
        if existing is None or existing == target:
            self.imports[local] = target
            self.import_lines[local] = line
            return
        self.imports.pop(local, None)
        self.import_lines.pop(local, None)
        self.ambiguous_imports.add(local)

    def _record_module_rebindings(
        self, targets: tuple[ast.expr, ...], line: int
    ) -> None:
        """Record module-scope writes that shadow an earlier imported name."""
        if self.scope_stack:
            return
        for target in targets:
            for item in ast.walk(target):
                if (
                    isinstance(item, ast.Name)
                    and isinstance(item.ctx, (ast.Store, ast.Del))
                    and item.id in self.import_lines
                ):
                    self.module_rebindings[item.id].append(line)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        """记录类节点、父类声明并继续遍历类体。

        Args:
            node: 当前类定义 AST 节点。

        Returns:
            None.
        """
        self._record_module_rebindings(
            (ast.Name(id=node.name, ctx=ast.Store()),), node.lineno
        )
        qualname = ".".join([*self.scope_stack, node.name])
        node_id = f"{self.module}.{qualname}" if self.module else qualname
        owner = ".".join(self.scope_stack)
        bases = tuple(
            filter(None, (inheritance_base_name(base) for base in node.bases))
        )
        self.nodes.append(
            RelationNode(
                node_id=node_id,
                kind="class",
                path=self.path,
                module=self.module,
                qualname=qualname,
                name=node.name,
                line=node.lineno,
                end_line=node.end_lineno or node.lineno,
                lines=(node.end_lineno or node.lineno) - node.lineno + 1,
                parameter_count=0,
                decorators=decorator_names(node.decorator_list),
                bases=bases,
                owner=owner,
                private=node.name.startswith("_")
                and not (node.name.startswith("__") and node.name.endswith("__")),
                nested=bool(self.function_stack),
                test=self.test_path,
                fingerprint=_class_digest(node),
            )
        )
        self.classes[node_id] = bases
        self.class_stack.append(qualname)
        self.scope_stack.append(node.name)
        for child in node.body:
            self.visit(child)
        self.scope_stack.pop()
        self.class_stack.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        """记录同步函数定义。

        Args:
            node: 当前同步函数 AST 节点。

        Returns:
            None.
        """
        self._visit_function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        """记录异步函数定义。

        Args:
            node: 当前异步函数 AST 节点。

        Returns:
            None.
        """
        self._visit_function(node)

    def _visit_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        """建立函数/方法/测试节点并在 caller 栈下遍历函数体。"""
        self._record_module_rebindings(
            (ast.Name(id=node.name, ctx=ast.Store()),), node.lineno
        )
        qualname = ".".join([*self.scope_stack, node.name])
        node_id = f"{self.module}.{qualname}" if self.module else qualname
        owner = ".".join(self.scope_stack)
        kind = (
            "method"
            if self.class_stack
            else "test"
            if self.test_path and node.name.startswith("test")
            else "function"
        )
        (
            bound_names,
            loaded_names,
            loaded_lines,
            direct_imports,
            write_counts,
        ) = function_scope_facts(node)
        # CPython classifies formal parameters and assignments as function-local
        # even when a module-level import has the same spelling. Preserve these
        # authored scope facts for later call-edge binding.
        self.function_scope_bindings[node_id] = frozenset(bound_names)
        local_imports = {}
        for local, (imported, line, source_module, level) in direct_imports.items():
            from_import = source_module is not None or level > 0
            module = (
                _resolve_relative_module(self.path, source_module or "", level)
                if from_import
                else ""
            )
            if from_import and not module:
                continue
            local_imports[local] = (
                f"{module}.{imported}" if from_import else imported,
                line,
            )
        self.function_imports[node_id] = local_imports
        if self.function_scopes:
            free_names = loaded_names - bound_names
            for name in sorted(free_names):
                for outer_id, outer_bound in reversed(self.function_scopes):
                    if name not in outer_bound:
                        continue
                    self.closure_captures.append(
                        (node_id, outer_id, name, loaded_lines[name])
                    )
                    break
        self.nodes.append(
            RelationNode(
                node_id=node_id,
                kind=kind,
                path=self.path,
                module=self.module,
                qualname=qualname,
                name=node.name,
                line=node.lineno,
                end_line=node.end_lineno or node.lineno,
                lines=definition_code_lines(node),
                parameter_count=len(function_parameter_names(node)),
                decorators=decorator_names(node.decorator_list),
                bases=(),
                owner=owner,
                private=node.name.startswith("_")
                and not (node.name.startswith("__") and node.name.endswith("__")),
                nested=bool(self.function_stack),
                test=self.test_path,
                fingerprint=hashlib.sha256(
                    ast.dump(
                        node, annotate_fields=False, include_attributes=False
                    ).encode("utf-8")
                ).hexdigest()[:20],
            )
        )
        self.callable_aliases.extend(
            (node_id, destination, source, line)
            for destination, source, line in lexical_callable_aliases(
                node, write_counts
            )
        )
        self.function_stack.append(node.name)
        self.scope_stack.append(node.name)
        self.function_scopes.append((node_id, bound_names))
        for child in node.body:
            self.visit(child)
        self.function_scopes.pop()
        self.scope_stack.pop()
        self.function_stack.pop()

    def visit_Call(self, node: ast.Call) -> None:
        """记录调用表达式与其当前 caller。

        Args:
            node: 当前调用 AST 节点。

        Returns:
            None.
        """
        self.calls.append((self.caller, node.func))

        # The callable expression may itself contain a call, e.g.
        # ``factory(arg).method(inner(arg))``. Visit its nested calls without
        # treating the function-designator Name as an ordinary callback
        # reference (which would fabricate a second, non-call relation).
        def visit_nested_callee_calls(expression: ast.AST) -> None:
            """Collect calls embedded in the callable expression.

            Args:
                expression: Current callee expression and any nested receivers.

            Returns:
                None; only recursively discovered Call nodes are visited.
            """
            if isinstance(expression, ast.Call):
                self.visit(expression)
                return
            for child in ast.iter_child_nodes(expression):
                visit_nested_callee_calls(child)

        visit_nested_callee_calls(node.func)
        for argument in [*node.args, *(keyword.value for keyword in node.keywords)]:
            self.reference_context.append(UsageKind.CALLBACK_REGISTRATION)
            self.visit(argument)
            self.reference_context.pop()

    def visit_Assign(self, node: ast.Assign) -> None:
        """记录模块级重绑定、静态 ``__all__`` 导出并继续遍历赋值值。

        Args:
            node: 当前赋值 AST 节点。

        Returns:
            None.
        """
        self._record_module_rebindings(tuple(node.targets), node.lineno)
        export_assignment = any(
            isinstance(target, ast.Name) and target.id == "__all__"
            for target in node.targets
        )
        if export_assignment and isinstance(node.value, (ast.List, ast.Tuple, ast.Set)):
            for item in node.value.elts:
                if isinstance(item, ast.Constant) and isinstance(item.value, str):
                    self.explicit_exports.add(item.value)
        for target in node.targets:
            self.visit(target)
        self.visit(node.value)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        """记录带类型注解赋值中的模块重绑定、状态写入与引用。

        Args:
            node: 当前注解赋值 AST 节点。

        Returns:
            None.
        """
        if node.value is not None:
            self._record_module_rebindings((node.target,), node.lineno)
        self.visit(node.target)
        self.visit(node.annotation)
        if node.value is not None:
            self.visit(node.value)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        """记录增量赋值引起的模块级重绑定，并继续遍历目标和值。

        Args:
            node: 当前增量赋值 AST 节点。

        Returns:
            None.
        """
        self._record_module_rebindings((node.target,), node.lineno)
        self.visit(node.target)
        self.visit(node.value)

    def visit_Delete(self, node: ast.Delete) -> None:
        """记录删除操作对模块级导入绑定的失效影响。

        Args:
            node: 当前删除 AST 节点。

        Returns:
            None.
        """
        self._record_module_rebindings(tuple(node.targets), node.lineno)
        for target in node.targets:
            self.visit(target)

    def visit_Name(self, node: ast.Name) -> None:
        """记录非调用位置的名称引用候选。

        Args:
            node: 当前名称 AST 节点。

        Returns:
            None.
        """
        if isinstance(node.ctx, ast.Load):
            kind = (
                self.reference_context[-1]
                if self.reference_context
                else UsageKind.CALLABLE_REFERENCE
            )
            self.references.append((self.caller, node, kind))

    def visit_Attribute(self, node: ast.Attribute) -> None:
        """记录属性引用与 ``self/cls`` 状态访问候选。

        Args:
            node: 当前属性访问 AST 节点。

        Returns:
            None.
        """
        if isinstance(node.ctx, ast.Load):
            kind = (
                self.reference_context[-1]
                if self.reference_context
                else UsageKind.CALLABLE_REFERENCE
            )
            self.references.append((self.caller, node, kind))
        dotted = _dotted(node)
        parts = dotted.split(".") if dotted else []
        if (
            len(parts) == 2
            and parts[0] in {"self", "cls"}
            and self.class_stack
            and self.function_stack
        ):
            class_qualname = self.class_stack[-1]
            class_id = (
                f"{self.module}.{class_qualname}"
                if self.module and class_qualname
                else class_qualname
            )
            self.field_accesses.append((self.caller, class_id, parts[1], node.lineno))
        self.visit(node.value)


class RepositoryRelationGraph:
    """从统一 AST Snapshot 派生只读仓库关系图。

    图只消费 ``RepositoryAnalysisSnapshot`` 已解析 AST，不读取源码文件、不建立第二 parser、
    数据库或 watcher；节点和边仅用于静态关系事实与影响范围计算。
    """

    def __init__(self, snapshot: RepositoryAnalysisSnapshot) -> None:
        """从一个统一仓库快照建立内存关系图。

        Args:
            snapshot: 已由 Quality Guard 统一解析得到的仓库分析快照。

        Returns:
            None.
        """
        self.snapshot = snapshot
        self.nodes: dict[str, RelationNode] = {}
        self.edges: set[_RelationEdge] = set()
        self.syntax_facts_by_id: dict[str, SyntaxFact] = {}
        self.interop_contracts: dict[
            tuple[str, str], tuple[InteropEndpoint, InteropEndpoint]
        ] = {}
        self._out: dict[str, dict[str, set[str]]] = defaultdict(
            lambda: defaultdict(set)
        )
        self._in: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
        self._imports: dict[str, dict[str, str]] = {}
        self._import_lines: dict[str, dict[str, int]] = {}
        self._module_rebindings: dict[str, dict[str, tuple[int, ...]]] = {}
        self._function_scope_bindings: dict[str, frozenset[str]] = {}
        self._function_imports: dict[str, dict[str, tuple[str, int]]] = {}
        self._class_bases: dict[str, tuple[str, ...]] = {}
        self._pending_calls: list[tuple[str, str, ast.expr]] = []
        self._unresolved_calls_by_source: dict[str, list[ast.expr]] = defaultdict(list)
        self._pending_callable_aliases: list[tuple[str, str, str, str, int]] = []
        self._pending_references: list[tuple[str, str, ast.expr, UsageKind]] = []
        self._pending_field_accesses: list[tuple[str, str, str, int]] = []
        self._pending_closure_captures: list[tuple[str, str, str, int]] = []
        self._explicit_exports: dict[str, set[str]] = {}
        self._resolved_references: list[_ResolvedReference] = []
        self._resolved_field_accesses: list[_ResolvedFieldAccess] = []
        self._external_bases: list[_ExternalBase] = []
        self._module_nodes = {
            _module_name(path): f"module:{path}" for path in self.snapshot.paths
        }
        self._module_test_nodes: dict[str, set[str]] = defaultdict(set)
        self.collected_paths: list[str] = []
        self.reused_paths: list[str] = []
        self._collect_snapshot()
        self.partitions = RelationPartitions(snapshot, "links")
        for module, imports in self._imports.items():
            for target in imports.values():
                self.partitions.add_import(module, target)
        for caller, imports in self._function_imports.items():
            owner = self.nodes.get(caller)
            if owner is not None:
                for target, _ in imports.values():
                    self.partitions.add_import(owner.module, target)
        self.partitions.load()
        self._index_definitions()
        self._link_imports()
        resolved_bases = self._link_inheritance()
        self._link_calls()
        self._link_overrides(resolved_bases)
        self.partitions.save()
        self.topology_source = TopologyProjectionSource(
            module_nodes=tuple(sorted(self._module_nodes.items())),
            explicit_exports=tuple(
                (module, tuple(sorted(names)))
                for module, names in sorted(self._explicit_exports.items())
            ),
            references=tuple(self._resolved_references),
            field_accesses=tuple(self._resolved_field_accesses),
            closure_captures=tuple(self._pending_closure_captures),
            external_bases=tuple(self._external_bases),
        )

    def source_syntax_facts(self) -> tuple[SyntaxFact, ...]:
        """Project source-level syntax evidence from this Graph's authoritative Snapshot.

        This opt-in view does not create another graph, read files or strengthen
        compiler binding certainty. Ordinary graph construction never downloads
        parser assets or imports an optional Grammar dependency.

        Returns:
            From this same Snapshot, immutable syntax-only facts with UNKNOWN binding.
        """
        return project_source_syntax(self.snapshot)

    def materialize_source_syntax(self) -> tuple[SyntaxFact, ...]:
        """把同一 Snapshot 的语法事实写入唯一 Graph。

        只显式增加源级包含节点和边；不自动触发 Grammar 下载，
        也不把任何语法节点绑定冒充编译器已证明的调用或类型关系。

        Returns:
            原始 SyntaxFact 证据，所有语义绑定保持 UNKNOWN。
        """
        return materialize_syntax_facts(self)

    def source_syntax_relations(self) -> tuple[tuple[str, str], ...]:
        """Return verified syntax containment links already in this relation graph.

        Returns:
            Deterministically ordered existing node ID pairs, without mutation.
        """
        return tuple(
            sorted(
                (edge.source, edge.target)
                for edge in self.edges
                if edge.kind == "SYNTAX_CONTAINS"
            )
        )

    def observe_c_compiler(
        self, spec: TranslationUnitBuildSpec, trusted_compile: bool = False
    ) -> dict[str, object]:
        """Observe C-only compiler bindings against this graph's source snapshot.

        Args:
            spec: Authored C compilation database contract.
            trusted_compile: Explicit permission to invoke the original compiler.

        Returns:
            Source-bound C declarations and direct/indirect call proof.
        """
        return link_c_compiler_source(self, spec, trusted_compile)

    def observe_clang_llvm_graph(
        self, spec: TranslationUnitBuildSpec, trusted_compile: bool = False
    ) -> dict[str, object]:
        """关联经过真实 Clang 编译器验证的 LLVM 指令源位置。

        使用 Snapshot 已核验的编译数据库；源码变动或未授权时不入图。
        LLVM SSA 仍停留在指令等级，不能升格为源码数据流证明。

        Args:
            spec: 真实 compilation database 内的编译契约。
            trusted_compile: 是否明确授权执行受信任 Clang 编译命令。

        Returns:
            原生观测及 Graph 源位置链接；缺证据时返回 UNKNOWN。
        """
        return link_clang_llvm_source(self, spec, trusted_compile)

    def observe_java_compiler(self, trusted_compile: bool = False) -> dict[str, object]:
        """Observe javac on this Snapshot and attach source-set evidence to this Graph.

        Args:
            trusted_compile: Explicit authorization to run the Java compiler.

        Returns:
            Actual javac result and source-position evidence links. Method calls
            and overload bindings stay UNKNOWN until independently verified.
        """
        from .graph_source_evidence import link_java_compiled_sources

        return link_java_compiled_sources(self, trusted_compile)

    def observe_java_semantics(
        self,
        trusted_compile: bool = False,
        classpath: tuple[Path, ...] = (),
        modulepath: tuple[Path, ...] = (),
    ) -> dict[str, object]:
        """Resolve Java symbols with real javac Trees/Elements in the same Graph.

        Args:
            trusted_compile: Explicit authorization to execute the compiler.
            classpath: Existing compiled project dependencies.
            modulepath: Existing compiled Java module dependencies.

        Returns:
            Source-bound declarations and resolved references, with dynamic
            dispatch kept separate from execution reachability.
        """
        from .graph_source_evidence import link_java_semantic_source

        return link_java_semantic_source(self, trusted_compile, classpath, modulepath)

    def observe_go_semantics(
        self,
        trusted_compile: bool = False,
        build_tags: tuple[str, ...] = (),
    ) -> dict[str, object]:
        """Resolve Go source declarations with real go list/go/types evidence.

        Args:
            trusted_compile: Explicit authorization to run the Go toolchain.
            build_tags: Caller-specified Go build constraints.

        Returns:
            Canonical source-bound Go symbols and reference Graph links.
        """
        from .graph_source_evidence import link_go_semantic_source

        return link_go_semantic_source(self, trusted_compile, build_tags)

    def observe_rust_semantics(
        self, trusted_compile: bool = False, features: tuple[str, ...] = ()
    ) -> dict[str, object]:
        """Observe authorized Cargo/rust-analyzer bindings in the sole relation graph.

        Args:
            trusted_compile: Permit native compiler and analyzer execution.
            features: Explicit Cargo feature selection.

        Returns:
            Source-bound Rust symbol facts and verified local reference edges.
        """
        from .graph_source_evidence import link_rust_semantic_source

        return link_rust_semantic_source(self, trusted_compile, features)

    def match_interop_contract(
        self, consumer: InteropEndpoint, producer: InteropEndpoint
    ) -> dict[str, object]:
        """Attach only an explicitly typed and source-pinned cross-language contract.

        Args:
            consumer: Authored interface use with current source evidence.
            producer: Authored interface export with current source evidence.

        Returns:
            Conservative contract match, never a runtime MUST call edge.
        """
        from .interop_contracts import match_interop_contract

        result = match_interop_contract(self, consumer, producer)
        if result["status"] == "SOURCE_BOUND_MAY":
            key = (consumer.node_id, producer.node_id)
            self.interop_contracts[key] = (consumer, producer)
            self._add_edge(*key, "INTEROP_DECLARED_CONTRACT")
        return result

    def add_evidence_edge(self, source: str, target: str, kind: str) -> None:
        """只允许已知来源的语法、编译器符号与源位置证据进入同一 Graph。

        Args:
            source: 已入图的来源节点 ID。
            target: 已入图的目标节点 ID。
            kind: 已知编译器/语法证据关系；C 编译器直接绑定
                不证明运行时执行或闭世界调用图。

        Returns:
            None；复用标准边去重及正反邻接索引。

        Raises:
            ValueError: 未经授权的证据边类型。
        """
        if kind not in {
            "SYNTAX_CONTAINS",
            "LLVM_SOURCE_LOCATION",
            "JAVA_COMPILER_SOURCE_SET",
            "JAVA_COMPILER_RESOLVED_REFERENCE",
            "JAVA_COMPILER_INHERITANCE",
            "GO_TYPES_RESOLVED_REFERENCE",
            "RUST_ANALYZER_RESOLVED_REFERENCE",
            "C_COMPILER_RESOLVED_CALL",
        }:
            raise ValueError("不允许把源位置证据冒充其他 Graph 关系")
        self._add_edge(source, target, kind)

    def _add_edge(self, source: str, target: str, kind: str) -> None:
        """加入一条两端均已解析的去重关系边。"""
        if source == target or source not in self.nodes or target not in self.nodes:
            return
        edge = _RelationEdge(source, target, kind)
        if edge in self.edges:
            return
        self.edges.add(edge)
        self._out[kind][source].add(target)
        self._in[kind][target].add(source)

    def unresolved_source_calls(self, caller_id: str) -> tuple[UnresolvedCallFact, ...]:
        """Expose source callsites without a directly certified repository target.

        This is a read-only projection of calls already examined by this Graph.
        A typed or dispatch MAY candidate may independently exist for a callsite;
        missing direct binding does not prove absence of runtime dispatch.

        Args:
            caller_id: Exact authored callable node ID.

        Returns:
            Located open-world callsite observations, never negative proof.
        """
        owner = self.nodes.get(caller_id)
        if owner is None:
            return ()
        return tuple(
            UnresolvedCallFact(
                source_id=caller_id,
                path=Path(owner.path),
                line=expr.lineno,
                column=expr.col_offset + 1,
                callee_expression=ast.unparse(expr)[:160],
                reason="direct repository target not proven",
            )
            for expr in self._unresolved_calls_by_source.get(caller_id, ())
        )

    def callable_alias_facts(self, caller_id: str) -> tuple[dict[str, object], ...]:
        """Expose exact authored callable aliases without internal graph mutation.

        Args:
            caller_id: Exact caller symbol ID.

        Returns:
            Source-located lexical alias evidence, not executed callback proof.
        """
        return tuple(
            {
                "binding": destination,
                "source_name": source,
                "line": line,
                "capability": "SOURCE_BOUND_MAY",
            }
            for _module, caller, destination, source, line in self._pending_callable_aliases
            if caller == caller_id
        )

    def source_callable_declaration(
        self,
        node_id: str,
    ) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
        """取既有符号对应的唯一声明 AST，不按同名函数另选目标。

        Args:
            node_id: 已入图的完整词法符号身份。

        Returns:
            同一快照中的唯一原始函数声明；身份或声明不唯一时为空。
        """
        node = self.nodes.get(node_id)
        if node is None or node.kind not in {"function", "method", "test"}:
            return None
        tree = self.snapshot.units[node.path].tree
        if tree is None:
            return None
        candidates = self._source_declarations.get(
            (node.path, node.name, node.line, node.end_line), ()
        )
        return candidates[0] if len(candidates) == 1 else None

    @cached_property
    def _source_declarations(self):
        """按已有快照的源码身份索引声明，供参数合同复用。"""
        declarations = defaultdict(list)
        for path, unit in self.snapshot.units.items():
            if unit.tree is None:
                continue
            for part in ast.walk(unit.tree):
                if isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    declarations[
                        (path, part.name, part.lineno, part.end_lineno)
                    ].append(part)
        return declarations

    @cached_property
    def _source_references_by_target(self):
        """复用已解析边的目标索引，避免每个参数合同重扫整个关系图。"""
        expressions = {
            (caller, expression.lineno, expression.col_offset + 1): expression
            for _module, caller, expression in self._pending_calls
        }
        expressions.update(
            {
                (caller, expression.lineno, expression.col_offset + 1): expression
                for _module, caller, expression, _kind in self._pending_references
            }
        )
        references = defaultdict(list)
        for reference in self._resolved_references:
            references[reference.target].append(
                (
                    reference.source,
                    expressions[(reference.source, reference.line, reference.column)],
                    reference.kind,
                )
            )
        return {target: tuple(rows) for target, rows in references.items()}

    def source_callable_references(
        self,
        node_id: str,
    ) -> tuple[tuple[str, ast.expr, UsageKind], ...]:
        """交付既有关系解析器保留的调用、注册和普通引用源节点。

        Args:
            node_id: 被引用函数的完整词法身份。

        Returns:
            caller、原表达式和消费种类；仍是源码关系，不升级为原生 MUST。
        """
        return self._source_references_by_target.get(node_id, ())

    @cached_property
    def native_scalar_origins(self):
        """本轮 Graph 的参数/生产者共同消费同一个原生值来源账目。"""
        from .native_value_origins import NativeScalarOrigins

        return NativeScalarOrigins(self.snapshot)

    @cached_property
    def _source_parent_indexes(self) -> dict[str, dict[ast.AST, ast.AST]]:
        """本次快照的父节点索引由调用绑定、值域及消费者共同持有。"""
        return {}

    def source_parents(self, path: str) -> dict[ast.AST, ast.AST]:
        """复用同一源码单元的父节点身份，不在每次调用上重复遍历模块。"""
        if path not in self._source_parent_indexes:
            self._source_parent_indexes[path] = parent_nodes(
                self.snapshot.units[path].tree
            )
        return self._source_parent_indexes[path]

    @cached_property
    def _source_call_targets(self) -> dict[ast.expr, set[str]]:
        """反向投影已解析调用边；多目标引用保持歧义。"""
        targets = defaultdict(set)
        for target, rows in self._source_references_by_target.items():
            for _, expression, kind in rows:
                if kind is UsageKind.DIRECT_CALL:
                    targets[expression].add(target)
        return dict(targets)

    def source_unique_call_target(self, call: ast.Call) -> str | None:
        """复用唯一源码调用边；这仍是观察目标，不等同运行时闭合。"""
        targets = self._source_call_targets.get(call.func, ())
        return next(iter(targets)) if len(targets) == 1 else None

    def source_local_call_target(self, call: ast.Call) -> str | None:
        """只返回现有关系图中唯一且经词法核验的局部调用目标。"""
        target = self.source_unique_call_target(call)
        if target is None:
            return None
        if self.local_callable_binding_gap(target, call.func) is not None:
            return None
        declaration = self.source_callable_declaration(target)
        owner = self.source_parents(self.nodes[target].path)[declaration]
        if any(
            (
                isinstance(part, ast.Name)
                and isinstance(part.ctx, ast.Load)
                and part.id in {"locals", "globals", "vars", "eval", "exec"}
            )
            or (
                isinstance(part, ast.Attribute)
                and part.attr in {"f_locals", "f_globals", "currentframe", "_getframe"}
            )
            for part in ast.walk(owner)
        ):
            return None
        return target

    def local_callable_binding_gap(
        self,
        node_id: str,
        expression: ast.expr,
    ) -> str | None:
        """在原目标解析后核对唯一局部绑定，避免同名或重绑定冒充该声明。

        Args:
            node_id: 既有关系解析选出的目标。
            expression: 原始引用表达式，不接受字符串重建的目标。

        Returns:
            无缺口时为空；返回具体保守边界，不补造另一套目标解析算法。
        """
        from .typed_receiver_graph import function_binding_writes

        declaration = self.source_callable_declaration(node_id)
        node = self.nodes[node_id]
        if (
            declaration is None
            or not isinstance(expression, ast.Name)
            or expression.id != node.name
        ):
            return "indirect_or_ambiguous_target"
        parents = self.source_parents(node.path)
        owner = parents.get(declaration)
        if not isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return "not_a_direct_lexical_local_function"
        if declaration.decorator_list:
            return "decorated_target"
        if function_binding_writes(owner)[node.name] != 1 or any(
            argument is not None and argument.arg == node.name
            for argument in (
                *owner.args.posonlyargs,
                *owner.args.args,
                *owner.args.kwonlyargs,
                owner.args.vararg,
                owner.args.kwarg,
            )
        ):
            return "local_target_rebound"
        current = parents.get(expression)
        while current is not owner:
            if current is None:
                return "reference_outside_lexical_owner"
            if isinstance(current, (ast.Lambda, ast.ClassDef)):
                return "unsupported_reference_scope"
            if isinstance(
                current, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
            ):
                if any(
                    isinstance(part, ast.Name) and part.id == node.name
                    for generator in current.generators
                    for part in ast.walk(generator.target)
                ):
                    return "comprehension_shadowing"
            if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef)):
                bound_names = function_scope_facts(current)[0]
                if node.name in bound_names:
                    return "inner_scope_shadowing"
                if any(
                    isinstance(part, ast.Global) and node.name in part.names
                    for part in ast.walk(current)
                ):
                    return "global_binding_boundary"
            current = parents.get(current)
        return None

    def _collect_snapshot(self) -> None:
        """从已有 AST 收集节点、import、继承声明和待解析调用。"""
        for path in self.snapshot.paths:
            unit = self.snapshot.units[path]
            if unit.tree is None:
                continue
            collector = _Collector(path, unit.source)
            if collector.collect_or_restore(unit):
                self.collected_paths.append(path)
            else:
                self.reused_paths.append(path)
            self._imports[collector.module] = collector.imports
            self._import_lines[collector.module] = collector.import_lines
            self._module_rebindings[collector.module] = {
                name: tuple(lines)
                for name, lines in collector.module_rebindings.items()
            }
            self._function_scope_bindings.update(collector.function_scope_bindings)
            self._function_imports.update(collector.function_imports)
            self._explicit_exports[collector.module] = collector.explicit_exports
            self._class_bases.update(collector.classes)
            for node in collector.nodes:
                self.nodes[node.node_id] = node
            self._pending_calls.extend(
                (collector.module, caller, expr) for caller, expr in collector.calls
            )
            self._pending_callable_aliases.extend(
                (collector.module, *item) for item in collector.callable_aliases
            )
            self._pending_references.extend(
                (collector.module, caller, expr, kind)
                for caller, expr, kind in collector.references
            )
            self._pending_field_accesses.extend(collector.field_accesses)
            self._pending_closure_captures.extend(collector.closure_captures)

    def _index_definitions(self) -> None:
        """建立测试节点以及 owner→definition 关系。"""
        for node_id, node in self.nodes.items():
            if node.kind == "module":
                continue
            if node.test and node.kind == "test":
                self._module_test_nodes[node.module].add(node_id)
            answers = self.partitions.answers.setdefault(node.module, {})
            key = ("owner", node_id)
            if key not in answers:
                owner_id = (
                    f"{node.module}.{node.owner}"
                    if node.module and node.owner
                    else node.owner or f"module:{node.path}"
                )
                answers[key] = owner_id if owner_id in self.nodes else None
            owner_id = answers[key]
            if owner_id is not None:
                self._add_edge(owner_id, node_id, "DEFINES")

    def _link_imports(self) -> None:
        """把模块 import 声明解析为仓库内部模块关系。"""
        all_imports = {
            module: set(imports.values()) for module, imports in self._imports.items()
        }
        for caller, scoped in self._function_imports.items():
            owner = self.nodes.get(caller)
            if owner is not None:
                all_imports.setdefault(owner.module, set()).update(
                    target for target, _line in scoped.values()
                )
        for module, imports in all_imports.items():
            if module not in self._module_nodes:
                continue
            source = self._module_nodes[module]
            for imported in imports:
                answers = self.partitions.answers.setdefault(module, {})
                key = ("import", imported)
                if key not in answers:
                    target_module = imported
                    while target_module and target_module not in self._module_nodes:
                        target_module = target_module.rpartition(".")[0]
                    answers[key] = (
                        self._module_nodes[target_module] if target_module else None
                    )
                if answers[key]:
                    self._add_edge(source, answers[key], "IMPORTS")

    def _link_inheritance(self) -> dict[str, tuple[str, ...]]:
        """解析内部继承，并记录无法解析到项目节点的外部父类名称。"""
        resolved_bases: dict[str, tuple[str, ...]] = {}
        for class_id, bases in self._class_bases.items():
            node = self.nodes[class_id]
            targets: list[str] = []
            for base in bases:
                answers = self.partitions.answers.setdefault(node.module, {})
                key = ("base", class_id, base)
                if key not in answers:
                    answers[key] = self._resolve_name(
                        node.module, class_id, base, node.line
                    )
                target = answers[key]
                if target is not None:
                    if self.nodes[target].kind == "class":
                        targets.append(target)
                    continue
                root, dot, suffix = base.partition(".")
                imports = self._imports[node.module]
                qualified = (
                    imports[root] + (f".{suffix}" if dot else "")
                    if root in imports
                    else base
                )
                if qualified:
                    self._external_bases.append(_ExternalBase(class_id, qualified))
            resolved_bases[class_id] = tuple(targets)
            for target in targets:
                self._add_edge(class_id, target, "INHERITS")
        return resolved_bases

    def _link_calls(self) -> None:
        """解析普通调用，并同时归并 callable-reference 与 field-access 补充事实。"""
        aliases = {
            (caller, destination): (module, source, line)
            for module, caller, destination, source, line in self._pending_callable_aliases
        }

        def alias_target(module, caller, expr):
            """Resolve a previously assigned callable alias without following cycles.

            Args:
                module: Module containing the caller expression.
                caller: Resolved caller symbol identifier.
                expr: Call expression to resolve through prior assignments.

            Returns:
                Resolved target symbol ID, or None when proof is unavailable.
            """
            if not isinstance(expr, ast.Name):
                return None
            name = expr.id
            seen = set()
            for _ in range(5):
                binding = aliases.get((caller, name))
                if binding is None or name in seen:
                    return None
                seen.add(name)
                source_module, source_name, line = binding
                if line >= expr.lineno:
                    return None
                target = self._resolve_name(source_module, caller, source_name)
                if target is not None and self.nodes[target].kind in {
                    "function",
                    "method",
                    "test",
                }:
                    return target
                name = source_name
            return None

        def binding(module, caller, expr, call):
            """Resolve one call or reuse the matching answer within the verified dependency closure."""
            answers = self.partitions.answers.setdefault(module, {})
            key = (
                "binding",
                caller,
                call,
                expr.lineno,
                expr.col_offset,
                expr.end_lineno,
                expr.end_col_offset,
            )
            if key not in answers:
                target = self._resolve_expr(module, caller, expr)
                if target is None and call:
                    target = alias_target(module, caller, expr)
                answers[key] = target
            return answers[key]

        for module, caller, expr in self._pending_calls:
            target = binding(module, caller, expr, True)
            if target is None:
                self._unresolved_calls_by_source[caller].append(expr)
                continue
            target_node = self.nodes[target]
            constructor = f"{target}.__init__"
            if target_node.kind == "class" and constructor in self.nodes:
                target = constructor
            self._add_edge(caller, target, "CALLS")
            self._resolved_references.append(
                _ResolvedReference(
                    caller,
                    target,
                    expr.lineno,
                    UsageKind.DIRECT_CALL,
                    expr.col_offset + 1,
                )
            )

        for module, caller, expr, kind in self._pending_references:
            target = binding(module, caller, expr, False)
            if target is None or target == caller:
                continue
            if self.nodes[target].kind not in {"class", "function", "method", "test"}:
                continue
            self._resolved_references.append(
                _ResolvedReference(
                    caller, target, expr.lineno, kind, expr.col_offset + 1
                )
            )

        for caller, class_id, field_name, line in self._pending_field_accesses:
            if self._resolve_class_method(class_id, field_name) is not None:
                continue
            self._resolved_field_accesses.append(
                _ResolvedFieldAccess(caller, class_id, field_name, line)
            )

    def _link_overrides(self, resolved_bases: dict[str, tuple[str, ...]]) -> None:
        """根据已解析继承关系建立方法 override 边。"""
        for node_id, node in tuple(self.nodes.items()):
            if node.kind != "method" or not node.owner:
                continue
            class_id = f"{node.module}.{node.owner}" if node.module else node.owner
            if class_id not in resolved_bases:
                continue
            answers = self.partitions.answers.setdefault(node.module, {})
            key = ("overrides", node_id)
            if key not in answers:
                answers[key] = [
                    f"{base_id}.{node.name}"
                    for base_id in resolved_bases[class_id]
                    if f"{base_id}.{node.name}" in self.nodes
                ]
            for target in answers[key]:
                self._add_edge(node_id, target, "OVERRIDES")

    def _resolve_scoped_import(
        self, module: str, caller: str, dotted: str, line: int | None
    ) -> str | None:
        """Resolve only one unshadowed function-body import preceding its use.

        Args:
            module: Source module identity.
            caller: Exact lexical function owner.
            dotted: Imported local name, possibly followed by authored attributes.
            line: Callsite source line, required for import order proof.

        Returns:
            Existing authored symbol, or None if source identity is not proven.
        """
        if line is None:
            return None
        root, dot, suffix = dotted.partition(".")
        entry = self._function_imports.get(caller, {}).get(root)
        if entry is None or entry[1] >= line:
            return None
        candidate = entry[0] + (f".{suffix}" if dot else "")
        return resolve_local_import_symbol(candidate, self._imports, self.nodes)

    def _lexically_bound(self, caller: str, name: str) -> bool:
        """Return whether a function lexical scope owns the name instead of imports.

        A static declaration establishes only local ownership, not a unique
        callable target. If an enclosing function shadows an import, we cannot
        certify that imported target from spelling alone either.
        """
        owner = self.nodes.get(caller)
        if owner is None or owner.kind == "module":
            return False
        scope = owner.qualname
        while scope:
            symbol = f"{owner.module}.{scope}" if owner.module else scope
            if name in self._function_scope_bindings.get(symbol, ()):
                return True
            scope = scope.rpartition(".")[0]
        return False

    def _resolve_name(
        self, module: str, caller: str, name: str, line: int | None = None
    ) -> str | None:
        """按显式 import、词法作用域和模块作用域解析静态名称。"""
        if name in {"self", "cls", "super"}:
            return None
        imports = self._imports[module] if module in self._imports else {}
        root, dot, suffix = name.partition(".")
        scoped = self._resolve_scoped_import(module, caller, name, line)
        if scoped is not None:
            return scoped
        if self._lexically_bound(caller, root):
            # Authored nested declarations have a lexical identity independent
            # of module-level imports. Preserve that compiler-like binding,
            # but never substitute an imported symbol for an ordinary local.
            if not dot and caller in self.nodes:
                scope = self.nodes[caller].qualname
                while scope:
                    candidate = (
                        f"{module}.{scope}.{name}" if module else f"{scope}.{name}"
                    )
                    if candidate in self.nodes and self.nodes[candidate].kind in {
                        "class",
                        "function",
                        "method",
                        "test",
                    }:
                        return candidate
                    scope = scope.rpartition(".")[0]
            return None
        if root in imports:
            import_line = self._import_lines.get(module, {}).get(root)
            rebound_lines = self._module_rebindings.get(module, {}).get(root, ())
            import_is_active = line is None or (
                import_line is not None
                and import_line < line
                and not any(
                    import_line < rebound_line < line for rebound_line in rebound_lines
                )
            )
            if import_is_active:
                candidate = imports[root] + (f".{suffix}" if dot else "")
                resolved = resolve_local_import_symbol(
                    candidate, self._imports, self.nodes
                )
                if resolved is not None:
                    return resolved
        caller_node = self.nodes[caller] if caller in self.nodes else None
        if caller_node is not None and not dot:
            qualname = caller_node.qualname
            while qualname:
                candidate = (
                    f"{module}.{qualname}.{name}" if module else f"{qualname}.{name}"
                )
                if candidate in self.nodes:
                    return candidate
                parent = qualname.rpartition(".")[0]
                if not parent:
                    break
                parent_id = f"{module}.{parent}" if module else parent
                if parent_id in self.nodes and self.nodes[parent_id].kind == "class":
                    break
                qualname = parent
        local = f"{module}.{name}" if module else name
        if local in self.nodes:
            return local
        return None

    def _resolve_class_method(self, class_id: str, method_name: str) -> str | None:
        """沿确定继承边查找类自身或父类方法。"""
        queue: deque[str] = deque([class_id])
        seen = {class_id}
        while queue:
            current = queue.popleft()
            candidate = f"{current}.{method_name}"
            if candidate in self.nodes:
                return candidate
            for base in sorted(self._out.get("INHERITS", {}).get(current, ())):
                if base not in seen:
                    seen.add(base)
                    queue.append(base)
        return None

    def _captured_instance_class(
        self, caller_node: RelationNode, variable: str
    ) -> str | None:
        """Validate a nested closure's actual captured receiver formal.

        A locally rebound variable is not a class instance, even if named self.

        Args:
            caller_node: Nested callable resolved from the same source AST.
            variable: Captured receiver name at the authored call site.

        Returns:
            Bound containing class, or None when lexical evidence is insufficient.
        """
        capturers = {
            outer_id
            for nested_id, outer_id, captured, _line in self._pending_closure_captures
            if nested_id == caller_node.node_id and captured == variable
        }
        if len(capturers) != 1:
            return None
        outer = self.nodes.get(next(iter(capturers)))
        if outer is None or outer.kind != "method":
            return None
        unit = self.snapshot.units.get(outer.path)
        if unit is None or unit.tree is None:
            return None
        outer_method = next(
            (
                node
                for node in ast.walk(unit.tree)
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.lineno == outer.line
                and node.name == outer.name
            ),
            None,
        )
        if outer_method is None:
            return None
        formals = [*outer_method.args.posonlyargs, *outer_method.args.args]
        if not formals or formals[0].arg != variable:
            return None
        if any(
            isinstance(item, ast.Name)
            and item.id == variable
            and isinstance(item.ctx, (ast.Store, ast.Del))
            for statement in outer_method.body
            for item in ast.walk(statement)
        ):
            return None
        outer_class = f"{outer.module}.{outer.owner}" if outer.module else outer.owner
        if outer_class in self.nodes and self.nodes[outer_class].kind == "class":
            return outer_class
        return None

    def _resolve_owned_attribute(
        self,
        module: str,
        caller_node: RelationNode | None,
        parts: list[str],
    ) -> str | None:
        """解析 self/cls/super 属性调用到当前类或确定父类成员。"""
        if caller_node is None or not caller_node.owner:
            return None
        class_id = f"{module}.{caller_node.owner}" if module else caller_node.owner
        # Nested closure may refer to captured instance formal. It must be
        # established by real lexical capture evidence, never a name heuristic.
        if class_id not in self.nodes or self.nodes[class_id].kind != "class":
            recovered = self._captured_instance_class(caller_node, parts[0])
            if recovered is not None:
                class_id = recovered
        if class_id not in self.nodes or self.nodes[class_id].kind != "class":
            return None
        if parts[0] in {"self", "cls"}:
            if len(parts) == 2:
                return self._resolve_class_method(class_id, parts[1])
            candidate = f"{class_id}." + ".".join(parts[1:])
            return candidate if candidate in self.nodes else None
        if parts[0] != "super":
            return None
        for base in self._out.get("INHERITS", {}).get(class_id, ()):
            candidate = f"{base}.{parts[-1]}"
            if candidate in self.nodes:
                return candidate
        return None

    def _resolve_expr(self, module: str, caller: str, expr: ast.expr) -> str | None:
        """解析调用表达式到唯一静态目标；动态目标保持未知。"""
        if isinstance(expr, ast.Name):
            return self._resolve_name(module, caller, expr.id, expr.lineno)
        if not isinstance(expr, ast.Attribute):
            return None
        dotted = _dotted(expr)
        if not dotted:
            return None
        parts = dotted.split(".")
        caller_node = self.nodes[caller] if caller in self.nodes else None
        owned = self._resolve_owned_attribute(module, caller_node, parts)
        if owned is not None:
            return owned
        scoped = self._resolve_scoped_import(module, caller, dotted, expr.lineno)
        if scoped is not None:
            return scoped
        if self._lexically_bound(caller, parts[0]):
            return None
        imports = self._imports[module] if module in self._imports else {}
        if parts[0] not in imports:
            return None
        candidate = ".".join([imports[parts[0]], *parts[1:]])
        return resolve_local_import_symbol(candidate, self._imports, self.nodes)

    def resolve_authored_class(
        self, module: str, caller: str, expression: ast.expr
    ) -> str | None:
        """Resolve a source-bound class in the existing repository symbol graph.

        Args:
            module: Caller module identity.
            caller: Caller symbol identity.
            expression: Explicit authored class or import reference.

        Returns:
            Unique authored class ID, or None for unsupported targets.
        """
        target = self._resolve_expr(module, caller, expression)
        if target is not None:
            return target if self.nodes[target].kind == "class" else None
        # Python packages commonly live under a single authored src/ or sources/
        # root. Resolve imported names only if exactly one source-root identity
        # exists. This is not a basename or unqualified-method guess.
        dotted = _dotted(expression)
        head, _, suffix = dotted.partition(".")
        binding = self._imports[module].get(head) if module in self._imports else None
        if binding is None:
            return None
        candidate = f"{binding}.{suffix}" if suffix else binding
        matches = {
            result
            for prefix in ("src", "sources")
            if (
                result := resolve_local_import_symbol(
                    f"{prefix}.{candidate}", self._imports, self.nodes
                )
            )
            is not None
            and self.nodes[result].kind == "class"
        }
        return next(iter(matches)) if len(matches) == 1 else None

    def resolve_authored_method(self, class_id: str, name: str) -> str | None:
        """Resolve an authored member while preserving ambiguous base dispatch.

        Args:
            class_id: Source-bound receiver class identity.
            name: Requested authored method name.

        Returns:
            Unique declared method ID, or None if ownership is ambiguous.
        """
        own = f"{class_id}.{name}"
        if own in self.nodes:
            return own
        # Explore the complete authored base hierarchy breadth-first. A lone
        # grandparent definition is usable; conflicting nearest definitions
        # remain ambiguous rather than guessing a runtime Python MRO.
        frontier = {class_id}
        visited = {class_id}
        while frontier:
            next_level = {
                base
                for current in frontier
                for base in self._out.get("INHERITS", {}).get(current, ())
                if base not in visited
            }
            if not next_level:
                break
            found = {
                f"{base}.{name}"
                for base in next_level
                if f"{base}.{name}" in self.nodes
            }
            if found:
                return next(iter(found)) if len(found) == 1 else None
            visited.update(next_level)
            frontier = next_level
        return None

    def outgoing(self, node_id: str, kind: str = "CALLS") -> tuple[str, ...]:
        """返回指定关系的稳定排序出边目标。

        Args:
            node_id: 起点节点标识。
            kind: 关系类型，默认 ``CALLS``。

        Returns:
            目标节点标识的稳定排序元组。
        """
        return tuple(sorted(self._out.get(kind, {}).get(node_id, ())))

    def incoming(self, node_id: str, kind: str = "CALLS") -> tuple[str, ...]:
        """返回指定关系的稳定排序入边来源。

        Args:
            node_id: 终点节点标识。
            kind: 关系类型，默认 ``CALLS``。

        Returns:
            来源节点标识的稳定排序元组。
        """
        return tuple(sorted(self._in.get(kind, {}).get(node_id, ())))

    def shortest_path(
        self, source: str, target: str, kind: str = "CALLS"
    ) -> tuple[str, ...]:
        """计算指定单一关系下的最短静态路径。

        Args:
            source: 起点节点标识。
            target: 终点节点标识。
            kind: 关系类型，默认 ``CALLS``。

        Returns:
            含首尾节点的最短路径；不可达时返回空元组。
        """
        if source == target and source in self.nodes:
            return (source,)
        queue: deque[tuple[str, tuple[str, ...]]] = deque([(source, (source,))])
        seen = {source}
        while queue:
            current, path = queue.popleft()
            if len(path) > _MAX_PATH_DEPTH:
                continue
            for target_id in sorted(self._out.get(kind, {}).get(current, ())):
                if target_id == target:
                    return (*path, target_id)
                if target_id not in seen:
                    seen.add(target_id)
                    queue.append((target_id, (*path, target_id)))
        return ()

    def reverse_impact(
        self, node_id: str, kinds: Iterable[str] = ("CALLS",)
    ) -> tuple[str, ...]:
        """计算经确定关系反向依赖指定节点的传递影响集合。

        Args:
            node_id: 被依赖节点标识。
            kinds: 参与反向遍历的关系类型。

        Returns:
            传递依赖节点的稳定排序元组，不包含输入节点本身。
        """
        requested = tuple(kinds)
        queue: deque[str] = deque([node_id])
        seen = {node_id}
        result: set[str] = set()
        while queue:
            current = queue.popleft()
            for kind in requested:
                for source in self._in.get(kind, {}).get(current, ()):
                    if source in seen:
                        continue
                    seen.add(source)
                    result.add(source)
                    queue.append(source)
        return tuple(sorted(result))

    def affected_tests(self, node_id: str) -> tuple[str, ...]:
        """计算应优先运行的保守测试集合。

        Args:
            node_id: 被修改或移除的生产节点标识。

        Returns:
            经静态调用或反向模块 import 关系可达的测试用例节点。该集合只表示 RUN set，
            不表示测试必须被修改。
        """
        affected = {
            node
            for node in self.reverse_impact(node_id)
            if node in self.nodes
            and self.nodes[node].test
            and self.nodes[node].kind == "test"
        }
        if node_id not in self.nodes:
            return tuple(sorted(affected))
        source_node = self.nodes[node_id]
        if source_node.module not in self._module_nodes:
            return tuple(sorted(affected))
        queue: deque[str] = deque([self._module_nodes[source_node.module]])
        seen_modules = set(queue)
        while queue:
            current = queue.popleft()
            for importer in sorted(self._in.get("IMPORTS", {}).get(current, ())):
                if importer in seen_modules:
                    continue
                seen_modules.add(importer)
                queue.append(importer)
                importer_node = self.nodes[importer]
                if importer_node.test:
                    affected.update(self._module_test_nodes[importer_node.module])
        return tuple(sorted(affected))

    def node_for_interface_change(self, change: InterfaceChange) -> str | None:
        """把接口差分映射到唯一关系图节点。

        Args:
            change: 现有接口差分记录。

        Returns:
            唯一匹配的关系节点标识；无法静态唯一解析时返回 ``None``。
        """
        if change.kind == "file":
            candidate = f"module:{change.path}"
            return candidate if candidate in self.nodes else None
        module = _module_name(change.path)
        candidate = f"{module}.{change.symbol}" if module else change.symbol
        if candidate in self.nodes:
            return candidate
        matches = [
            node_id
            for node_id, node in self.nodes.items()
            if node.path == change.path and node.qualname == change.symbol
        ]
        return matches[0] if len(matches) == 1 else None

    def stats(self) -> dict[str, int]:
        """返回节点与各类关系的紧凑统计。

        Returns:
            节点、总边以及各关系类型的数量映射。
        """
        result = {"nodes": len(self.nodes), "edges": len(self.edges)}
        for kind in ("DEFINES", "IMPORTS", "CALLS", "INHERITS", "OVERRIDES"):
            result[kind.lower()] = sum(
                len(items) for items in self._out.get(kind, {}).values()
            )
        return result


def normalized_topology(
    graph: RepositoryRelationGraph,
    dependency_resolver: StaticPythonDependencyResolver | None = None,
    selected_paths: set[str] | frozenset[str] | None = None,
    *,
    quality_config: GuardConfig | None = None,
) -> RepositoryTopology:
    """Project authoritative Python relation facts into the language-neutral topology.

    Supplemental facts exist only in normalized topology and are not inserted into the
    legacy relation-edge set used by existing impact/reachability rules.

    Args:
        graph: Authoritative repository relation graph built from one analysis snapshot.
        dependency_resolver: Optional static resolver for external protocol contracts.
        selected_paths: Optional repository-relative paths for supplemental projections.
        quality_config: 审计规则配置；提供时仅为尚需 Task 正证的 helper 获取异步增强。
            显式图查询省略该参数，继续提供完整的异步证据投影。

    Returns:
        Normalized owners, symbols and typed usage edges for shared quality policy.
    """
    base = project_relation_topology(graph, dependency_resolver)
    from .instance_field_access import instance_field_accesses
    from .constructor_lifecycle import constructor_lifecycle
    from .typed_schema import typed_schema_facts
    from .field_must_flow import field_initialization_facts
    from .typed_consumers import typed_consumer_bindings, typed_consumer_facts
    from .parameter_forwarding import parameter_forwarding_facts
    from .exception_handler_flow import exception_handler_read_facts
    from .side_effect_contracts import side_effect_facts
    from .native_async_usage import deferred_async_usage_facts

    fields, producers = typed_schema_facts(graph.snapshot, base)
    schema_topology = replace(
        base, typed_schema_fields=fields, typed_producers=producers
    )
    field_observations = instance_field_accesses(graph.snapshot, base)
    constructors = constructor_lifecycle(graph.snapshot, base)
    complete = replace(
        schema_topology,
        instance_field_accesses=field_observations,
        constructor_lifecycles=constructors,
    )
    enriched = replace(
        complete,
        typed_consumers=typed_consumer_facts(
            graph.snapshot,
            schema_topology,
            typed_consumer_bindings(graph.snapshot, schema_topology),
        ),
        field_initializations=field_initialization_facts(graph.snapshot, complete),
        parameter_forwardings=parameter_forwarding_facts(graph.snapshot, complete),
        exception_handler_reads=exception_handler_read_facts(
            graph.snapshot, complete, selected_paths
        ),
    )
    # 调度身份不能证明 helper 的业务必要性。异步交付仅由显式图查询消费，
    # 默认审计不为三条 helper 规则启动 Task 模型查询或无模型探针。
    async_calls, async_queries = (
        deferred_async_usage_facts(graph.snapshot, enriched, selected_paths)
        if quality_config is None
        else ((), ())
    )
    return replace(
        enriched,
        # 队列副作用仅供显式图导出使用，当前 QG 没有该投影的消费者。
        side_effects=(
            side_effect_facts(graph.snapshot, enriched)
            if quality_config is None
            else ()
        ),
        deferred_async_calls=async_calls,
        async_usage_queries=async_queries,
    )
