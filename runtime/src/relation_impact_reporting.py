"""Produce relation graph impact summaries and evidence-backed finding decisions.

The repository graph owns resolving relations; this module owns their audit
presentation and preserved-reachability finding reconciliation.
"""

from __future__ import annotations

import ast
import hashlib
from collections import defaultdict
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from .analysis_snapshot import RepositoryAnalysisSnapshot
from .ast_utils import parent_nodes
from .lexical_scope_facts import function_scope_facts
from .policy_common import direct_body_nodes
from .exception_handler_flow import handler_path_outcomes, try_return_contract
from .topology_facts import UsageKind
from .config import is_test_path
from .model import Finding, InterfaceDiffReport

if TYPE_CHECKING:
    from .relation_graph import RepositoryRelationGraph

_MAX_RENDERED_ITEMS = 12


@dataclass(slots=True, frozen=True)
class _InterfaceImpact:
    """保存一个接口变化对应的静态调用方、传递影响和受影响测试。"""

    change: str
    kind: str
    path: str
    symbol: str
    node_id: str
    direct_callers: tuple[str, ...]
    transitive_dependents: tuple[str, ...]
    affected_tests: tuple[str, ...]
    affected_test_files: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        """把接口影响转换为紧凑可序列化事实。

        Returns:
            包含静态 caller、传递依赖和受影响测试数量及样例的映射。
        """
        return {
            "change": self.change,
            "kind": self.kind,
            "path": self.path,
            "symbol": self.symbol,
            "node_id": self.node_id,
            "direct_callers": list(self.direct_callers[:_MAX_RENDERED_ITEMS]),
            "direct_caller_count": len(self.direct_callers),
            "transitive_dependents": list(
                self.transitive_dependents[:_MAX_RENDERED_ITEMS]
            ),
            "transitive_dependent_count": len(self.transitive_dependents),
            "affected_tests": list(self.affected_tests[:_MAX_RENDERED_ITEMS]),
            "affected_test_count": len(self.affected_tests),
            "affected_test_files": list(self.affected_test_files[:_MAX_RENDERED_ITEMS]),
            "affected_test_file_count": len(self.affected_test_files),
            "resolution": "static",
        }


def _changed_symbols(
    base: RepositoryRelationGraph,
    current: RepositoryRelationGraph,
) -> tuple[set[str], set[str], set[str]]:
    """返回 added/removed/modified 节点集合。"""
    base_ids = set(base.nodes)
    current_ids = set(current.nodes)
    added = current_ids - base_ids
    removed = base_ids - current_ids
    modified = {
        node_id
        for node_id in base_ids & current_ids
        if base.nodes[node_id].fingerprint != current.nodes[node_id].fingerprint
    }
    return added, removed, modified


def _preserved_direct_edges(
    base: RepositoryRelationGraph,
    current: RepositoryRelationGraph,
    modified: set[str],
) -> list[dict[str, object]]:
    """找出 BASE 直接调用边消失但 TARGET 传递可达性仍存在的关系。"""
    rows: list[dict[str, object]] = []
    for edge in sorted(
        base.edges, key=lambda item: (item.source, item.target, item.kind)
    ):
        if edge.kind != "CALLS" or edge.source not in modified:
            continue
        if edge.source not in current.nodes or edge.target not in current.nodes:
            continue
        if edge.target in current.outgoing(edge.source, "CALLS"):
            continue
        path = current.shortest_path(edge.source, edge.target, "CALLS")
        if len(path) >= 3:
            rows.append(
                {
                    "source": edge.source,
                    "target": edge.target,
                    "path": list(path),
                    "distance_before": 1,
                    "distance_after": len(path) - 1,
                }
            )
        if len(rows) >= _MAX_RENDERED_ITEMS:
            break
    return rows


