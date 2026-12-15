"""Match explicitly evidenced cross-language interfaces in the sole relation graph.

A matched declaration contract is not a proven runtime invocation. In particular,
name similarity, source syntax and externally supplied contract text cannot prove
an FFI target, network route, callback dispatch or process-local reachability.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from .topology_facts import EvidenceCapability, SourceEvidence

if TYPE_CHECKING:
    from .relation_graph import RepositoryRelationGraph


@dataclass(frozen=True, slots=True)
class InteropEndpoint:
    """One explicit, source-pinned producer or consumer interface declaration.

    The record describes a declared cross-language boundary; it does not prove
    that a runtime call, linker binding or remote transport actually occurs.
    """

    node_id: str
    contract_id: str
    transport: str
    abi: str
    parameters: tuple[str, ...]
    returns: str
    evidence: SourceEvidence

    def __post_init__(self) -> None:
        """Reject incomplete, dynamic or ambiguous interface identities.

        Returns:
            None; invalid endpoint declarations raise ``ValueError``.
        """
        if not isinstance(self.evidence, SourceEvidence) or not isinstance(
            self.parameters, tuple
        ):
            raise ValueError("interop requires typed endpoint source evidence")
        if not all(
            isinstance(value, str)
            for value in (
                self.node_id,
                self.contract_id,
                self.transport,
                self.abi,
                self.returns,
                *self.parameters,
            )
        ):
            raise ValueError("interop identity and types must be strings")
        if (
            not self.node_id
            or not self.contract_id.strip()
            or not self.transport.strip()
            or not self.abi.strip()
            or not self.returns.strip()
            or any(not value.strip() for value in self.parameters)
        ):
            raise ValueError("interop requires explicit identity, ABI and types")


def match_interop_contract(
    graph: RepositoryRelationGraph,
    consumer: InteropEndpoint,
    producer: InteropEndpoint,
) -> dict[str, object]:
    """Validate a source-pinned *declared* interface match, never a proven call.

    A matched link requires two distinct repository symbols, different languages,
    identical explicit interface identities and signature/ABI, and separately
    pinned source evidence. It does not resolve an unverified reflected name,
    dynamic dispatch, network destination or native linker resolution.

    Args:
        graph: Canonical relation graph; its Snapshot is the only source owner.
        consumer: Compiler/source-bound declaration used by the caller.
        producer: Compiler/source-bound declaration offered by the callee.

    Returns:
        Contract matching result, with the runtime execution proof UNKNOWN.
    """
    unknown = {
        "status": "UNKNOWN",
        "contract_id": consumer.contract_id,
        "execution_proof": "UNKNOWN",
        "graph_links": (),
    }
    if consumer.node_id == producer.node_id:
        return {**unknown, "reason": "consumer and producer are not distinct"}
    consumer_node = graph.nodes.get(consumer.node_id)
    producer_node = graph.nodes.get(producer.node_id)
    if consumer_node is None or producer_node is None:
        return {**unknown, "reason": "endpoint is not in the repository graph"}
    units = {
        **graph.snapshot.language_units,
        **graph.snapshot.syntax_candidate_units,
    }
    left = units.get(consumer_node.path)
    right = units.get(producer_node.path)
    if left is None or right is None or left.language == right.language:
        return {**unknown, "reason": "distinct source languages not established"}
    if any(
        node.kind.startswith(("syntax:", "llvm:"))
        for node in (consumer_node, producer_node)
    ):
        return {**unknown, "reason": "syntax-only node has no compiler binding"}
    if (
        consumer.contract_id != producer.contract_id
        or consumer.transport != producer.transport
        or consumer.abi != producer.abi
        or consumer.parameters != producer.parameters
        or consumer.returns != producer.returns
    ):
        return {**unknown, "reason": "explicit interface identity or ABI differs"}
    for endpoint, node, unit in (
        (consumer, consumer_node, left),
        (producer, producer_node, right),
    ):
        evidence = endpoint.evidence
        if (
            not isinstance(evidence.capability, EvidenceCapability)
            or evidence.capability is EvidenceCapability.UNKNOWN
            or evidence.path != Path(node.path)
            or evidence.source_sha256
            != hashlib.sha256(unit.source.encode("utf-8")).hexdigest()
            or evidence.line > unit.source.count("\n") + 1
            or node.fingerprint != evidence.source_sha256[:20]
        ):
            return {**unknown, "reason": "endpoint lacks current source-bound evidence"}
    key = (consumer.node_id, producer.node_id)
    record = (consumer, producer)
    previously_recorded = graph.interop_contracts.get(key)
    if previously_recorded is not None and previously_recorded != record:
        return {**unknown, "reason": "conflicting interface evidence for this link"}
    # The Graph owner commits the already validated record and edge atomically.
    return {
        "status": "SOURCE_BOUND_MAY",
        "contract_id": consumer.contract_id,
        "execution_proof": "UNKNOWN",
        "graph_links": ((consumer.node_id, producer.node_id),),
    }
