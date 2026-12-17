"""将已绑定的框架装饰器注册事实接入现有 Python 拓扑。"""

from __future__ import annotations

import ast
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from .ast_utils import parent_nodes
from .python_dependency_facts import StaticPythonDependencyResolver
from .state_boundary_rules import resolve_lexical_expression_identity
from .topology_facts import (
    OwnerFact,
    OwnerKind,
    SymbolFact,
    UsageEdge,
    UsageKind,
    Visibility,
)

if TYPE_CHECKING:
    from .relation_graph import RepositoryRelationGraph

# 这些是依赖的公开 API 合同，不按用户函数名匹配。
_VALIDATORS = {
    "pydantic.field_validator": "pydantic.functional_validators.field_validator",
    "pydantic.functional_validators.field_validator": "pydantic.functional_validators.field_validator",
    "pydantic.model_validator": "pydantic.functional_validators.model_validator",
    "pydantic.functional_validators.model_validator": "pydantic.functional_validators.model_validator",
}
_MODEL_BASES = frozenset({"pydantic.BaseModel", "pydantic.main.BaseModel"})
_SQL_EVENT_APIS = frozenset(
    {"sqlalchemy.event.listens_for", "sqlalchemy.event.api.listens_for"}
)


def populate_framework_registrations(
    graph: RepositoryRelationGraph,
    resolver: StaticPythonDependencyResolver,
    owners: dict[str, OwnerFact],
    symbols: dict[str, SymbolFact],
    edges: set[UsageEdge],
) -> None:
    """记录装饰器对真实回调的消费，不声称回调必执行或目标运行时有效。
        使用冻结 AST、统一词法绑定及依赖声明；本仓同名包、未知包装器、未解析
        依赖或无已认证模型基类均保留未知。边的位置是实际装饰器，不是函数名。

    Args:
        graph: 本次分析的仓库关系图。
        resolver: 解析静态 Python 依赖声明的解析器。
        owners: 按稳定身份索引的定义所有者。
        symbols: 按稳定身份索引的符号事实。
        edges: 用于接收确认的使用关系边。

    Returns:
        无返回值；将已确认关系写入 edges。
    """
    shadowed = set()
    for source_path in graph.snapshot.paths:
        local = Path(source_path)
        shadowed.update(local.parts[:-1])
        if local.suffix == ".py":
            shadowed.add(local.stem)
    declarations = {
        (node.path, node.line, node.name): node.node_id
        for node in graph.nodes.values()
        if node.kind in {"function", "method"} and node.decorators
    }
    for path in sorted({key[0] for key in declarations}):
        tree = graph.snapshot.units[path].tree
        if tree is None:
            continue
        parents = parent_nodes(tree)
        for node in ast.walk(tree):
            if (
                not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                or not node.decorator_list
            ):
                continue
            symbol_id = declarations.get((path, node.lineno, node.name))
            if symbol_id is None:
                continue
            # 其它未知包装器可能改变注册对象，不能将其当作已认证合同。
            for decorator in node.decorator_list:
                factory = isinstance(decorator, ast.Call)
                identity = resolve_lexical_expression_identity(
                    decorator.func if factory else decorator,
                    decorator, tree, parents, frozenset(),
                )
                # 导入绑定可证明对象交给了外部装饰器。不能据此推断注册成功或函数体执行。
                if (
                    identity
                    and identity.partition(".")[0] not in shadowed
                    and symbol_id in symbols
                    and not symbols[symbol_id].external_decorator_consumer
                ):
                    symbols[symbol_id] = replace(
                        symbols[symbol_id], external_decorator_consumer=True
                    )
                if not factory:
                    continue
                if identity in _VALIDATORS and "pydantic" not in shadowed:
                    owner = parents.get(node)
                    if not isinstance(owner, ast.ClassDef) or not any(
                        resolve_lexical_expression_identity(
                            base, base, tree, parents, frozenset()
                        )
                        in _MODEL_BASES
                        for base in owner.bases
                    ):
                        continue
                    if resolver.resolve_class("pydantic.main.BaseModel") is None:
                        continue
                    fields = {
                        statement.target.id
                        for statement in owner.body
                        if isinstance(statement, ast.AnnAssign)
                        and isinstance(statement.target, ast.Name)
                    }
                    if identity.endswith(".field_validator") and (
                        not decorator.args
                        or not all(
                            isinstance(argument, ast.Constant)
                            and isinstance(argument.value, str)
                            and (argument.value == "*" or argument.value in fields)
                            for argument in decorator.args
                        )
                        or any(
                            keyword.arg == "mode"
                            and (
                                not isinstance(keyword.value, ast.Constant)
                                or keyword.value.value
                                not in {"before", "after", "plain", "wrap"}
                            )
                            for keyword in decorator.keywords
                        )
                    ):
                        continue
                    if identity.endswith(".model_validator") and not any(
                        keyword.arg == "mode"
                        and isinstance(keyword.value, ast.Constant)
                        and keyword.value.value in {"before", "after", "wrap"}
                        for keyword in decorator.keywords
                    ):
                        continue
                    target = _VALIDATORS[identity]
                elif identity in _SQL_EVENT_APIS and "sqlalchemy" not in shadowed:
                    if (
                        len(decorator.args) < 2
                        or not isinstance(decorator.args[1], ast.Constant)
                        or decorator.args[1].value != "connect"
                    ):
                        continue
                    event_contract = resolver.resolve_class(
                        "sqlalchemy.pool.events.PoolEvents"
                    )
                    if (
                        event_contract is None
                        or "connect" not in event_contract.methods
                    ):
                        continue
                    target = "sqlalchemy.event.api.listens_for"
                else:
                    continue
                if any(
                    other is not decorator
                    and resolve_lexical_expression_identity(
                        other,
                        other,
                        tree,
                        parents,
                        frozenset({"classmethod", "staticmethod"}),
                    )
                    not in {"builtins.classmethod", "builtins.staticmethod"}
                    for other in node.decorator_list
                ):
                    continue
                location = resolver.resolve_direct_function(target)
                if location is None:
                    continue
                source, line = location
                module, _, name = target.rpartition(".")
                owner_id = f"external-module:{module}"
                target_id = f"external:{target}"
                owners[owner_id] = OwnerFact(
                    owner_id, "python", OwnerKind.MODULE, source, 1
                )
                symbols[target_id] = SymbolFact(
                    target_id,
                    "python",
                    "function",
                    owner_id,
                    OwnerKind.MODULE,
                    Visibility.PUBLIC,
                    source,
                    line,
                    line,
                    1,
                    name=name,
                    module=module,
                    qualname=target,
                    foreign=True,
                )
                edges.add(
                    UsageEdge(
                        source_id=symbol_id,
                        target_id=target_id,
                        kind=UsageKind.PROTOCOL_HOOK,
                        path=Path(path),
                        line=decorator.lineno,
                        column=decorator.col_offset + 1,
                        confidence="medium",
                    )
                )
