"""Verify closed literal producers against normalized required TypedDict fields."""

from __future__ import annotations

import ast
import hashlib
from dataclasses import asdict, dataclass, replace
from collections import defaultdict
from typing import TYPE_CHECKING

from .analysis_snapshot import RepositoryAnalysisSnapshot
from .core_rule_contract import CoreQualityRule
from .model import Finding
from .local_material import FindingPartitions
from .topology_facts import (
    RepositoryTopology,
    TypedProducerFact,
    TypedSchemaFieldFact,
    UsageKind,
)

if TYPE_CHECKING:
    from .relation_graph import RepositoryRelationGraph


@dataclass(frozen=True)
class TypedLiteralRuleContext:
    """Bind one declared producer to its unique AST literal and schema fields.

    Bind one producer fact, closed AST dictionary and required schema fields.
    """

    producer: TypedProducerFact
    literal: ast.Dict
    required_fields: dict[str, TypedSchemaFieldFact]


class TypedRequiredLiteralRule(CoreQualityRule[TypedLiteralRuleContext]):
    """QG216: reject a source-bound closed mapping missing required schema keys.

    Evaluate an independently instantiated QG216 against shared typed facts.
    """

    code = "QG216"

    def evaluate(self, context: TypedLiteralRuleContext) -> list[Finding]:
        """Check an exact TypedDict producer literal for missing mandatory keys.

        Args:
            context: Proven schema/producer identity, closed dictionary AST literal
                and required fields resolved from typed topology facts.

        Returns:
            QG216 high-confidence Findings with missing field names and source
            evidence, or none for complete and dynamically unprovable mappings.
        """
        producer = context.producer
        literal = context.literal
        if not all(
            isinstance(key, ast.Constant) and isinstance(key.value, str)
            for key in literal.keys
        ):
            return []
        observed = frozenset(key.value for key in literal.keys)
        missing = sorted(set(context.required_fields) - observed)
        if not missing:
            return []
        return [
            Finding(
                code=self.code,
                severity="error",
                confidence="high",
                path=producer.path.as_posix(),
                line=producer.line,
                column=literal.col_offset,
                symbol=producer.producer_symbol_id,
                message="确定的 TypedDict 生产者字典字面量缺少必需字段："
                + ", ".join(missing),
                suggestion="检查声明与生产者是否属于同一有效契约；修复返回/赋值字面量或调整真实可选字段的 Schema。",
                evidence={
                    "capability": "SOURCE_SCHEMA_TO_CLOSED_LITERAL_PRODUCER",
                    "source_sha256": producer.source_sha256,
                    "schema_symbol_id": producer.schema_symbol_id,
                    "producer_symbol_id": producer.producer_symbol_id,
                    "producer_kind": producer.kind,
                    "schema_field_lines": {
                        name: context.required_fields[name].line for name in missing
                    },
                    "observed_fields": sorted(observed),
                    "missing_required_fields": missing,
                    "status": "CONDITIONAL_PRODUCER_CONTRACT_VIOLATION",
                },
                source="source-bound-typed-producer",
            )
        ]


def _literal_index(tree: ast.Module) -> dict[tuple[int, str], list[ast.Dict]]:
    """Index existing AST literals once by their authored statement location.

    The rule consumes shared source facts and retains stable Finding evidence.
    """
    candidates: dict[tuple[int, str], list[ast.Dict]] = {}
    for node in ast.walk(tree):
        line = getattr(node, "lineno", None)
        if isinstance(node, ast.Return) and isinstance(node.value, ast.Dict):
            candidates.setdefault((line, "OBSERVED_RETURN_LITERAL"), []).append(
                node.value
            )
        elif isinstance(node, ast.AnnAssign) and isinstance(node.value, ast.Dict):
            candidates.setdefault((line, "ANNOTATED_ASSIGNMENT"), []).append(node.value)
    return candidates


