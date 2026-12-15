"""Query existing source-bound callback registrations without manufacturing execution.

This is a read-only view of the sole normalized RepositoryTopology. A callable
passed as an argument proves only source registration. The existing
ThreadPoolExecutor provider can additionally establish a possible scheduled
callback, but neither observation proves runtime invocation.
"""

from __future__ import annotations

from .topology_facts import RepositoryTopology, UsageKind


def callback_registration_evidence(
    topology: RepositoryTopology, callback_symbol_id: str
) -> dict[str, object]:
    """Query exact source-registered callback edges for one symbol.

    Args:
        topology: Existing normalized repository graph; this query does not
            open source files, resolve dynamic dispatch or alter graph edges.
        callback_symbol_id: Exact normalized symbol ID, not a lexical name.

    Returns:
        Structured, source-located registrations, the supported scheduling
        evidence, and an explicit UNKNOWN execution verdict.
    """
    symbols = {symbol.symbol_id for symbol in topology.symbols}
    if callback_symbol_id not in symbols:
        return {
            "status": "UNKNOWN",
            "reason": "callback symbol is absent from the analyzed topology",
            "execution_proof": "UNKNOWN",
            "registrations": (),
        }
    scheduled = {
        (edge.source_id, edge.target_id, edge.path, edge.line)
        for edge in topology.edges
        if edge.kind is UsageKind.MAY_CALLBACK
    }
    registrations = sorted(
        (
            edge
            for edge in topology.edges
            if edge.kind is UsageKind.CALLBACK_REGISTRATION
            and edge.target_id == callback_symbol_id
        ),
        key=lambda edge: (edge.path.as_posix(), edge.line, edge.source_id),
    )
    if not registrations:
        return {
            "status": "UNKNOWN",
            "reason": "no source-bound callback registration was resolved; dynamic use remains open",
            "execution_proof": "UNKNOWN",
            "registrations": (),
        }
    rows = tuple(
        {
            "source": edge.source_id,
            "target": edge.target_id,
            "path": edge.path.as_posix(),
            "line": edge.line,
            "binding_proof": "SOURCE_BOUND_MAY",
            "dispatch_proof": (
                "MAY_SCHEDULED"
                if (edge.source_id, edge.target_id, edge.path, edge.line) in scheduled
                else "UNKNOWN"
            ),
            "execution_proof": "UNKNOWN",
        }
        for edge in registrations
    )
    return {
        "status": "SOURCE_BOUND_MAY",
        "reason": "registration is not a runtime invocation",
        "execution_proof": "UNKNOWN",
        "registrations": rows,
    }
