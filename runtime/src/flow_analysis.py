"""Finite intraprocedural data-flow analyses over ProcedureFlowIR."""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass

from .flow_ir import ProcedureFlowIR


@dataclass(frozen=True, slots=True)
class ReachingDefinitionsResult:
    """Per-program-point reaching definitions and definition-to-use witnesses.
    各映射以稳定的程序点标识索引。
    """

    dominators: dict[str, frozenset[str]]
    in_definitions: dict[str, frozenset[str]]
    out_definitions: dict[str, frozenset[str]]
    reaching_uses: dict[str, frozenset[str]]


def _predecessors(flow: ProcedureFlowIR) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """从控制流边构建每个程序点的前驱与后继索引。
    Args:
        flow: 已验证的过程控制流事实。

    Returns:
        包含前驱和后继集合的两个索引字典。
    """
    points = {point.point_id for point in flow.points}
    predecessors = {point_id: set() for point_id in points}
    successors = {point_id: set() for point_id in points}
    for edge in flow.cfg_edges:
        predecessors[edge.target_point_id].add(edge.source_point_id)
        successors[edge.source_point_id].add(edge.target_point_id)
    return predecessors, successors


def compute_dominators(flow: ProcedureFlowIR) -> dict[str, frozenset[str]]:
    """Compute classic iterative dominators from the procedure entry point.
    Args:
        flow: 单个过程的控制流图事实。

    Returns:
        按程序点标识索引的支配点集合。
    """
    if not flow.points:
        return {}
    predecessors, _ = _predecessors(flow)
    ordered = sorted(flow.points, key=lambda point: point.ordinal)
    entry = ordered[0].point_id
    all_points = frozenset(predecessors)
    dominators = {point_id: ({point_id} if point_id == entry else set(all_points)) for point_id in all_points}
    changed = True
    while changed:
        changed = False
        for point in ordered[1:]:
            point_id = point.point_id
            preds = predecessors[point_id]
            common = set.intersection(*(dominators[pred] for pred in preds)) if preds else set()
            updated = common | {point_id}
            if updated != dominators[point_id]:
                dominators[point_id] = updated
                changed = True
    return {point_id: frozenset(values) for point_id, values in dominators.items()}


def compute_reaching_definitions(flow: ProcedureFlowIR) -> ReachingDefinitionsResult:
    """Solve forward may-reaching definitions to a fixed point over the CFG.
    Args:
        flow: 单个过程的控制流事实与定义、使用节点。

    Returns:
        各程序点入集、出集及定义使用关联结果。
    """
    if not flow.points:
        return ReachingDefinitionsResult({}, {}, {}, {})
    predecessors, successors = _predecessors(flow)
    ordered = sorted(flow.points, key=lambda point: point.ordinal)
    point_ids = [point.point_id for point in ordered]
    definitions_at: dict[str, set[str]] = defaultdict(set)
    definitions_by_variable: dict[str, set[str]] = defaultdict(set)
    uses_at: dict[str, list] = defaultdict(list)
    definition_variable: dict[str, str] = {}
    for definition in flow.definitions:
        definitions_at[definition.point_id].add(definition.definition_id)
        definitions_by_variable[definition.variable_id].add(definition.definition_id)
        definition_variable[definition.definition_id] = definition.variable_id
    for use in flow.uses:
        uses_at[use.point_id].append(use)

    gen = {point_id: set(definitions_at[point_id]) for point_id in point_ids}
    kill: dict[str, set[str]] = {point_id: set() for point_id in point_ids}
    for point_id, ids in gen.items():
        for definition_id in ids:
            variable_id = definition_variable[definition_id]
            kill[point_id].update(definitions_by_variable[variable_id] - ids)

    in_sets = {point_id: set() for point_id in point_ids}
    out_sets = {point_id: set(gen[point_id]) for point_id in point_ids}
    queue = deque(point_ids)
    queued = set(point_ids)
    while queue:
        point_id = queue.popleft()
        queued.discard(point_id)
        incoming = set().union(*(out_sets[pred] for pred in predecessors[point_id])) if predecessors[point_id] else set()
        outgoing = gen[point_id] | (incoming - kill[point_id])
        if incoming != in_sets[point_id] or outgoing != out_sets[point_id]:
            in_sets[point_id] = incoming
            out_sets[point_id] = outgoing
            for successor in successors[point_id]:
                if successor not in queued:
                    queue.append(successor)
                    queued.add(successor)

    reaching_uses: dict[str, frozenset[str]] = {}
    for point_id, uses in uses_at.items():
        for use in uses:
            reaching_uses[use.use_id] = frozenset(
                definition_id
                for definition_id in in_sets[point_id]
                if definition_variable[definition_id] == use.variable_id
            )
    return ReachingDefinitionsResult(
        dominators=compute_dominators(flow),
        in_definitions={key: frozenset(value) for key, value in in_sets.items()},
        out_definitions={key: frozenset(value) for key, value in out_sets.items()},
        reaching_uses=reaching_uses,
    )


__all__ = ["ReachingDefinitionsResult", "compute_dominators", "compute_reaching_definitions"]