def typed_producer_contract_findings(
    snapshot: RepositoryAnalysisSnapshot, topology: RepositoryTopology
) -> list[Finding]:
    """Join TypedDict producer facts with their exact source AST literals.

    Args:
        snapshot: Parsed source units keyed by stable repository-relative path.
        topology: Schema requiredness and typed producer facts with source hashes.

    Returns:
        Sorted QG216 Findings for uniquely matched return/assignment literals;
        unmatched, changed, or unresolved producers are not guessed.
    """
    required: dict[str, dict[str, TypedSchemaFieldFact]] = {}
    for field in topology.typed_schema_fields:
        if field.required:
            required.setdefault(field.schema_symbol_id, {})[field.field] = field
    direct_returns = {
        (row.schema_symbol_id, row.producer_symbol_id)
        for row in topology.typed_producers
        if row.kind == "DECLARED_RETURN"
    }
    ledger = FindingPartitions(
        "typed-producer-rules",
        (
            "typed_producer_contract",
            "topology_facts",
            "typed_schema",
            "model",
            "core_rule_contract",
        ),
        {},
    )
    by_path = defaultdict(list)
    for producer in topology.typed_producers:
        if producer.kind not in {"OBSERVED_RETURN_LITERAL", "ANNOTATED_ASSIGNMENT"}:
            continue
        if (
            producer.kind == "OBSERVED_RETURN_LITERAL"
            and (producer.schema_symbol_id, producer.producer_symbol_id)
            not in direct_returns
        ):
            continue
        fields = required.get(producer.schema_symbol_id)
        if not fields:
            continue
        path = producer.path.as_posix()
        unit = snapshot.units.get(path)
        if unit is None or unit.tree is None:
            continue
        if hashlib.sha256(unit.source.encode()).hexdigest() != producer.source_sha256:
            continue
        by_path[path].append((producer, fields))
    results: list[Finding] = []
    for path, rows in by_path.items():
        inputs = [
            (
                {**asdict(producer), "path": producer.path.as_posix()},
                {
                    name: {**asdict(field), "path": field.path.as_posix()}
                    for name, field in fields.items()
                },
            )
            for producer, fields in rows
        ]
        results.extend(
            ledger.evaluate(
                path,
                inputs,
                lambda: _producer_rule_findings(snapshot.units[path].tree, rows),
            )
        )
    return sorted(
        results, key=lambda finding: (finding.path, finding.line, finding.symbol)
    )


def _producer_rule_findings(
    tree: ast.Module,
    rows: list[tuple[TypedProducerFact, dict[str, TypedSchemaFieldFact]]],
) -> list[Finding]:
    """对失效生产者使用原字面量索引与必需字段规则，不重建解析树。"""
    literals = _literal_index(tree)
    rule = TypedRequiredLiteralRule()
    results = []
    for producer, fields in rows:
        candidates = literals.get((producer.line, producer.kind), [])
        if len(candidates) == 1:
            results.extend(
                rule.evaluate(TypedLiteralRuleContext(producer, candidates[0], fields))
            )
    return results


def normal_literal_fields(
    declaration: ast.FunctionDef | ast.AsyncFunctionDef,
) -> tuple[tuple[int, frozenset[str]], ...]:
    """提取可闭合的同步字典生产者正常出口；动态展开及开放出口保持未知。"""
    from .exception_handler_flow import function_path_outcomes
    from .policy_common import direct_body_nodes

    if not isinstance(declaration, ast.FunctionDef) or any(
        isinstance(part, (ast.Yield, ast.YieldFrom))
        for part in direct_body_nodes(declaration)
    ):
        return ()
    rows = set()
    for path in function_path_outcomes(declaration):
        if path.kind == "propagate":
            continue
        statement = path.statement
        if (
            path.kind != "return"
            or not isinstance(statement, ast.Return)
            or not isinstance(statement.value, ast.Dict)
            or not all(
                isinstance(key, ast.Constant) and isinstance(key.value, str)
                for key in statement.value.keys
            )
        ):
            return ()
        rows.add(
            (statement.lineno, frozenset(key.value for key in statement.value.keys))
        )
    return tuple(sorted(rows, key=lambda row: (row[0], sorted(row[1]))))


