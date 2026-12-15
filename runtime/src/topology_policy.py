from __future__ import annotations

from dataclasses import dataclass, replace

from .config import GuardConfig
from .topology_facts import (
    AsyncUsageQueryFact,
    DeferredAsyncCallFact,
    RepositoryTopology,
    SymbolFact,
    UsageKind,
    Visibility,
)


@dataclass(slots=True, frozen=True)
class HelperUsageEvidence:
    """Describe normalized usage facts shared by helper-fragmentation rules.

    The immutable record keeps direct-call reuse separate from callback/protocol
    consumers so QG001, QG013 and QG168 cannot classify the same symbol differently.
    """

    direct_callers: int
    direct_call_sites: int
    callable_consumers: int
    protocol_edges: int
    visibility: str
    exported: bool
    owner_id: str
    nested: bool = False
    topology_resolution: str = "normalized"
    deferred_async_calls: tuple[DeferredAsyncCallFact, ...] = ()
    independent_task_sites: int = 0
    async_usage_queries: tuple[AsyncUsageQueryFact, ...] = ()

    def as_dict(self) -> dict[str, object]:
        """Return stable report evidence.

        Returns:
            A plain mapping containing the normalized helper-usage facts.
        """
        evidence = {
            "direct_callers": self.direct_callers,
            "direct_call_sites": self.direct_call_sites,
            "callable_consumers": self.callable_consumers,
            "protocol_edges": self.protocol_edges,
            "visibility": self.visibility,
            "exported": self.exported,
            "owner_id": self.owner_id,
            "nested": self.nested,
            "topology_resolution": self.topology_resolution,
        }
        if self.deferred_async_calls or self.async_usage_queries:
            evidence["async_usage"] = async_usage_evidence(
                self.deferred_async_calls, self.async_usage_queries
            )
        if self.independent_task_sites:
            evidence["independent_task_sites"] = self.independent_task_sites
        return evidence


def async_usage_evidence(
    calls: tuple[DeferredAsyncCallFact, ...],
    queries: tuple[AsyncUsageQueryFact, ...] = (),
) -> dict[str, object]:
    """统一报告原生交付和 Task 所有权边界，保留模型适用前提。

    Args:
        calls: 同快照中指向一个 helper 的原生协程构造、交付与 Task 回执。
        queries: 与该目标或交付调用关联的原生查询身份、范围及未闭合原因。

    Returns:
        显式查询的报告数据。受认证回执只支持调度身份，helper 的业务
        必要性仍须审查；body 完成、取消及运行时未被修改分别保持未知。
    """
    scheduled = any(call.task_scheduling for call in calls)
    return {
        "producer": "native_semantics.deferred_async_result_uses",
        "scope": "exact_local_value_id",
        "construction_sites": len(calls),
        "direct_await_sites": sum(
            any(use.kind == "await_operand" for use in call.uses) for call in calls
        ),
        "argument_delivery_sites": sum(
            any(use.kind == "call_argument" for use in call.uses) for call in calls
        ),
        "return_delivery_sites": sum(
            any(use.kind == "procedure_return" for use in call.uses) for call in calls
        ),
        "no_observed_delivery_sites": sum(not call.uses for call in calls),
        "independent_scheduling": "PROVEN" if scheduled else "UNKNOWN",
        **(
            {
                "scheduling_scope": "IF_EXACT_SCHEDULER_CALL_RETURNS_NORMALLY",
                "scheduling_preconditions": ["ACTIVATED_REVIEWED_DEFAULT_EVENT_LOOP"],
                "runtime_modification_excluded": "UNKNOWN",
            }
            if scheduled
            else {}
        ),
        "body_completion": "UNKNOWN",
        "cancellation": "UNKNOWN",
        "policy": "scheduling_does_not_prove_design_necessity"
        if scheduled
        else "delivery_does_not_prove_independent_execution",
        **({"query_coverage": [row.as_dict() for row in queries]} if queries else {}),
        "calls": [
            {
                "caller": call.caller_symbol_id,
                "target": call.target_symbol_id,
                "path": call.path.as_posix(),
                "line": call.line,
                "column": call.column,
                "caller_procedure_id": call.caller_procedure_id,
                "call_site_id": call.call_site_id,
                "value_id": call.value_id,
                "source_sha256": call.source_sha256,
                "target_source_sha256": call.target_source_sha256,
                "uses": [
                    {
                        "kind": use.kind,
                        "point_id": use.point_id,
                        "source_mapping_id": use.source_mapping_id,
                        "evidence_id": use.evidence_id,
                        **(
                            {
                                "consumer_call_site_id": use.consumer_call_site_id,
                                "argument_position": use.argument_position,
                            }
                            if use.kind == "call_argument"
                            else {}
                        ),
                    }
                    for use in call.uses
                ],
                **(
                    {
                        "task_scheduling": [
                            {
                                "producer": "native_semantics.deferred_task_activations",
                                "scope": "IF_EXACT_SCHEDULER_CALL_RETURNS_NORMALLY",
                                "scheduler_call_site_id": task.scheduler_call_site_id,
                                "payload_value_id": task.payload_value_id,
                                "argument_position": task.argument_position,
                                "formal_ordinal": task.formal_ordinal,
                                "alias_event_ids": list(task.alias_event_ids),
                                "model_id": task.model_id,
                                "model_contract_version": task.model_contract_version,
                                "model_content_sha256": task.model_content_sha256,
                                "model_manifest_sha256": task.model_manifest_sha256,
                                "model_configuration_sha256": task.model_configuration_sha256,
                                "provider_model_sha256": task.provider_model_sha256,
                                "toolchain_name": task.toolchain_name,
                                "toolchain_version": task.toolchain_version,
                                "stdlib_module_path": task.stdlib_module_path,
                                "source_scope": task.source_scope,
                                "model_preconditions": list(task.model_preconditions),
                            }
                            for task in call.task_scheduling
                        ]
                    }
                    if call.task_scheduling
                    else {}
                ),
            }
            for call in calls
        ],
    }


