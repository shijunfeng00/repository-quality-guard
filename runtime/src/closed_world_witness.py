"""Validate source-pinned control-flow evidence for local MUST claims."""

from __future__ import annotations

from dataclasses import dataclass
import re

from .graph_utils import strongly_connected_components


@dataclass(frozen=True, slots=True)
class ClosedWorldWitness:
    """A bounded CFG whose every path from entry to an exit reaches one subject.

    The claim is conditional on entering this CFG. Its trusted producer must
    supply the complete graph for the source and provider invocation identified
    below. This validator checks the supplied graph; it does not reconstruct a
    CFG from source or independently prove runtime entry. Unmodelled flow must
    remain without a witness.
    """

    source_sha256: str
    line: int
    column: int
    invocation_digest: str
    entry_node_id: str
    subject_node_id: str
    exit_node_ids: tuple[str, ...]
    node_ids: tuple[str, ...]
    edges: tuple[tuple[str, str], ...]

    def validate_for(
        self, source_sha256: str, line: int, column: int, invocation_digest: str
    ) -> None:
        """Validate source identity and prove that the subject dominates every exit.

        Args:
            source_sha256: SHA-256 of the exact source snapshot.
            line: One-based source line of the operation represented by the subject.
            column: One-based source column of that operation.
            invocation_digest: Content identity of the trusted provider invocation.

        Returns:
            None when the source identity and bounded control-flow proof are valid.

        Raises:
            ValueError: If the source is stale or the graph is incomplete or bypassable.
        """
        if (
            self.source_sha256 != source_sha256
            or self.line != line
            or self.column != column
            or self.invocation_digest != invocation_digest
        ):
            raise ValueError("closed-world witness does not match source evidence")
        if (
            not isinstance(self.source_sha256, str)
            or type(self.line) is not int
            or type(self.column) is not int
            or not isinstance(self.invocation_digest, str)
            or not re.fullmatch(r"[0-9a-f]{64}", self.source_sha256)
            or not re.fullmatch(r"[0-9a-f]{64}", self.invocation_digest)
            or self.line < 1
            or self.column < 1
            or not isinstance(self.entry_node_id, str)
            or not self.entry_node_id
            or not isinstance(self.subject_node_id, str)
            or not self.subject_node_id
            or not isinstance(self.exit_node_ids, tuple)
            or not isinstance(self.node_ids, tuple)
            or not isinstance(self.edges, tuple)
        ):
            raise ValueError(
                "closed-world witness has incomplete source or scope evidence"
            )
        if any(not isinstance(node, str) or not node for node in self.node_ids):
            raise ValueError(
                "closed-world witness node identities must be non-empty strings"
            )
        if any(not isinstance(node, str) or not node for node in self.exit_node_ids):
            raise ValueError(
                "closed-world witness exit identities must be non-empty strings"
            )

        nodes = set(self.node_ids)
        exits = set(self.exit_node_ids)
        if (
            not nodes
            or len(nodes) != len(self.node_ids)
            or not exits
            or len(exits) != len(self.exit_node_ids)
            or self.entry_node_id not in nodes
            or self.subject_node_id not in nodes
            or self.subject_node_id == self.entry_node_id
            or self.subject_node_id in exits
            or not exits.issubset(nodes)
        ):
            raise ValueError("closed-world witness has an invalid node or exit set")
        if any(
            not isinstance(edge, tuple)
            or len(edge) != 2
            or not all(isinstance(node, str) and node for node in edge)
            or edge[0] not in nodes
            or edge[1] not in nodes
            for edge in self.edges
        ) or len(set(self.edges)) != len(self.edges):
            raise ValueError("closed-world witness contains an invalid CFG edge")

        adjacency = {node: set() for node in nodes}
        for source, target in self.edges:
            adjacency[source].add(target)
        reachable = {self.entry_node_id}
        pending = [self.entry_node_id]
        while pending:
            current = pending.pop()
            for target in adjacency[current] - reachable:
                reachable.add(target)
                pending.append(target)
        if (
            reachable != nodes
            or {node for node in nodes if not adjacency[node]} != exits
        ):
            raise ValueError("closed-world witness omits reachable nodes or CFG exits")
        if any(adjacency[node] for node in exits):
            raise ValueError("closed-world witness exit nodes must be terminal")
        if self.subject_node_id not in reachable:
            raise ValueError("closed-world witness subject is unreachable")

        # Removing the subject must disconnect entry from every exit. A cycle in
        # the remaining reachable graph would also permit an infinite bypass.
        before_subject = nodes - {self.subject_node_id}
        pre_reachable = {self.entry_node_id}
        pending = [self.entry_node_id]
        while pending:
            current = pending.pop()
            for target in (adjacency[current] & before_subject) - pre_reachable:
                pre_reachable.add(target)
                pending.append(target)
        if pre_reachable & exits:
            raise ValueError(
                "closed-world witness has an exit path bypassing its subject"
            )

        pre_graph = {node: adjacency[node] & pre_reachable for node in pre_reachable}
        if any(
            len(component) > 1 or any(node in pre_graph[node] for node in component)
            for component in strongly_connected_components(pre_graph)
        ):
            raise ValueError("closed-world witness permits a cycle before its subject")
