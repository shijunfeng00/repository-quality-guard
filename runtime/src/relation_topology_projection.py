"""把共享 Python 关系事实投影为基础 RepositoryTopology，不承担后续语义增强。"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING

from .python_dependency_facts import StaticPythonDependencyResolver
from .topology_facts import (
    OwnerFact,
    OwnerKind,
    RelationNode,
    RepositoryTopology,
    SymbolFact,
    UsageEdge,
    UsageKind,
    Visibility,
)

if TYPE_CHECKING:
    from .relation_graph import RepositoryRelationGraph, TopologyProjectionSource


def _normalized_visibility(name: str, private: bool) -> Visibility:
    """把 Python 命名和访问证据映射为共享可见性事实。"""
    if name.startswith("__") and not name.endswith("__"):
        return Visibility.PRIVATE
    if private:
        return Visibility.INTERNAL
    return Visibility.PUBLIC


def _project_authored_topology(
    graph: RepositoryRelationGraph, source: TopologyProjectionSource
) -> tuple[dict[str, OwnerFact], dict[str, SymbolFact]]:
    """投影源码中的模块、类和函数事实，不添加后续增强关系。"""
    module_nodes = dict(source.module_nodes)
    explicit_exports = dict(source.explicit_exports)
    owner_map: dict[str, OwnerFact] = {}
    symbol_map: dict[str, SymbolFact] = {}
    for node_id, node in graph.nodes.items():
        if node.kind == "module":
            owner_map[node_id] = OwnerFact(
                owner_id=node_id,
                language="python",
                kind=OwnerKind.MODULE,
                path=Path(node.path),
                line=1,
            )
            continue

        module_owner = module_nodes[node.module]
        lexical_owner = (
            f"{node.module}.{node.owner}" if node.module and node.owner else node.owner
        )
        if lexical_owner in graph.nodes and graph.nodes[lexical_owner].kind == "class":
            owner_id = lexical_owner
            owner_kind = OwnerKind.CLASS
        elif node.nested and lexical_owner:
            owner_id = lexical_owner
            owner_kind = OwnerKind.UNKNOWN
        else:
            owner_id = module_owner
            owner_kind = OwnerKind.MODULE

        normalized_kind = (
            "function" if node.nested and node.kind == "method" else node.kind
        )
        symbol_map[node_id] = SymbolFact(
            symbol_id=node_id,
            language="python",
            kind=normalized_kind,
            owner_id=owner_id,
            owner_kind=owner_kind,
            visibility=_normalized_visibility(node.name, node.private),
            path=Path(node.path),
            line=node.line,
            end_line=node.end_line,
            lines=node.lines,
            parameter_count=node.parameter_count,
            name=node.name,
            module=node.module,
            qualname=node.qualname,
            decorators=node.decorators,
            bases=node.bases,
            exported=(not node.owner and node.name in explicit_exports[node.module]),
            nested=node.nested,
            test=node.test,
            fingerprint=node.fingerprint,
        )
        if node.kind == "class":
            owner_map[node_id] = OwnerFact(
                owner_id=node_id,
                language="python",
                kind=OwnerKind.CLASS,
                path=Path(node.path),
                line=node.line,
            )
    return owner_map, symbol_map


def _project_legacy_topology_edges(
    graph: RepositoryRelationGraph,
) -> set[UsageEdge]:
    """把既有关系图边投影为统一使用关系类型。"""
    legacy_kinds = {
        "IMPORTS": UsageKind.DEPENDENCY,
        "INHERITS": UsageKind.INHERITANCE,
        "OVERRIDES": UsageKind.OVERRIDE,
    }
    result: set[UsageEdge] = set()
    for edge in graph.edges:
        if edge.kind not in legacy_kinds:
            continue
        source = graph.nodes[edge.source]
        result.add(
            UsageEdge(
                source_id=edge.source,
                target_id=edge.target,
                kind=legacy_kinds[edge.kind],
                path=Path(source.path),
                line=source.line,
            )
        )
    return result


def _populate_external_protocols(
    graph: RepositoryRelationGraph,
    source: TopologyProjectionSource,
    dependency_resolver: StaticPythonDependencyResolver,
    owner_map: dict[str, OwnerFact],
    symbol_map: dict[str, SymbolFact],
    edges: set[UsageEdge],
) -> None:
    """补充已由静态依赖解析器确认的外部继承与协议钩子关系。"""
    methods_by_owner: dict[str, list[RelationNode]] = defaultdict(list)
    for node in graph.nodes.values():
        if node.kind == "method":
            owner_id = f"{node.module}.{node.owner}" if node.module else node.owner
            methods_by_owner[owner_id].append(node)

    for external_base in source.external_bases:
        external = dependency_resolver.resolve_class(external_base.qualified_name)
        if external is None:
            continue
        class_node = graph.nodes[external_base.class_id]
        external_class_id = f"external:{external.qualified_name}"
        external_module = external.qualified_name.rpartition(".")[0]
        external_owner_id = f"external-module:{external_module}"
        owner_map[external_owner_id] = OwnerFact(
            owner_id=external_owner_id,
            language="python",
            kind=OwnerKind.MODULE,
            path=external.source,
            line=1,
        )
        symbol_map[external_class_id] = SymbolFact(
            symbol_id=external_class_id,
            language="python",
            kind="class",
            owner_id=external_owner_id,
            owner_kind=OwnerKind.MODULE,
            visibility=Visibility.PUBLIC,
            path=external.source,
            line=external.line,
            end_line=external.line,
            lines=1,
            name=external.qualified_name.rpartition(".")[2],
            module=external_module,
            qualname=external.qualified_name,
            foreign=True,
        )
        edges.add(
            UsageEdge(
                source_id=external_base.class_id,
                target_id=external_class_id,
                kind=UsageKind.INHERITANCE,
                path=Path(class_node.path),
                line=class_node.line,
                confidence=external.confidence,
            )
        )
        external_methods = frozenset(external.methods)
        # ``ast.NodeVisitor.visit`` 按运行时节点类型分派 ``visit_<NodeType>``。
        # 即使基类没有逐个声明这些方法，它们仍是协议实现；
        # 只有已解析的标准库 AST 所有者能够建立此协议边。
        ast_visitor = external.qualified_name in {
            "ast.NodeVisitor",
            "ast.NodeTransformer",
        }
        for method in methods_by_owner[external_base.class_id]:
            if method.name not in external_methods and not (
                ast_visitor
                and method.name.startswith("visit_")
                and len(method.name) > len("visit_")
            ):
                continue
            external_method_id = f"external:{external.qualified_name}.{method.name}"
            symbol_map[external_method_id] = SymbolFact(
                symbol_id=external_method_id,
                language="python",
                kind="method",
                owner_id=external_class_id,
                owner_kind=OwnerKind.CLASS,
                visibility=Visibility.PUBLIC,
                path=external.source,
                line=external.line,
                end_line=external.line,
                lines=1,
                name=method.name,
                module=external_module,
                qualname=f"{external.qualified_name}.{method.name}",
                foreign=True,
            )
            edges.add(
                UsageEdge(
                    source_id=method.node_id,
                    target_id=external_method_id,
                    kind=UsageKind.PROTOCOL_HOOK,
                    path=Path(method.path),
                    line=method.line,
                    confidence=external.confidence,
                )
            )


def _populate_local_reuse_facts(
    graph: RepositoryRelationGraph,
    source: TopologyProjectionSource,
    symbol_map: dict[str, SymbolFact],
    edges: set[UsageEdge],
) -> None:
    """投影关系图已解析的可调用引用、状态访问和词法捕获事实。"""
    for reference in source.references:
        caller = graph.nodes[reference.source]
        edges.add(
            UsageEdge(
                source_id=reference.source,
                target_id=reference.target,
                kind=reference.kind,
                path=Path(caller.path),
                line=reference.line,
                column=reference.column,
            )
        )

    for access in source.field_accesses:
        caller = graph.nodes[access.source]
        owner = graph.nodes[access.class_id]
        field_id = f"field:{access.class_id}.{access.field_name}"
        symbol_map[field_id] = SymbolFact(
            symbol_id=field_id,
            language="python",
            kind="field",
            owner_id=access.class_id,
            owner_kind=OwnerKind.CLASS,
            visibility=_normalized_visibility(
                access.field_name, access.field_name.startswith("_")
            ),
            path=Path(caller.path),
            line=access.line,
            end_line=access.line,
            lines=1,
            name=access.field_name,
            module=owner.module,
            qualname=f"{owner.qualname}.{access.field_name}",
        )
        edges.add(
            UsageEdge(
                source_id=access.source,
                target_id=field_id,
                kind=UsageKind.FIELD_ACCESS,
                path=Path(caller.path),
                line=access.line,
            )
        )

    for source_id, outer_id, name, line in source.closure_captures:
        nested = graph.nodes[source_id]
        outer = graph.nodes[outer_id]
        binding_id = f"binding:{outer_id}:{name}"
        symbol_map[binding_id] = SymbolFact(
            symbol_id=binding_id,
            language="python",
            kind="binding",
            owner_id=outer_id,
            owner_kind=OwnerKind.UNKNOWN,
            visibility=Visibility.INTERNAL,
            path=Path(outer.path),
            line=outer.line,
            end_line=outer.line,
            lines=1,
            name=name,
            module=outer.module,
            qualname=f"{outer.qualname}:{name}",
        )
        edges.add(
            UsageEdge(
                source_id=source_id,
                target_id=binding_id,
                kind=UsageKind.CLOSURE_CAPTURE,
                path=Path(nested.path),
                line=line,
            )
        )


def project_relation_topology(
    graph: RepositoryRelationGraph,
    dependency_resolver: StaticPythonDependencyResolver | None = None,
) -> RepositoryTopology:
    """从权威关系图的公开事实构造稳定排序的基础拓扑。

    Args:
        graph: 同一分析快照产生的节点、边和不可变 topology_source 事实。
        dependency_resolver: 可选的静态依赖解析器，用于外部继承与协议钩子。

    Returns:
        包含源码所有者、符号、引用、字段、捕获和已认证调用关系的基础拓扑；
        typed_schema、字段生命周期及异步等增强由原 normalized_topology 编排。
    """
    source = graph.topology_source
    owner_map, symbol_map = _project_authored_topology(graph, source)
    edges = _project_legacy_topology_edges(graph)
    _populate_local_reuse_facts(graph, source, symbol_map, edges)
    from .typed_receiver_graph import typed_receiver_projection

    receiver_edges, member_contracts = typed_receiver_projection(graph)
    edges.update(receiver_edges)
    from .executor_dispatch_edges import executor_dispatch_edges

    edges.update(executor_dispatch_edges(graph, edges))
    if dependency_resolver is not None:
        _populate_external_protocols(
            graph, source, dependency_resolver, owner_map, symbol_map, edges
        )
        from .framework_registration import populate_framework_registrations

        populate_framework_registrations(
            graph, dependency_resolver, owner_map, symbol_map, edges
        )
    return RepositoryTopology(
        symbols=tuple(sorted(symbol_map.values(), key=lambda item: item.symbol_id)),
        owners=tuple(sorted(owner_map.values(), key=lambda item: item.owner_id)),
        contracts=member_contracts,
        edges=tuple(
            sorted(
                edges,
                key=lambda item: (
                    item.path.as_posix(),
                    item.line,
                    item.source_id,
                    item.target_id,
                    item.kind,
                    item.column,
                ),
            )
        ),
    )
