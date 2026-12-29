"""参数必要性的源码证据投影；调用身份与绑定分别沿现有 Graph 和签名 owner。"""

from __future__ import annotations

import ast
import hashlib
import json
import logging
from collections import defaultdict
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING

from .analysis_snapshot import PythonUnit, RepositoryAnalysisSnapshot
from .exception_handler_flow import function_path_outcomes
from .local_material import unpack_findings
from .relation_partitions import RelationPartitions
from .relation_graph import RepositoryRelationGraph, MAX_PATH_DEPTH
from .model import Finding
from .native_value_origins import NativeOriginsPending
from .config import graph_cache_key
from .policy_common import all_parameters, direct_body_nodes
from .signature_rules import (
    bound_parameter_none_domains,
    closed_parameter_domains,
    observed_parameter_domains,
    default_parameter_use_evidence,
)
from .source_call_contracts import (
    join_none_domains,
    none_identity_test,
    source_value_domain,
    python_source_span,
    source_parameter_bindings,
)
from .typed_receiver_graph import (
    declared_builtin_type,
    declared_parameter_annotation,
    function_binding_writes,
)
from .topology_facts import UsageKind

_WORK_LOG = logging.getLogger("rqg.analysis_work")

if TYPE_CHECKING:
    from .evidence_lookup import GraphQueryResult