def _interface_impacts(
    base: RepositoryRelationGraph,
    current: RepositoryRelationGraph,
    interface_diff: InterfaceDiffReport,
) -> list[_InterfaceImpact]:
    """为新增、修改和删除的函数、方法及类计算静态调用方与影响范围。"""
    impacts: list[_InterfaceImpact] = []
    for change in interface_diff.changes:
        if is_test_path(change.path) or change.kind not in {
            "function",
            "method",
            "class",
        }:
            continue
        graph = base if change.change == "removed" else current
        node_id = graph.node_for_interface_change(change)
        if node_id is None:
            continue
        direct = graph.incoming(node_id, "CALLS")
        dependents = graph.reverse_impact(node_id)
        tests = tuple(
            node
            for node in dependents
            if node in graph.nodes
            and graph.nodes[node].test
            and graph.nodes[node].kind == "test"
        )
        test_files = tuple(sorted({graph.nodes[node].path for node in tests}))
        impacts.append(
            _InterfaceImpact(
                change=change.change,
                kind=change.kind,
                path=change.path,
                symbol=change.symbol,
                node_id=node_id,
                direct_callers=direct,
                transitive_dependents=dependents,
                affected_tests=tests,
                affected_test_files=test_files,
            )
        )
    return impacts


def build_relation_graph_summary(
    base_snapshot: RepositoryAnalysisSnapshot | None,
    current_snapshot: RepositoryAnalysisSnapshot,
    interface_diff: InterfaceDiffReport,
    base_graph: RepositoryRelationGraph | None = None,
    current_graph: RepositoryRelationGraph | None = None,
) -> tuple[
    RepositoryRelationGraph | None,
    RepositoryRelationGraph | None,
    dict[str, object],
]:
    """派生 BASE/TARGET 关系图及面向审计的紧凑差分事实。

    Args:
        base_snapshot: Git 基线快照；无可用 Git 基线时为 ``None``。
        current_snapshot: 当前比较目标的统一仓库快照。
        interface_diff: 已由现有接口审计生成的接口差分。
        base_graph: 可选的已构建基线图；存在时直接复用。
        current_graph: 可选的已构建目标图；存在时直接复用。

    Returns:
        BASE 图、TARGET 图与紧凑关系摘要；缺少 Git 基线时返回两个 ``None`` 和空摘要。
    """
    from .relation_graph import RepositoryRelationGraph

    if base_snapshot is None:
        current = (
            current_graph
            if current_graph is not None
            else RepositoryRelationGraph(current_snapshot)
        )
        return (
            None,
            current,
            {
                "base": "N/A",
                "current": current.stats(),
                "changed_symbols": "N/A",
                "interface_impacts": [],
                "affected_tests": [],
                "affected_test_count": 0,
                "affected_test_nodes": [],
                "affected_test_node_count": 0,
                "preserved_reachability": [],
                "suppressed_direct_edge_findings": [],
            },
        )
    base = (
        base_graph if base_graph is not None else RepositoryRelationGraph(base_snapshot)
    )
    current = (
        current_graph
        if current_graph is not None
        else RepositoryRelationGraph(current_snapshot)
    )
    added, removed, modified = _changed_symbols(base, current)
    changed_production = {
        node_id
        for node_id in (added | modified)
        if node_id in current.nodes and not current.nodes[node_id].test
    }
    affected: set[str] = set()
    for node_id in changed_production:
        affected.update(current.affected_tests(node_id))
    for node_id in removed:
        if node_id in base.nodes and not base.nodes[node_id].test:
            affected.update(base.affected_tests(node_id))
    affected_files = tuple(
        sorted(
            {
                graph.nodes[node_id].path
                for graph in (base, current)
                for node_id in affected
                if node_id in graph.nodes and graph.nodes[node_id].test
            }
        )
    )
    summary: dict[str, object] = {
        "base": base.stats(),
        "current": current.stats(),
        "changed_symbols": {
            "added": sorted(added)[:_MAX_RENDERED_ITEMS],
            "added_count": len(added),
            "removed": sorted(removed)[:_MAX_RENDERED_ITEMS],
            "removed_count": len(removed),
            "modified": sorted(modified)[:_MAX_RENDERED_ITEMS],
            "modified_count": len(modified),
        },
        "preserved_reachability": _preserved_direct_edges(base, current, modified),
        "interface_impacts": [
            item.to_dict() for item in _interface_impacts(base, current, interface_diff)
        ],
        "affected_tests": list(affected_files[:_MAX_RENDERED_ITEMS]),
        "affected_test_count": len(affected_files),
        "affected_test_nodes": sorted(affected)[:_MAX_RENDERED_ITEMS],
        "affected_test_node_count": len(affected),
        "suppressed_direct_edge_findings": [],
    }
    return base, current, summary


