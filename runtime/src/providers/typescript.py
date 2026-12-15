"""Lower existing TypeScript Compiler API facts into the shared procedure Flow IR."""

from __future__ import annotations

from collections.abc import Mapping
import hashlib
from pathlib import Path
from typing import Any

from ..analysis_snapshot import RepositoryAnalysisSnapshot
from ..flow_ir import (
    FLOW_IR_SCHEMA_VERSION,
    BasicBlock,
    CFGEdge,
    CFGEdgeKind,
    CallSite,
    Definition,
    Procedure,
    ProcedureFlowIR,
    ProgramPoint,
    SemanticGap,
    Use,
    stable_flow_id,
)
from ..topology_facts import EvidenceCapability, SourceEvidence

_PROVIDER = "typescript-compiler-api"
_SCRIPT_LANGUAGES = {"javascript", "typescript"}


def _script_symbol_id(script: Mapping[str, Any], definition: Mapping[str, Any]) -> str:
    """Return the same source identity used by the normalized script topology."""
    name = definition["name"]
    position = (
        f"{definition['line']}:{definition['column']}"
        if name.startswith("<anonymous@")
        else str(definition["line"])
    )
    return (
        f"{script['language']}:symbol:{script['path']}:"
        f"{definition['qualname']}@{position}"
    )


class TypeScriptFlowProvider:
    """Project one already-parsed TypeScript file into source-pinned procedures."""

    def __init__(
        self,
        script: Mapping[str, Any],
        symbol_ids: Mapping[tuple[str, int, int], str],
        source_sha256_by_path: Mapping[str, str],
    ) -> None:
        self.script = script
        self.symbol_ids = symbol_ids
        self.source_sha256_by_path = source_sha256_by_path
        self.path = script["path"]
        self.source_sha256 = script["source_sha256"]
        self.provider_version = script["provider_version"]
        self.toolchain_id = script["toolchain_id"]
        self.invocation_digest = script["invocation_digest"]

    def _evidence(
        self,
        line: int,
        column: int,
        capability: EvidenceCapability = EvidenceCapability.SOURCE_BOUND_MAY,
        unknown_reason: str = "",
    ) -> SourceEvidence:
        return SourceEvidence(
            path=Path(self.path),
            line=line,
            column=column,
            source_sha256=self.source_sha256,
            provider=_PROVIDER,
            provider_version=self.provider_version,
            toolchain_id=self.toolchain_id,
            invocation_digest=self.invocation_digest,
            capability=capability,
            unknown_reason=unknown_reason,
        )

    def _variable_id(self, binding: Mapping[str, Any]) -> str:
        if binding["path"] not in self.source_sha256_by_path:
            raise ValueError(
                "TypeScript binding is missing from the shared parser fact batch"
            )
        source_sha256 = self.source_sha256_by_path[binding["path"]]
        return stable_flow_id(
            "variable",
            binding["path"],
            source_sha256,
            str(binding["line"]),
            str(binding["column"]),
            binding["name"],
        )

    def _build_procedure(self, definition: Mapping[str, Any]) -> ProcedureFlowIR | None:
        flow = definition["flow"]
        if not flow["has_body"]:
            return None

        symbol_id = _script_symbol_id(self.script, definition)
        procedure_id = stable_flow_id(
            "procedure", symbol_id, self.source_sha256
        )
        point_ids: dict[int, str] = {}
        points: list[ProgramPoint] = []
        blocks: list[BasicBlock] = []
        point_evidence: dict[int, SourceEvidence] = {}
        for point in flow["points"]:
            ordinal = point["ordinal"]
            evidence = self._evidence(point["line"], point["column"])
            point_id = stable_flow_id(
                "program_point",
                procedure_id,
                str(ordinal),
                str(point["line"]),
                str(point["column"]),
                point["kind"],
            )
            point_ids[ordinal] = point_id
            point_evidence[ordinal] = evidence
            points.append(
                ProgramPoint(point_id, procedure_id, ordinal, evidence)
            )
            blocks.append(
                BasicBlock(
                    stable_flow_id("basic_block", procedure_id, point_id),
                    procedure_id,
                    (point_id,),
                    evidence,
                )
            )

        definitions: list[Definition] = []
        parameter_ids: list[str] = []
        for row in flow["definitions"]:
            variable_id = self._variable_id(row["binding"])
            point_id = point_ids[row["point_ordinal"]]
            value = row["value"]
            value_id = (
                stable_flow_id(
                    "value",
                    procedure_id,
                    str(value["line"]),
                    str(value["column"]),
                    value["kind"],
                )
                if value is not None
                else None
            )
            definitions.append(
                Definition(
                    stable_flow_id(
                        "definition",
                        procedure_id,
                        point_id,
                        variable_id,
                        str(row["line"]),
                        str(row["column"]),
                        row["kind"],
                    ),
                    procedure_id,
                    point_id,
                    variable_id,
                    self._evidence(row["line"], row["column"]),
                    value_id,
                )
            )
            if row["kind"] == "parameter":
                parameter_ids.append(variable_id)

        uses: list[Use] = []
        for row in flow["uses"]:
            variable_id = self._variable_id(row["binding"])
            point_id = point_ids[row["point_ordinal"]]
            uses.append(
                Use(
                    stable_flow_id(
                        "use",
                        procedure_id,
                        point_id,
                        variable_id,
                        str(row["line"]),
                        str(row["column"]),
                    ),
                    procedure_id,
                    point_id,
                    variable_id,
                    self._evidence(row["line"], row["column"]),
                )
            )

        call_sites: list[CallSite] = []
        for row in flow["calls"]:
            target = row["target"]
            if target is None:
                callee_symbol_id = None
            else:
                target_key = (target["path"], target["line"], target["column"])
                if target_key not in self.symbol_ids:
                    raise ValueError(
                        "TypeScript call target is missing from the shared parser fact batch"
                    )
                callee_symbol_id = self.symbol_ids[target_key]
            actual_value_ids = tuple(
                stable_flow_id(
                    "actual_value",
                    procedure_id,
                    str(row["line"]),
                    str(row["column"]),
                    str(actual["index"]),
                    actual["text"],
                )
                for actual in row["actuals"]
            )
            point_id = point_ids[row["point_ordinal"]]
            call_sites.append(
                CallSite(
                    stable_flow_id(
                        "call_site",
                        procedure_id,
                        str(row["line"]),
                        str(row["column"]),
                        row["callee"],
                    ),
                    procedure_id,
                    point_id,
                    callee_symbol_id,
                    actual_value_ids,
                    self._evidence(row["line"], row["column"]),
                )
            )

        cfg_edges: list[CFGEdge] = []
        for row in flow["edges"]:
            source_point_id = point_ids[row["source_ordinal"]]
            target_point_id = point_ids[row["target_ordinal"]]
            kind = CFGEdgeKind(row["kind"])
            cfg_edges.append(
                CFGEdge(
                    stable_flow_id(
                        "cfg_edge",
                        procedure_id,
                        source_point_id,
                        target_point_id,
                        kind.value,
                    ),
                    procedure_id,
                    source_point_id,
                    target_point_id,
                    kind,
                    point_evidence[row["source_ordinal"]],
                )
            )

        semantic_gaps: list[SemanticGap] = []
        for row in flow["gaps"]:
            reason = row["reason"]
            semantic_gaps.append(
                SemanticGap(
                    stable_flow_id(
                        "semantic_gap",
                        procedure_id,
                        row["kind"],
                        str(row["line"]),
                        str(row["column"]),
                        reason,
                    ),
                    procedure_id,
                    row["kind"],
                    reason,
                    self._evidence(
                        row["line"],
                        row["column"],
                        EvidenceCapability.UNKNOWN,
                        reason,
                    ),
                )
            )

        procedure = Procedure(
            procedure_id=procedure_id,
            symbol_id=symbol_id,
            language="typescript",
            source=self._evidence(definition["line"], definition["column"]),
            parameter_ids=tuple(parameter_ids),
        )
        return ProcedureFlowIR(
            procedure=procedure,
            points=tuple(points),
            blocks=tuple(blocks),
            cfg_edges=tuple(cfg_edges),
            definitions=tuple(definitions),
            uses=tuple(uses),
            call_sites=tuple(call_sites),
            semantic_gaps=tuple(semantic_gaps),
            schema_version=FLOW_IR_SCHEMA_VERSION,
        )

    def build(self) -> tuple[ProcedureFlowIR, ...]:
        """Build every source-defined procedure in this file without invoking a parser."""
        flows = [
            flow
            for definition in self.script["definitions"]
            if (flow := self._build_procedure(definition)) is not None
        ]
        return tuple(flows)