class LocalReturnDomains:
    """沿同源 Graph 调用与正常出口传播有限值域，未闭合的行为保持 UNKNOWN。
    跨引用传播只接受已绑定调用与正常出口，未知行为保持 UNKNOWN。
    """

    def __init__(
        self, graph: RepositoryRelationGraph, *, defer_origins: bool = False
    ) -> None:
        """保存本次快照的唯一 Graph，跨引用复用已完成的出口值域。
        Args:
            graph: 当前源码快照对应的关系图。
            defer_origins: 将首次缺失的原生凭证交给批次调度。

        Returns:
            无返回值。
        """
        self.graph = graph
        self.defer_origins = defer_origins
        self.active: set[str] = set()
        self.results: dict[ast.Call, str] = {}
        self.receipts: dict[ast.Name, dict] = {}
        self.active_origins: set[ast.Name] = set()

    def resolve(self, expression: ast.expr, path: str, context=None) -> str:
        """消费现有目标绑定及原生值身份；传播当前调用的已知参数值域。
        Args:
            expression: 待解析的 Python AST 表达式。
            path: 表达式所属的仓库相对源码路径。
            context: 可选的当前调用形参值域解析函数。

        Returns:
            可证明的值域标识；证据不足时返回 UNKNOWN。
        """
        if isinstance(expression, ast.Name):
            contextual = context(expression) if context is not None else "UNKNOWN"
            if contextual != "UNKNOWN":
                return contextual
            parents = self.graph.source_parents(path)
            owner = parents.get(expression)
            while owner is not None and not isinstance(
                owner, (ast.FunctionDef, ast.AsyncFunctionDef)
            ):
                if isinstance(
                    owner,
                    (
                        ast.Lambda,
                        ast.ClassDef,
                        ast.ListComp,
                        ast.SetComp,
                        ast.DictComp,
                        ast.GeneratorExp,
                    ),
                ):
                    return "UNKNOWN"
                owner = parents.get(owner)
            # 参数、全局名称及没有本地赋值的名字不触发原生查询。
            if (
                owner is None
                or not function_binding_writes(owner)[expression.id]
                or expression in self.active_origins
            ):
                return "UNKNOWN"
            if any(
                (
                    isinstance(part, (ast.Global, ast.Nonlocal))
                    and expression.id in part.names
                )
                or (
                    isinstance(part, ast.Name)
                    and part.id in {"locals", "globals", "vars", "eval", "exec"}
                )
                or (
                    isinstance(part, ast.Attribute)
                    and part.attr
                    in {"f_locals", "f_globals", "currentframe", "_getframe"}
                )
                for part in direct_body_nodes(owner)
            ):
                return "UNKNOWN"
            origin = self.graph.native_scalar_origins.lookup(
                path, expression, defer=self.defer_origins
            )
            if origin is None:
                return "UNKNOWN"
            source, receipt = origin
            self.active_origins.add(expression)
            try:
                domain = source_value_domain(
                    source,
                    self.graph.snapshot.units[path].tree,
                    resolve=lambda node: self.resolve(node, path, context),
                    parents=parents,
                )
            finally:
                self.active_origins.remove(expression)
            if domain != "UNKNOWN":
                self.receipts[expression] = receipt
            return domain
        if not isinstance(expression, ast.Call):
            return "UNKNOWN"
        if context is None and expression in self.results:
            return self.results[expression]
        target = self.graph.source_local_call_target(expression)
        if (
            target is None
            or target in self.active
            or len(self.active) >= MAX_PATH_DEPTH
        ):
            return "UNKNOWN"
        declaration = self.graph.source_callable_declaration(target)
        if not isinstance(declaration, ast.FunctionDef) or any(
            isinstance(node, (ast.Yield, ast.YieldFrom))
            for node in direct_body_nodes(declaration)
        ):
            return "UNKNOWN"
        unit = self.graph.snapshot.units[self.graph.nodes[target].path]
        self.active.add(target)
        try:
            binding = source_parameter_bindings(
                declaration,
                expression,
                self.graph.snapshot.units[path].source,
                self.graph.snapshot.units[path].tree,
                resolve=lambda node: self.resolve(node, path, context),
                parents=self.graph.source_parents(path),
            )
            if binding["status"] != "COMPLETE":
                return "UNKNOWN"
            parameters = bound_parameter_none_domains(
                declaration, ({"binding": binding},), {"status": "CLOSED_LOCAL"}
            )
            # 参数重绑定、闭包写入及名字空间观察破坏入口值域的证明。
            writes = function_binding_writes(declaration)
            dynamic = any(
                isinstance(part, ast.Name)
                and isinstance(part.ctx, ast.Load)
                and part.id in {"locals", "globals", "vars", "eval", "exec"}
                for part in ast.walk(declaration)
            )

            body = set(direct_body_nodes(declaration))

            def formal_domain(node: ast.Name) -> str:
                """只向当前真实调用的直接函数体投影未重绑定形参。
                Args:
                    node: 待解析的形参名称 AST 节点。

                Returns:
                    绑定到当前实际实参的值域，无法证明时返回 UNKNOWN。
                """
                if (
                    node in body
                    and node.id in parameters
                    and not dynamic
                    and not writes[node.id]
                ):
                    return parameters[node.id]
                return "UNKNOWN"

            def result_domain(node: ast.expr) -> str:
                """正常出口及其内部调用继续消费本次实际入口值域。
                Args:
                    node: 待解析的 AST 表达式节点。

                Returns:
                    可确定的结果值域，无法确定时返回 UNKNOWN。
                """
                return self.resolve(node, self.graph.nodes[target].path, formal_domain)

            values = []
            for outcome in function_path_outcomes(declaration):
                if outcome.kind == "propagate":
                    continue
                if outcome.kind == "fallthrough":
                    values.append("NONE")
                elif outcome.kind == "return" and isinstance(
                    outcome.statement, ast.Return
                ):
                    value = outcome.statement.value
                    values.append(
                        "NONE"
                        if value is None
                        else source_value_domain(
                            value,
                            unit.tree,
                            resolve=result_domain,
                            parents=self.graph.source_parents(
                                self.graph.nodes[target].path
                            ),
                        )
                    )
                else:
                    values.append("UNKNOWN")
            domain = join_none_domains(values)
            if context is None:
                self.results[expression] = domain
            return domain
        finally:
            self.active.remove(target)