def symbol_usage_evidence(
    symbol: SymbolFact, topology: RepositoryTopology
) -> HelperUsageEvidence:
    """Compute normalized reuse evidence for one authored callable.

    Args:
        symbol: Authored symbol being classified.
        topology: Repository ownership/reuse graph for the same source snapshot.

    Returns:
        Direct-call, callable-reference, protocol and visibility evidence.
    """
    direct = topology.incoming(symbol.symbol_id, (UsageKind.DIRECT_CALL,))
    callable_edges = topology.incoming(
        symbol.symbol_id,
        (UsageKind.CALLABLE_REFERENCE, UsageKind.CALLBACK_REGISTRATION),
    )
    protocol = topology.outgoing(
        symbol.symbol_id, (UsageKind.PROTOCOL_HOOK, UsageKind.OVERRIDE)
    )
    calls = tuple(
        call
        for call in topology.deferred_async_calls
        if call.target_symbol_id == symbol.symbol_id
    )
    known_sites = {(call.caller_procedure_id, call.call_site_id) for call in calls}
    known_sites.update(
        (call.caller_procedure_id, use.consumer_call_site_id)
        for call in calls
        for use in call.uses
        if use.kind == "call_argument"
    )
    queries = []
    for query in topology.async_usage_queries:
        targets = tuple(row for row in query.call_targets if row[2] == symbol.symbol_id)
        if not targets and not any(call.path == query.path for call in calls):
            continue
        sites = known_sites | {(procedure, site) for procedure, site, _ in targets}
        procedures = {procedure for procedure, _ in sites}
        queries.append(
            replace(
                query,
                call_targets=targets,
                open_boundaries=tuple(
                    row
                    for row in query.open_boundaries
                    if (
                        (row.caller_procedure_id, row.call_site_id) in sites
                        if row.call_site_id is not None
                        else not row.caller_procedure_id
                        or row.caller_procedure_id in procedures
                    )
                ),
            )
        )
    return HelperUsageEvidence(
        direct_callers=len({edge.source_id for edge in direct}),
        direct_call_sites=len(direct),
        callable_consumers=len({edge.source_id for edge in callable_edges}),
        protocol_edges=len(protocol),
        visibility=symbol.visibility.value,
        exported=symbol.exported,
        owner_id=symbol.owner_id,
        nested=symbol.nested,
        deferred_async_calls=calls,
        async_usage_queries=tuple(queries),
        independent_task_sites=len(
            {
                (call.caller_procedure_id, task.scheduler_call_site_id)
                for call in calls
                for task in call.task_scheduling
            }
        ),
    )


def ephemeral_helper_candidate(
    kind: str,
    name: str,
    lines: int,
    evidence: HelperUsageEvidence,
    config: GuardConfig,
    externally_invoked: bool,
) -> bool:
    """Return whether one callable is a short internal one-shot helper candidate.

    Args:
        kind: Normalized callable kind.
        name: Authored callable name.
        lines: Definition code-line count.
        evidence: Normalized direct/reference/protocol usage facts.
        config: Current helper length and low-use thresholds.
        externally_invoked: Whether source-bound topology proves a framework/protocol hook.

    Returns:
        True only when the callable is internal, short and lacks real reuse evidence.
        独立调度不证明任务层或 helper 有业务必要性，不作为排除条件。
    """
    internal = evidence.nested or evidence.visibility in {
        Visibility.INTERNAL.value,
        Visibility.PRIVATE.value,
    }
    return (
        kind in {"function", "method"}
        and name not in config.ignored_names
        and lines <= config.short_max_lines
        and internal
        and not evidence.exported
        and evidence.direct_callers <= config.low_use_max_calls
        and evidence.direct_call_sites <= config.low_use_max_calls
        and evidence.callable_consumers == 0
        and evidence.protocol_edges == 0
        and not externally_invoked
    )