def build_typescript_procedure_flows(
    snapshot: RepositoryAnalysisSnapshot,
    script_facts: list[dict[str, Any]] | None = None,
) -> tuple[ProcedureFlowIR, ...]:
    """Build TS/TSX procedure flows from one shared Compiler API fact batch.

    Args:
        snapshot: The source snapshot used by the TypeScript Compiler API.
        script_facts: Optional facts already returned by ``node_facts(snapshot)``.
            Supplying them lets topology, API catalog and Flow IR share one parse.

    Returns:
        Source-pinned procedure Flow IR records in deterministic source order.

    Raises:
        TypeError: A parser fact violates the TypeScript fact contract.
        ValueError: A parser fact does not belong to the supplied source snapshot.
        RuntimeError: The bundled TypeScript Compiler API cannot produce facts.
    """
    if script_facts is None:
        from ..multilang import node_facts

        script_facts = node_facts(snapshot)
    if not isinstance(script_facts, list):
        raise TypeError("TypeScript flow provider requires a parser fact list")

    source_sha256_by_path: dict[str, str] = {}
    symbol_ids: dict[tuple[str, int, int], str] = {}
    typescript_scripts: list[dict[str, Any]] = []
    for script in script_facts:
        if not isinstance(script, dict):
            raise TypeError("TypeScript parser facts must be dictionaries")
        if script["language"] not in _SCRIPT_LANGUAGES:
            continue
        path = script["path"]
        unit = snapshot.language_units[path]
        if unit.language != script["language"]:
            raise ValueError("TypeScript parser language does not match its snapshot unit")
        source_sha256 = hashlib.sha256(unit.source.encode("utf-8")).hexdigest()
        if source_sha256 != script["source_sha256"]:
            raise ValueError("TypeScript parser facts do not match the supplied source snapshot")
        source_sha256_by_path[path] = source_sha256
        if script["language"] == "typescript":
            typescript_scripts.append(script)
        for definition in script["definitions"]:
            symbol_id = _script_symbol_id(script, definition)
            key = (path, definition["line"], definition["column"])
            if key in symbol_ids:
                raise ValueError(f"duplicate TypeScript symbol source location: {key}")
            symbol_ids[key] = symbol_id

    flows: list[ProcedureFlowIR] = []
    for script in typescript_scripts:
        flows.extend(
            TypeScriptFlowProvider(
                script,
                symbol_ids,
                source_sha256_by_path,
            ).build()
        )
    return tuple(
        sorted(
            flows,
            key=lambda flow: (
                flow.procedure.source.path.as_posix(),
                flow.procedure.source.line,
                flow.procedure.source.column,
                flow.procedure.symbol_id,
            ),
        )
    )


__all__ = ["TypeScriptFlowProvider", "build_typescript_procedure_flows"]