def _local_reference_inventory(
    graph: RepositoryRelationGraph,
    target_id: str,
    declaration: ast.FunctionDef | ast.AsyncFunctionDef,
    domains: LocalReturnDomains | None = None,
) -> tuple[list[dict[str, object]], list[dict[str, object]], dict[str, object]]:
    """消费已解析关系，并核对原词法 owner 中尚未得到去向的名字引用。"""
    target = graph.nodes[target_id]
    unit = graph.snapshot.units[target.path]
    parents = graph.source_parents(target.path)
    owner = parents.get(declaration)
    reasons: set[str] = set()
    calls: list[dict[str, object]] = []
    references: list[dict[str, object]] = []
    observed: set[ast.AST] = set()
    domains = domains if domains is not None else LocalReturnDomains(graph)
    local = isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef))
    if not local:
        reasons.add("public_or_nonlocal_entry_inventory_open")
    if declaration.decorator_list:
        reasons.add("decorated_target")
    for caller, expression, kind in graph.source_callable_references(target_id):
        observed.add(expression)
        caller_node = graph.nodes[caller]
        source = graph.snapshot.units[caller_node.path].source
        gap = graph.local_callable_binding_gap(target_id, expression)
        reference = {
            "caller": caller,
            "path": caller_node.path,
            "kind": kind.value,
            "span": python_source_span(expression),
            "source": ast.get_source_segment(source, expression),
            "binding_gap": gap,
        }
        references.append(reference)
        if gap:
            reasons.add(gap)
        call = parents.get(expression)
        if (
            kind is UsageKind.DIRECT_CALL
            and isinstance(call, ast.Call)
            and call.func is expression
        ):
            binding = (
                source_parameter_bindings(
                    declaration,
                    call,
                    source,
                    unit.tree,
                    resolve=lambda node: domains.resolve(node, caller_node.path),
                    parents=parents,
                )
                if gap is None
                else {"status": "UNKNOWN", "reason": gap, "parameters": []}
            )
            if binding["status"] != "COMPLETE":
                reasons.add("argument_binding_incomplete")
            # 同一实际表达式上已经取得的原生证明与值域共同交付。
            if binding["status"] == "COMPLETE" and domains.receipts:
                receipts = {
                    tuple(python_source_span(part).values()): domains.receipts[part]
                    for part in (*call.args, *(kw.value for kw in call.keywords))
                    if part in domains.receipts
                }
                for row in binding["parameters"]:
                    for actual in row["actuals"]:
                        receipt = receipts.get(tuple(actual["span"].values()))
                        if receipt is not None:
                            actual["native_value_origin"] = receipt
            calls.append(
                {
                    "caller": caller,
                    "path": caller_node.path,
                    "source_sha256": hashlib.sha256(source.encode()).hexdigest(),
                    "span": python_source_span(call),
                    "source": ast.get_source_segment(source, call),
                    "binding_owner": "source_call_contracts.source_function_signature/inspect.Signature.bind",
                    "binding": binding,
                }
            )
        else:
            reasons.add("callable_reference_escapes_or_observes_metadata")
    if local:
        for part in ast.walk(owner):
            if (
                isinstance(part, ast.Name)
                and isinstance(part.ctx, ast.Load)
                and part.id == declaration.name
                and part not in observed
            ):
                reasons.add("unresolved_lexical_reference")
                references.append(
                    {
                        "caller": None,
                        "path": target.path,
                        "kind": "unresolved_reference",
                        "span": python_source_span(part),
                        "source": ast.get_source_segment(unit.source, part),
                        "binding_gap": "unresolved_lexical_reference",
                    }
                )
            if (
                isinstance(part, ast.Name)
                and isinstance(part.ctx, ast.Load)
                and part.id in {"locals", "globals", "vars", "eval", "exec"}
            ):
                reasons.add("dynamic_namespace_or_frame_observation")
            if isinstance(part, ast.Call):
                name = (
                    part.func.id
                    if isinstance(part.func, ast.Name)
                    else (
                        part.func.attr if isinstance(part.func, ast.Attribute) else ""
                    )
                )
                if name in {
                    "locals",
                    "globals",
                    "vars",
                    "eval",
                    "exec",
                    "currentframe",
                    "_getframe",
                }:
                    reasons.add("dynamic_namespace_or_frame_observation")
            if isinstance(part, ast.Attribute) and part.attr in {
                "f_locals",
                "f_globals",
                "currentframe",
                "_getframe",
            }:
                reasons.add("dynamic_namespace_or_frame_observation")
    closure = {
        "status": "OPEN" if reasons else "CLOSED_LOCAL",
        "scope": "lexical_source_references_only",
        "runtime_dispatch": "OPEN_WORLD",
        "open_reasons": sorted(reasons),
        "reference_count": len(references),
        "direct_call_count": len(calls),
        "metadata_consumers": "UNKNOWN" if reasons else "NO_VISIBLE_CONSUMER",
    }
    return calls, references, closure