def guarded_iterable_output_contracts(
    graph: RepositoryRelationGraph, selected: set[str]
) -> dict[tuple[str, int, int, str, str], dict[str, object]]:
    """连接实际生成器调用、字面键检查与迭代消费者；观察不等同跨调用不变式。"""
    from .policy_common import direct_body_nodes
    from .typed_guard_flow import positive_membership_guards
    from .typed_receiver_graph import declared_builtin_type

    contracts = {}
    for owner in graph.nodes.values():
        if owner.path not in selected:
            continue
        consumer = graph.source_callable_declaration(owner.node_id)
        if consumer is None:
            continue
        unit = graph.snapshot.units[owner.path]
        lexical_nodes = set(direct_body_nodes(consumer))
        for index, loop in enumerate(consumer.body):
            if not isinstance(loop, ast.For) or not isinstance(loop.target, ast.Name):
                continue
            iterator = loop.iter
            between = []
            materialization_line = loop.lineno
            if isinstance(iterator, ast.Name):
                for offset in range(index - 1, -1, -1):
                    statement = consumer.body[offset]
                    if not any(
                        isinstance(part, ast.Name)
                        and part.id == iterator.id
                        and isinstance(part.ctx, (ast.Store, ast.Del))
                        for part in ast.walk(statement)
                    ):
                        continue
                    if (
                        isinstance(statement, ast.Assign)
                        and len(statement.targets) == 1
                        and isinstance(statement.targets[0], ast.Name)
                        and statement.targets[0].id == iterator.id
                    ):
                        iterator = statement.value
                        materialization_line = statement.lineno
                        between = consumer.body[offset + 1 : index]
                    break
            if (
                isinstance(iterator, ast.Call)
                and declared_builtin_type(unit.tree, iterator.func) == "list"
                and len(iterator.args) == 1
                and not iterator.keywords
            ):
                iterator = iterator.args[0]
            if not isinstance(iterator, ast.Call):
                continue
            target = graph.source_unique_call_target(iterator)
            producer = graph.source_callable_declaration(target) if target else None
            if producer is None or not isinstance(producer, ast.FunctionDef):
                continue
            producer_unit = graph.snapshot.units[graph.nodes[target].path]
            parents = graph.source_parents(graph.nodes[target].path)
            yields = [
                part
                for part in direct_body_nodes(producer)
                if isinstance(part, (ast.Yield, ast.YieldFrom))
            ]
            if not yields or not all(
                isinstance(part, ast.Yield) and isinstance(part.value, ast.Name)
                for part in yields
            ):
                continue
            paths = []
            common = None
            for yielded in yields:
                receiver = yielded.value.id
                guards = {}
                branch = yielded
                while branch in parents:
                    parent = parents[branch]
                    if parent is producer:
                        break
                    if isinstance(parent, ast.If) and branch in parent.body:
                        guards.update(
                            positive_membership_guards(parent.test, {receiver})
                        )
                    branch = parent
                keys = {key for _, key in guards}
                common = keys if common is None else common & keys
                paths.append(
                    {
                        "yield_line": yielded.lineno,
                        "receiver": receiver,
                        "membership_guards": {
                            key: line for (_, key), line in guards.items()
                        },
                    }
                )
            if not common:
                continue
            # 只关联同一迭代变量的消费位置；守卫与 yield 之间的 mutation、
            # materialization 后的外部调用和动态派发均保留为未证义务。
            if any(
                isinstance(part, ast.Name)
                and part.id == loop.target.id
                and isinstance(part.ctx, (ast.Store, ast.Del))
                for statement in loop.body
                for part in ast.walk(statement)
                if part in lexical_nodes
            ):
                continue
            for statement in loop.body:
                for call in ast.walk(statement):
                    if not (
                        call in lexical_nodes
                        and isinstance(call, ast.Call)
                        and isinstance(call.func, ast.Attribute)
                        and isinstance(call.func.value, ast.Name)
                        and call.func.value.id == loop.target.id
                        and call.func.attr in {"get", "pop", "setdefault"}
                        and call.args
                        and isinstance(call.args[0], ast.Constant)
                        and call.args[0].value in common
                    ):
                        continue
                    selector = call.args[0].value
                    contracts[
                        (
                            owner.path,
                            call.lineno,
                            call.col_offset + 1,
                            loop.target.id,
                            selector,
                        )
                    ] = {
                        "status": "SOURCE_BOUND_GUARDED_ITERABLE_OBSERVATION",
                        "producer": target,
                        "consumer": owner.node_id,
                        "producer_source_sha256": hashlib.sha256(
                            producer_unit.source.encode()
                        ).hexdigest(),
                        "source_sha256": hashlib.sha256(
                            unit.source.encode()
                        ).hexdigest(),
                        "materialization_line": materialization_line,
                        "loop_line": loop.lineno,
                        "yield_paths": paths,
                        "intervening_call_lines": sorted(
                            {
                                part.lineno
                                for stmt in between
                                for part in ast.walk(stmt)
                                if isinstance(part, ast.Call)
                            }
                        ),
                        "observed_guard_fields": sorted(common),
                        "default_role": "GUARDED_PRODUCER_CANDIDATE",
                        "business_obligation": "UNKNOWN",
                        "unproven_obligation": "核实守卫至 yield、集合物化至实际消费之间的变更和动态绑定；观察本身不证明字段始终存在。",
                    }
    return contracts