_HELPER_QUALITY_CODES = frozenset(
    {"QG001", "QG010", "QG013", "QG021", "QG168", "QG185"}
)


def attach_helper_quality_evidence(
    findings: list[Finding], graph: RepositoryRelationGraph
) -> list[Finding]:
    """用既有关系图和词法事实解释薄层与重复实现，保持原门禁合同。

    同 AST 仅证明结构相似；绑定目标、自由变量、返回和异常责任分别呈现，
    缺少业务合同或动态派发证据时保留 UNKNOWN。
    """
    if not any(row.code in _HELPER_QUALITY_CODES for row in findings):
        return findings
    by_location = defaultdict(list)
    for node in graph.nodes.values():
        if node.kind in {"function", "method", "test"}:
            by_location[f"{node.path}:{node.line}"].append(node.node_id)
    captures = defaultdict(list)
    for nested, outer, name, line in graph.topology_source.closure_captures:
        captures[nested].append({"owner": outer, "name": name, "line": line})
    cache = {}

    def describe(symbol):
        """投影唯一声明的原始调用、依赖及责任观察。"""
        if symbol in cache:
            return cache[symbol]
        node = graph.nodes[symbol]
        declaration = (
            graph.source_callable_declaration(symbol)
            if node.path in graph.snapshot.units
            else None
        )
        if declaration is None:
            row = {"symbol": symbol, "status": "UNKNOWN_DECLARATION"}
        else:
            unit = graph.snapshot.units[node.path]
            bound, loaded, _, _, _ = function_scope_facts(declaration)
            body = direct_body_nodes(declaration)
            refs = graph.source_callable_references(symbol)
            outgoing = graph.outgoing(symbol, "CALLS")
            row = {
                "symbol": symbol,
                "path": node.path,
                "line": node.line,
                "source_sha256": hashlib.sha256(unit.source.encode()).hexdigest(),
                "status": "SOURCE_BOUND_STRUCTURE",
                "owner": node.owner,
                "direct_callees": list(outgoing),
                "direct_callers": list(graph.incoming(symbol, "CALLS")),
                "call_sites": [
                    {
                        "caller": caller,
                        "path": graph.nodes[caller].path,
                        "line": expr.lineno,
                        "column": expr.col_offset + 1,
                        "kind": kind.value,
                    }
                    for caller, expr, kind in refs
                ],
                "unresolved_calls": [
                    {
                        "line": part.line,
                        "column": part.column,
                        "expression": part.callee_expression,
                    }
                    for part in graph.unresolved_source_calls(symbol)
                ],
                "free_name_candidates": sorted(loaded - bound),
                "closure_captures": captures[symbol],
                "decorators": list(node.decorators),
                "async": isinstance(declaration, ast.AsyncFunctionDef),
                "return_expressions": [
                    ast.unparse(part.value) if part.value is not None else None
                    for part in body
                    if isinstance(part, ast.Return)
                ],
                "resource_boundaries": sorted(
                    {
                        type(part).__name__
                        for part in body
                        if isinstance(
                            part,
                            (
                                ast.With,
                                ast.AsyncWith,
                                ast.Try,
                                ast.TryStar,
                                ast.Await,
                                ast.Yield,
                                ast.YieldFrom,
                                ast.Raise,
                            ),
                        )
                    }
                ),
                "runtime_effect_equivalence": "UNKNOWN",
            }
        cache[symbol] = row
        return row

    result = []
    for finding in findings:
        if finding.code not in _HELPER_QUALITY_CODES:
            result.append(finding)
            continue
        evidence = dict(finding.evidence)
        ids = []
        if finding.code == "QG013":
            ids = evidence.get("helpers", [])
        elif finding.code == "QG168":
            ids = evidence.get("chain", [])[1:]
        elif finding.code == "QG021":
            ids = [
                by_location[location][0]
                for location in evidence.get("duplicates", [])
                if len(by_location[location]) == 1
            ]
        elif finding.symbol in graph.nodes:
            ids = [finding.symbol]
        else:
            location = f"{finding.path}:{finding.line}"
            if len(by_location[location]) == 1:
                ids = by_location[location]
        members = [
            describe(symbol) for symbol in dict.fromkeys(ids) if symbol in graph.nodes
        ]
        target_sets = {
            tuple(member["direct_callees"])
            for member in members
            if "direct_callees" in member
        }
        comparison = "UNKNOWN"
        if finding.code == "QG021" and len(target_sets) > 1:
            comparison = "DIFFERENT_OBSERVED_TARGET_SETS"
        elif finding.code == "QG021" and len(members) >= 2:
            comparison = "STRUCTURAL_SIMILARITY_ONLY"
        evidence["helper_quality_contract"] = {
            "scope": "SOURCE_BOUND_STRUCTURE_NOT_RUNTIME_EQUIVALENCE",
            "members": members,
            "duplicate_binding_comparison": comparison,
            "business_responsibility": "UNKNOWN",
            "required_review": [
                "输入输出及失败合同",
                "真实复用、依赖与协议消费者",
                "资源、事务、取消及生命周期",
                "精简是否改变可观察行为",
            ],
        }
        result.append(replace(finding, evidence=evidence))
    return result