def _parameter_business_findings(
    declaration, target, source, calls, references, closure
) -> list[Finding]:
    """区分无可见读取与重复供给同一字面量，业务必要性保持独立审查。"""
    if closure["status"] != "CLOSED_LOCAL" or not calls:
        return []
    # 保守保留嵌套函数、默认表达式、闭包及推导式中的同名读取。
    body_names = [
        part
        for statement in declaration.body
        for part in ast.walk(statement)
        if isinstance(part, ast.Name)
    ]
    observed = {
        part.id for part in body_names if isinstance(part.ctx, (ast.Load, ast.Del))
    }
    arguments = [
        *declaration.args.posonlyargs,
        *declaration.args.args,
        *declaration.args.kwonlyargs,
    ]
    bindings = [call["binding"]["parameters"] for call in calls]
    by_parameter = [{row["parameter"]: row for row in rows} for rows in bindings]
    findings = []
    for argument in arguments:
        name = argument.arg
        rows = [binding[name] for binding in by_parameter if name in binding]
        if len(rows) != len(calls) or any(
            row["binding"] != "explicit" or len(row["actuals"]) != 1 for row in rows
        ):
            continue
        values = {row["actuals"][0]["source"] for row in rows}
        literal = None
        if len(values) == 1 and len(rows) >= 2:
            text = next(iter(values))
            if text:
                try:
                    literal = ast.parse(text.strip(), mode="eval").body
                except SyntaxError:
                    literal = None
        if name not in observed:
            kind = "unread_parameter"
            observation = "闭合局部调用的形参没有可见读取或 del 消费"
        elif isinstance(literal, ast.Constant) and type(literal.value) in {
            str,
            int,
            bool,
            float,
            type(None),
        }:
            kind = "fixed_literal_argument"
            observation = "所有已闭合局部调用显式供给同一字面量"
        else:
            continue
        findings.append(
            Finding(
                code="QG145",
                severity="warning",
                confidence="high",
                path=target.path,
                line=argument.lineno,
                column=argument.col_offset + 1,
                symbol=target.qualname,
                message=f"局部参数 {name}：{observation}。",
                suggestion="核实参数的独立业务、配置和公开协议责任；保留真实消费者，只有业务合同允许时才精简签名与调用方。",
                evidence={
                    "parameter": name,
                    "semantic_review_required": True,
                    "semantic_review_question": "Q2,Q6",
                    "semantic_review_kind": kind,
                    "quality_claim": "UNRESOLVED",
                    "capability": "SOURCE_LEXICAL_BINDING",
                    "source_sha256": hashlib.sha256(source.encode()).hexdigest(),
                    "binding_owner": "source_call_contracts.source_function_signature/inspect.Signature.bind",
                    "closure": closure,
                    "calls": calls,
                    "references": references,
                    "visible_read": name in observed,
                    "fixed_literal": ast.unparse(literal)
                    if kind == "fixed_literal_argument"
                    else None,
                    "parameter_removal": "NOT_PROVEN",
                    "configuration_authority": "UNKNOWN",
                    "unproven_obligation": "参数业务用途、实参求值副作用与签名变更责任",
                },
            )
        )
    return findings