def attach_local_producer_evidence(
    findings: list[Finding], graph: RepositoryRelationGraph
) -> list[Finding]:
    """把确定的局部调用正常字典出口连接至同一接收者的字段默认消费。"""
    from .policy_common import direct_body_nodes
    from .protocol_producer_contract import protocol_output_contracts
    from .source_call_contracts import source_parameter_bindings
    from .typed_guard_flow import presence_witnesses

    from .mapping_returns import classify_returns

    findings = list(classify_returns(findings, graph))
    selected = {
        row.path
        for row in findings
        if row.code in {"QG003", "QG004", "QG012", "QG025", "QG026"}
    }
    if not selected:
        return findings
    assignments = defaultdict(dict)
    for node in graph.nodes.values():
        if node.path not in selected or node.kind != "function" or not node.owner:
            continue
        declaration = graph.source_callable_declaration(node.node_id)
        if declaration is None:
            continue
        exits = normal_literal_fields(declaration)
        if not exits:
            continue
        common = frozenset.intersection(*(fields for _, fields in exits))
        if not common:
            continue
        unit = graph.snapshot.units[node.path]
        parents = graph.source_parents(node.path)
        for caller, expression, kind in graph.source_callable_references(node.node_id):
            if (
                kind is not UsageKind.DIRECT_CALL
                or graph.local_callable_binding_gap(node.node_id, expression)
                is not None
            ):
                continue
            call = parents.get(expression)
            if not isinstance(call, ast.Call) or call.func is not expression:
                continue
            assignment = parents.get(call)
            if isinstance(assignment, ast.Assign) and len(assignment.targets) == 1:
                target = assignment.targets[0]
            elif isinstance(assignment, ast.AnnAssign):
                target = assignment.target
            else:
                continue
            if assignment.value is not call or not isinstance(target, ast.Name):
                continue
            consumer = graph.source_callable_declaration(caller)
            if (
                consumer is None
                or assignment not in direct_body_nodes(consumer)
                or any(
                    isinstance(part, (ast.Global, ast.Nonlocal))
                    and target.id in part.names
                    for part in direct_body_nodes(consumer)
                )
            ):
                continue
            binding = source_parameter_bindings(
                declaration, call, unit.source, unit.tree
            )
            if binding["status"] != "COMPLETE":
                continue
            assignments[caller][assignment] = (target.id, common, node.node_id, exits)
    witnesses = defaultdict(dict)
    for caller, rows in assignments.items():
        consumer = graph.source_callable_declaration(caller)
        seeds = {stmt: (row[0], row[1]) for stmt, row in rows.items()}
        receiver_names = {row[0] for row in rows.values()}
        evidence = presence_witnesses(
            consumer, receiver_names, mapping_calls=True, producer_assignments=seeds
        )
        by_origin = {(stmt.lineno, row[0]): row for stmt, row in rows.items()}
        unit = graph.snapshot.units[graph.nodes[caller].path]
        digest = hashlib.sha256(unit.source.encode()).hexdigest()
        for (line, col, receiver, selector), origin in evidence.items():
            row = by_origin.get((-origin, receiver))
            if row is None or selector not in row[1]:
                continue
            witnesses[graph.nodes[caller].path][(line, col + 1, receiver, selector)] = {
                "status": "SOURCE_BOUND_NORMAL_LITERAL_FIELDS",
                "producer": row[2],
                "consumer": caller,
                "source_sha256": digest,
                "assignment_line": -origin,
                "return_shapes": [
                    {"line": ret, "fields": sorted(fields)} for ret, fields in row[3]
                ],
                "common_fields": sorted(row[1]),
                "default_role": "REDUNDANT_ON_NORMAL_PRODUCER_PATH",
                "business_obligation": "UNKNOWN",
            }
    protocol_witnesses = protocol_output_contracts(graph, selected)
    iterable_witnesses = guarded_iterable_output_contracts(graph, selected)
    results = []
    for row in findings:
        evidence = row.evidence
        key = (row.line, row.column, evidence.get("receiver"), evidence.get("selector"))
        witness = (
            witnesses.get(row.path, {}).get(key)
            if row.code in {"QG003", "QG004", "QG012", "QG025", "QG026"}
            else None
        )
        if witness is None and row.code in {"QG003", "QG004", "QG026"}:
            witness = protocol_witnesses.get((row.path, *key))
        if witness is None and row.code in {
            "QG003",
            "QG004",
            "QG012",
            "QG025",
            "QG026",
        }:
            witness = iterable_witnesses.get((row.path, *key))
        results.append(
            replace(row, evidence={**evidence, "producer_output_contract": witness})
            if witness is not None
            else row
        )
    return results