def enrich_findings_with_relations(
    findings: list[Finding],
    graph: RepositoryRelationGraph,
    base_graph: RepositoryRelationGraph | None = None,
) -> list[Finding]:
    """为 helper finding 增补关系事实并标记需语义裁决的责任边界。

    Args:
        findings: 现有静态 finding 列表，不删除 QG001/QG010/QG168 本体。
        graph: 当前 TARGET 关系图。
        base_graph: 可选 BASE 关系图，用于区分历史节点与本轮修改节点。

    Returns:
        保留原规则编码并补充 caller/callee/affected-tests 证据的 finding 列表。
    """
    from dataclasses import replace

    enriched: list[Finding] = []
    helper_codes = {"QG001", "QG010", "QG168"}
    for finding in findings:
        if finding.symbol not in graph.nodes or finding.code not in helper_codes:
            enriched.append(finding)
            continue
        node = graph.nodes[finding.symbol]
        callers = graph.incoming(node.node_id, "CALLS")
        callees = graph.outgoing(node.node_id, "CALLS")
        affected_tests = graph.affected_tests(node.node_id)
        evidence = dict(finding.evidence)
        evidence.update(
            {
                "relation_direct_callers": list(callers[:_MAX_RENDERED_ITEMS]),
                "relation_direct_caller_count": len(callers),
                "relation_callees": list(callees[:_MAX_RENDERED_ITEMS]),
                "relation_callee_count": len(callees),
                "relation_affected_tests": list(affected_tests[:_MAX_RENDERED_ITEMS]),
                "relation_affected_test_count": len(affected_tests),
            }
        )
        base_node = (
            base_graph.nodes[node.node_id]
            if base_graph is not None and node.node_id in base_graph.nodes
            else None
        )
        changed = base_node is None or base_node.fingerprint != node.fingerprint
        if (
            finding.code == "QG001"
            and changed
            and len(callers) == 1
            and len(callees) >= 3
        ):
            evidence.update(
                {
                    "semantic_review_required": True,
                    "semantic_review_question": "Q3,Q4",
                    "semantic_review_kind": "single-use-responsibility-boundary",
                    "qg179_exempt": True,
                }
            )
        enriched.append(replace(finding, evidence=evidence))
    return enriched