def _evaluate_local_default_contracts(
    graph: RepositoryRelationGraph,
    selected_paths: set[str] | frozenset[str] | None = None,
) -> list[Finding]:
    """从同源局部引用及实际绑定生成 QG145、QG247 有界命题。

    Args:
        graph: 当前或基线的既有源码关系图。
        selected_paths: 审计的文件范围；引用闭合仍使用完整图。

    Returns:
        给出局部参数读取、固定供参、默认值未选用和独立非空分支命题；业务必要性由 SEM 裁决。
    """
    targets_by_path = defaultdict(list)
    for ordinal, target in enumerate(graph.nodes.values()):
        if not target.nested or target.kind not in {"function", "method", "test"}:
            continue
        if target.path not in graph.snapshot.units or (
            selected_paths is not None and target.path not in selected_paths
        ):
            continue
        declaration = graph.source_callable_declaration(target.node_id)
        if declaration is None or declaration.decorator_list:
            continue
        if not all_parameters(declaration):
            continue
        targets_by_path[target.path].append((ordinal, target, declaration))

    rows_by_target: dict[int, list[Finding]] = {}
    pending = []

    def flush() -> None:
        """Resume pending targets in request order once their file receipts arrive.

        Returns:
            None. Results retain the original target ordinals.
        """
        if not pending:
            return
        graph.native_scalar_origins.load_many([path for path, _, _ in pending])
        for _, value_domains, targets in pending:
            value_domains.defer_origins = False
            for ordinal, target, declaration in targets:
                rows_by_target[ordinal] = _local_default_contract_rows(
                    graph, target, declaration, value_domains
                )
        pending.clear()

    # Exact local call bindings stay within the lexical owner of this file.
    # Keep domain memos per file, and restore the original target order below.
    for targets in targets_by_path.values():
        value_domains = LocalReturnDomains(graph, defer_origins=True)
        for position, (ordinal, target, declaration) in enumerate(targets):
            try:
                rows_by_target[ordinal] = _local_default_contract_rows(
                    graph, target, declaration, value_domains
                )
            except NativeOriginsPending as demand:
                pending.append((demand.path, value_domains, targets[position:]))
                if len(pending) == 8:
                    flush()
                break
    flush()
    findings = [
        finding
        for ordinal in sorted(rows_by_target)
        for finding in rows_by_target[ordinal]
    ]
    from .configuration_authority import configuration_authority_findings

    return findings + configuration_authority_findings(
        graph,
        selected_paths if selected_paths is not None else set(graph.snapshot.paths),
    )