def attach_failure_consumer_evidence(
    findings: list[Finding], graph: RepositoryRelationGraph
) -> list[Finding]:
    """将异常出口、后续语句及已解析调用方绑定到同一源码证据。

    仅报告当前词法路径和实际返回值消费方式；业务允许的降级、外部调用
    结果及动态派发仍须独立核验。原 Finding 的身份及门禁等级保持不变。
    """
    codes = {"QG007", "QG048", "QG214", "QG215"}
    selected = {row.path for row in findings if row.code in codes}
    if not selected:
        return findings
    units = graph.snapshot.units
    owners = defaultdict(list)
    for node in graph.nodes.values():
        if node.path in selected and node.kind in {"function", "method"}:
            owners[node.path].append(node)
    documents = {}
    call_inventory = {}
    results = []
    for finding in findings:
        if finding.code not in codes or finding.path not in units:
            results.append(finding)
            continue
        unit = units[finding.path]
        if unit.tree is None:
            results.append(finding)
            continue
        if finding.path not in documents:
            parents = parent_nodes(unit.tree)
            handlers = defaultdict(list)
            for part in ast.walk(unit.tree):
                if isinstance(part, ast.ExceptHandler):
                    handlers[part.lineno].append(part)
            documents[finding.path] = (
                parents,
                handlers,
                hashlib.sha256(unit.source.encode()).hexdigest(),
            )
        parents, handlers, digest = documents[finding.path]
        line = finding.evidence.get("handler_line", finding.line)
        matches = handlers.get(line, ())
        if len(matches) != 1 or finding.evidence.get("source_sha256", digest) != digest:
            results.append(finding)
            continue
        handler = matches[0]
        block = parents.get(handler)
        if not isinstance(block, (ast.Try, ast.TryStar)):
            results.append(finding)
            continue
        lexical = block
        while lexical in parents and not isinstance(
            lexical, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
        ):
            lexical = parents[lexical]
        matches = [
            node
            for node in owners[finding.path]
            if isinstance(lexical, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.line == lexical.lineno
            and node.end_line == lexical.end_lineno
        ]
        if len(matches) != 1:
            results.append(finding)
            continue
        owner = matches[0]
        paths = handler_path_outcomes(handler)
        # 只记录同一直接语句序列中的后续位置；finally 或嵌套控制流
        # 可能改变是否执行，因此不据此断言成功后置条件已经满足。
        following = []
        if (
            block in lexical.body
            and not block.finalbody
            and any(path.kind == "fallthrough" for path in paths)
        ):
            for statement in lexical.body[lexical.body.index(block) + 1 :][:4]:
                following.append(
                    {
                        "line": statement.lineno,
                        "kind": type(statement).__name__,
                        "source": (
                            ast.get_source_segment(unit.source, statement) or ""
                        )[:400],
                    }
                )
                if isinstance(
                    statement, (ast.Return, ast.Raise, ast.Break, ast.Continue)
                ):
                    break
        if owner.node_id not in call_inventory:
            callers = []
            for caller, expression, kind in graph.source_callable_references(
                owner.node_id
            ):
                if kind is not UsageKind.DIRECT_CALL:
                    continue
                caller_node = graph.nodes[caller]
                caller_unit = units.get(caller_node.path)
                if caller_unit is None or caller_unit.tree is None:
                    continue
                caller_parents = parent_nodes(caller_unit.tree)
                call = caller_parents.get(expression)
                if not isinstance(call, ast.Call) or call.func is not expression:
                    continue
                value = call
                if isinstance(caller_parents.get(value), ast.Await):
                    value = caller_parents[value]
                use = caller_parents.get(value)
                consumption = (
                    "DISCARDED"
                    if isinstance(use, ast.Expr)
                    else "ASSIGNED"
                    if isinstance(use, (ast.Assign, ast.AnnAssign))
                    and use.value is value
                    else "RETURNED"
                    if isinstance(use, ast.Return)
                    else "CONDITION"
                    if isinstance(use, (ast.If, ast.While)) and use.test is value
                    else "EXPRESSION"
                )
                callers.append(
                    {
                        "symbol": caller,
                        "path": caller_node.path,
                        "line": call.lineno,
                        "column": call.col_offset + 1,
                        "consumption": consumption,
                        "source": ast.get_source_segment(caller_unit.source, call),
                        "source_sha256": hashlib.sha256(
                            caller_unit.source.encode()
                        ).hexdigest(),
                    }
                )
            call_inventory[owner.node_id] = sorted(
                callers, key=lambda row: (row["path"], row["line"], row["column"])
            )
        callers = call_inventory[owner.node_id]
        evidence = dict(finding.evidence)
        evidence["failure_consumer_contract"] = {
            "owner": owner.node_id,
            "source_sha256": digest,
            "handler_line": handler.lineno,
            "try_line": block.lineno,
            "scope": "SOURCE_PATH_CONDITIONAL_OPEN_WORLD",
            "outcomes": sorted({path.kind for path in paths}),
            "post_handler_statements": following,
            "observed_direct_call_sites": len(callers),
            "call_sites": callers[:_MAX_RENDERED_ITEMS],
            "call_sites_truncated": len(callers) > _MAX_RENDERED_ITEMS,
            "business_failure_obligation": "UNKNOWN",
            "return_contract": try_return_contract(lexical, block, handler),
            "issue_group": f"{owner.node_id}:{handler.lineno}",
        }
        results.append(replace(finding, evidence=evidence))
    return results


def attach_business_contract_evidence(
    findings: list[Finding], graph: RepositoryRelationGraph
) -> list[Finding]:
    """统一当前树和基线树的业务合同投影，复用快照自身的关系图。"""
    from .typed_producer_contract import attach_local_producer_evidence

    findings = attach_local_producer_evidence(findings, graph)
    findings = attach_failure_consumer_evidence(findings, graph)
    return attach_helper_quality_evidence(findings, graph)


def suppress_preserved_direct_edge_findings(
    findings: list[Finding],
    graph: RepositoryRelationGraph,
) -> tuple[list[Finding], list[dict[str, object]]]:
    """移除仅因直接边消失产生且已有替代传递路径证明的 QG162 误报。

    Args:
        findings: 当前生产 finding 列表。
        graph: TARGET 关系图，用于验证父类能力是否仍静态可达。

    Returns:
        未被抑制的 findings 与被抑制 QG162 的替代关系路径证据。
    """
    kept: list[Finding] = []
    suppressed: list[dict[str, object]] = []
    for finding in findings:
        if finding.code != "QG162":
            kept.append(finding)
            continue
        source_candidates = [
            node_id
            for node_id, node in graph.nodes.items()
            if node.path == finding.path and node.qualname == finding.symbol
        ]
        if not source_candidates:
            source_candidates = [
                node_id
                for node_id, node in graph.nodes.items()
                if node.path == finding.path and node_id.endswith(f".{finding.symbol}")
            ]
        parent = str(finding.evidence["parent"]) if "parent" in finding.evidence else ""
        method = str(finding.evidence["method"]) if "method" in finding.evidence else ""
        target_candidates = [
            node_id
            for node_id, node in graph.nodes.items()
            if node.kind == "method" and node.qualname.endswith(f"{parent}.{method}")
        ]
        preserved_path: tuple[str, ...] = ()
        source_id = source_candidates[0] if len(source_candidates) == 1 else ""
        target_id = ""
        for candidate in target_candidates if source_id else ():
            path = graph.shortest_path(source_id, candidate, "CALLS")
            if len(path) >= 3:
                preserved_path = path
                target_id = candidate
                break
        if not preserved_path:
            kept.append(finding)
            continue
        suppressed.append(
            {
                "code": "QG162",
                "path": finding.path,
                "symbol": finding.symbol,
                "source": source_id,
                "target": target_id,
                "replacement_path": list(preserved_path),
            }
        )
    return kept, suppressed


def apply_relation_finding_context(
    findings: list[Finding],
    graph: RepositoryRelationGraph | None,
    base_graph: RepositoryRelationGraph | None,
    summary: dict[str, object],
    interface_diff: InterfaceDiffReport,
) -> tuple[list[Finding], dict[str, object]]:
    """把关系图证据安全应用到既有 findings 与报告摘要。

    Args:
        findings: 当前生产 finding 列表。
        graph: TARGET 关系图；无 Git 基线时为 ``None``。
        base_graph: BASE 关系图；无 Git 基线时为 ``None``。
        summary: 当前关系摘要；无 Git 基线时为空映射。
        interface_diff: 既有接口差分，用于生成关系型新增召回候选。

    Returns:
        增强后的 findings 与包含 QG162 抑制路径的关系摘要。无图时原样返回。
    """
    if graph is None:
        return findings, summary
    kept, suppressed = suppress_preserved_direct_edge_findings(findings, graph)
    updated_summary = dict(summary)
    updated_summary["suppressed_direct_edge_findings"] = suppressed
    return enrich_findings_with_relations(kept, graph, base_graph), updated_summary