def _local_default_contract_rows(
    graph: RepositoryRelationGraph,
    target,
    declaration: ast.FunctionDef | ast.AsyncFunctionDef,
    value_domains: LocalReturnDomains,
) -> list[Finding]:
    """Evaluate one target using the original parameter and guard policies."""
    findings = []
    guards = [
        statement
        for statement in direct_body_nodes(declaration)
        if isinstance(statement, ast.If)
        and none_identity_test(statement.test) is not None
    ]
    calls, references, closure = _local_reference_inventory(
        graph, target.node_id, declaration, value_domains
    )
    parameters = {argument.arg: argument for argument in all_parameters(declaration)}
    source = graph.snapshot.units[target.path].source
    findings.extend(
        _parameter_business_findings(
            declaration, target, source, calls, references, closure
        )
    )
    for row in default_parameter_use_evidence(declaration, tuple(calls), closure):
        if row["status"] != "UNSELECTED_DEFAULT":
            continue
        parameter = row["parameter"]
        argument = parameters[parameter]
        findings.append(
            Finding(
                code="QG247",
                severity="warning",
                confidence="high",
                path=target.path,
                line=argument.lineno,
                column=argument.col_offset + 1,
                symbol=target.qualname,
                message=f"局部参数 {parameter} 的默认值未被闭合源码调用选用。",
                suggestion="核实默认值的业务必要性与签名约束；若无必要则同步实际调用与声明，保留参数及合法 None 行为。",
                evidence={
                    **row,
                    "capability": "SOURCE_LEXICAL_BINDING",
                    "binding_owner": "source_call_contracts.source_function_signature/inspect.Signature.bind",
                    "source_sha256": hashlib.sha256(source.encode()).hexdigest(),
                    "closure": closure,
                    "calls": calls,
                    "references": references,
                    "semantic_review_required": True,
                    "semantic_review_question": "Q2,Q6",
                    "semantic_review_kind": "unused_default",
                    "quality_claim": "UNRESOLVED",
                    "unproven_obligation": "默认值业务必要性和合法签名修改范围",
                },
            )
        )
    if not guards:
        return findings
    observations = observed_parameter_domains(declaration, tuple(calls))
    domains = closed_parameter_domains(observations, closure)
    parents = graph.source_parents(target.path)
    for statement in guards:
        test = none_identity_test(statement.test)
        if test is None or test[0].id not in parameters:
            continue
        name = test[0].id
        annotation = declared_parameter_annotation(declaration, test[0], parents)
        if function_binding_writes(declaration)[name]:
            continue
        # 同一形参仍有效的声明与闭合实际值域是两种独立命题。
        declared_non_null = (
            annotation is not None
            and declared_builtin_type(
                graph.snapshot.units[target.path].tree, annotation
            )
            is not None
        )
        actual_non_null = domains[name] == "NON_NONE"
        if any(value in {"NONE", "MAYBE"} for value in observations[name]):
            continue
        if not (declared_non_null or actual_non_null):
            continue
        findings.append(
            Finding(
                code="QG247",
                severity="warning",
                confidence="high",
                path=target.path,
                line=statement.lineno,
                column=statement.col_offset + 1,
                symbol=target.qualname,
                message=(
                    f"局部参数 {name} 的闭合调用均传入非空值。"
                    if actual_non_null
                    else f"局部参数 {name} 声明非空，实际入口是否可传 None 尚未证实。"
                ),
                suggestion="核实声明/实际供参的非空边界及分支业务义务后，精简冗余分支。",
                evidence={
                    "parameter": name,
                    "status": "CLOSED_LOCAL_NON_NONE"
                    if actual_non_null
                    else "DECLARED_NON_NULL_ONLY",
                    "capability": "SOURCE_LEXICAL_BINDING",
                    "binding_owner": "source_call_contracts.source_function_signature/inspect.Signature.bind",
                    "source_sha256": hashlib.sha256(source.encode()).hexdigest(),
                    "closure": closure,
                    "calls": calls,
                    "references": references,
                    "argument_none_domain": domains[name],
                    "declared_non_null": declared_non_null,
                    "guard_span": python_source_span(statement.test),
                    "none_branch": "else" if test[1] else "body",
                    "semantic_review_required": True,
                    "semantic_review_question": "Q2,Q6",
                    "semantic_review_kind": "unreachable_none_guard"
                    if actual_non_null
                    else "declared_non_null_guard",
                    "quality_claim": "UNRESOLVED",
                    "unproven_obligation": "非空合同的业务必要性与合法分支变更范围",
                },
            )
        )
    return findings


def local_default_contract_findings(
    graph: RepositoryRelationGraph,
    selected_paths: set[str] | frozenset[str] | None = None,
) -> list[Finding]:
    """按原 Graph 的新旧依赖闭包复用局部参数合同并合并当前完整发现。
    Args:
        graph: 本次审计的仓库关系图。
        selected_paths: 需审查的仓库相对路径集合，None 表示完整范围。

    Returns:
        QG 参数合同对应的 Finding 列表。
    """
    partitions = RelationPartitions(
        graph.snapshot,
        "local-parameter-contracts",
        extra_identity=(
            repr(sorted(graph.snapshot.selection_policy.items())),
            graph_cache_key(),
            repr(sorted(graph.snapshot.native_project_configs.items())),
        ),
        extra_owners=(
            "evidence_parameters",
            "configuration_authority",
            "native_value_origins",
            "signature_rules",
            "exception_handler_flow",
            "policy_common",
            "state_boundary_rules",
            "model",
        ),
    )
    for module, targets in graph.partitions.dependencies.items():
        partitions.dependencies[module].update(targets)
    # 闭合局部引用必须同文件；仍记录 Graph 实际观测到的双向跨模块依赖，
    # 新增或撤销这些引用时相应合同也失效。
    for target, target_node in graph.nodes.items():
        if not target_node.nested:
            continue
        for caller, _, _ in graph.source_callable_references(target):
            caller_module = graph.nodes[caller].module
            partitions.dependencies[target_node.module].add(caller_module)
    partitions.load()
    paths = [
        path
        for path in graph.snapshot.paths
        if selected_paths is None or path in selected_paths
    ]
    findings = {}
    for path in paths:
        material = partitions.answers.get(partitions.owners[path], {}).get(path)
        decoded = unpack_findings(material)
        if decoded is not None:
            findings[path] = decoded
    dirty = set(paths) - findings.keys()
    if dirty:
        if _WORK_LOG.isEnabledFor(logging.DEBUG):
            _WORK_LOG.debug(
                "Recomputing %s partitions %s",
                "local-parameter-contracts",
                sorted(dirty),
            )
        for path in dirty:
            findings[path] = []
        for item in _evaluate_local_default_contracts(graph, dirty):
            findings[item.path].append(item)
        for path in dirty:
            partitions.answers.setdefault(partitions.owners[path], {})[path] = [
                asdict(item) for item in findings[path]
            ]
        # 原生中断的 UNKNOWN 不持久化为已完成参数合同；旧二进制身份独立分区。
        if not graph.native_scalar_origins.failed:
            partitions.save()
    return [item for path in paths for item in findings[path]]


def source_parameter_document(
    repository: Path,
    native_declarations: GraphQueryResult,
    *,
    symbol: str | None,
    file: str | None,
    line: int | None,
    max_calls: int,
    nested_only: bool = False,
) -> dict[str, object] | None:
    """为既有 Evidence 查询生成带真实快照身份的参数/局部引用证据。

    Args:
        repository: 原生声明查询的同一个源码根。
        native_declarations: 原生 SourceSnapshot/文件清单，负责读前后身份核验。
        symbol: 完整符号或函数名；歧义由同一源码图保留。
        file: 可选仓库相对文件选择。
        line: 可选声明内源码位置。
        max_calls: 返回的最大实际调用数；截断不签闭合。
        nested_only: 原生没有对应声明时，只补公开的 Python 局部源码证据。

    Returns:
        独立 SOURCE 领域的参数证据，不覆盖或升级任何原生 proof/coverage；
        目标不属于已覆盖 Python 源码时返回空。
    """
    from .evidence_lookup import native_source_bytes

    selected = {
        row["path"]
        for row in native_declarations.coverage["files"]
        if row["path"].endswith(".py") and (file is None or row["path"] == file)
    }
    if not selected:
        return None
    sources = native_source_bytes(repository, native_declarations, selected)
    units = {}
    for path, raw in sources.items():
        source = raw.decode("utf-8")
        units[path] = PythonUnit(
            path, source, ast.parse(source, filename=path, type_comments=True)
        )
    graph = RepositoryRelationGraph(
        RepositoryAnalysisSnapshot(
            repository,
            "EVIDENCE_SOURCE_SNAPSHOT",
            units,
        )
    )
    candidates = [
        node
        for node in graph.nodes.values()
        if node.kind in {"function", "method", "test"}
        and (not nested_only or node.nested)
        and (symbol is None or symbol in {node.node_id, node.qualname, node.name})
        and (line is None or node.line <= line <= node.end_line)
    ]
    if symbol is None and line is not None and candidates:
        smallest = min(node.end_line - node.line for node in candidates)
        candidates = [
            node for node in candidates if node.end_line - node.line == smallest
        ]
    if not candidates:
        return None
    if len(candidates) != 1:
        choices = ", ".join(
            f"{node.node_id}@{node.path}:{node.line}" for node in candidates[:12]
        )
        raise ValueError(f"源码参数目标不唯一，请用 --file/--line 限定：{choices}")
    target = candidates[0]
    declaration = graph.source_callable_declaration(target.node_id)
    if declaration is None:
        return None
    calls, references, closure = _local_reference_inventory(
        graph, target.node_id, declaration
    )
    calls.sort(
        key=lambda row: (row["path"], row["span"]["line"], row["span"]["column"])
    )
    references.sort(
        key=lambda row: (row["path"], row["span"]["line"], row["span"]["column"])
    )
    truncated = len(calls) > max_calls
    if truncated:
        closure = {
            **closure,
            "status": "OPEN",
            "open_reasons": sorted(
                {
                    *closure["open_reasons"],
                    "call_inventory_truncated",
                }
            ),
        }
    visible_calls = tuple(calls[:max_calls])
    source = units[target.path].source
    return {
        "schema": "rqg.source.parameter_contract.v1",
        "source_snapshot": native_declarations.snapshot,
        "snapshot_provider_run": native_declarations.provider_run,
        "evidence_authority": "SOURCE_LEXICAL_BINDING",
        "native_target_binding": "UNPROVEN" if nested_only else "NOT_REPLACED",
        "target": {
            "symbol": target.node_id,
            "path": target.path,
            "span": python_source_span(declaration),
            "source_sha256": hashlib.sha256(source.encode()).hexdigest(),
        },
        "calls": visible_calls,
        "references": references,
        "closure": closure,
        "defaults": default_parameter_use_evidence(declaration, visible_calls, closure),
        "truncated": truncated,
        "none_value_domain": "SOURCE_BOUND_ARGUMENTS",
        "actual_argument_none_domains": bound_parameter_none_domains(
            declaration, visible_calls, closure
        ),
        "none_value_domain_scope": (
            "SOURCE_AND_NATIVE_EXACT_VALUE_ORIGINS"
            if any(
                "native_value_origin" in actual
                for call in visible_calls
                for row in call["binding"]["parameters"]
                for actual in row["actuals"]
            )
            else "NATIVE_VALUE_FLOW_NOT_ANALYZED"
        ),
        "rule_publication": "QG247_ENABLED_IN_AUDIT",
    }


def render_source_parameters(document: dict[str, object]) -> str:
    """把公开参数证据显示成可审查表；原始 JSON 保留全部来源与未知理由。

    Args:
        document: 同一源码快照上的参数证据文档。

    Returns:
        Markdown 表及原始 JSON，不把默认未选用写成 None 不可达。
    """
    target = document["target"]
    output = [
        "# Python 局部参数合同证据",
        "",
        f"目标：`{target['symbol']}` @ `{target['path']}:{target['span']['line']}`",
        "",
        "来源为现有源码关系图与参数绑定器；原生目标未证明保持 UNPROVEN。",
        "CLOSED_LOCAL 只描述本词法 owner 的源码引用，运行时派发仍 OPEN_WORLD。",
        "",
        "| 参数 | 实际显式供参 | 实际省略 | 显式 None | 默认值必要性 |",
        "|---|---:|---:|---:|---|",
    ]
    for item in document["defaults"]:
        output.append(
            f"| `{item['parameter']}` | {item['explicit_calls']} | {item['omitted_calls']} "
            f"| {item['explicit_none_calls']} | {item['status']} |"
        )
    output.extend(
        [
            "",
            "默认未选用不证明 None 不可达，也不证明参数本身无用；Evidence 只查询证据，QG247 由 Audit 发布。",
            "",
            "```json",
            json.dumps(document, ensure_ascii=False, indent=2),
            "```",
            "",
        ]
    )
    return "\n".join(output)
