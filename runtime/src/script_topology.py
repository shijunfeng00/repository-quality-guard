"""JS/TS provider for normalized repository topology facts."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .multilang import SCRIPT_LANGUAGES
from .topology_facts import (
    OwnerFact,
    EvidenceCapability,
    SourceEvidence,
    OwnerKind,
    RepositoryTopology,
    ScriptCallableSignatureFact,
    ScriptAttributeBindingFact,
    SymbolFact,
    UsageEdge,
    UsageKind,
    UnresolvedCallFact,
    Visibility,
)


def script_topology(scripts: list[dict[str, Any]]) -> RepositoryTopology:
    """Adapt supported JS/TS parser facts to the language-neutral topology.

    The TypeScript Compiler API supplies source-located declaration targets.
    All observed calls remain MAY-dispatch even when lexical binding is unique;
    dynamic dispatch and external entries remain unknown.

    Args:
        scripts: Bundled parser facts for supported script-language source files.

    Returns:
        Normalized JS/TS symbols, owners, and compiler-bound MAY-dispatch edges.
    """
    owners: dict[str, OwnerFact] = {}
    symbols: dict[str, SymbolFact] = {}
    definition_rows: list[tuple[dict[str, Any], dict[str, Any], str]] = []
    locations: dict[tuple[str, int, int], str] = {}
    signatures: list[ScriptCallableSignatureFact] = []
    attribute_bindings: list[ScriptAttributeBindingFact] = []

    def provider_evidence(
        script: dict[str, Any],
        line: int,
        column: int,
        capability: EvidenceCapability,
        unknown_reason: str = "",
    ) -> SourceEvidence | None:
        """Project located compiler facts without upgrading unverified inputs.

        Args:
            script: Parser output for one source file and compiler invocation.
            line: One-based declaration or callsite line.
            column: One-based declaration or callsite column.
            capability: The maximum certainty demonstrated by the provider.
            unknown_reason: Missing proof description for UNKNOWN facts.

        Returns:
            Pinned evidence when compiler identity is complete; otherwise None.
        """
        required = (
            "source_sha256",
            "provider_version",
            "toolchain_id",
            "invocation_digest",
        )
        if not all(key in script for key in required):
            return None
        return SourceEvidence(
            path=Path(script["path"]),
            line=line,
            column=column,
            source_sha256=script["source_sha256"],
            provider="typescript-compiler-api",
            provider_version=script["provider_version"],
            toolchain_id=script["toolchain_id"],
            invocation_digest=script["invocation_digest"],
            capability=capability,
            unknown_reason=unknown_reason,
        )

    for script in scripts:
        if script["language"] not in SCRIPT_LANGUAGES:
            continue
        module_id = f"{script['language']}:module:{script['path']}"
        owners[module_id] = OwnerFact(
            owner_id=module_id,
            language=script["language"],
            kind=OwnerKind.MODULE,
            path=Path(script["path"]),
            line=1,
            evidence=provider_evidence(
                script, 1, 1, EvidenceCapability.SOURCE_BOUND_MAY
            ),
        )
        for definition in script["definitions"]:
            # 匿名回调也是独立的源码调用者；同一行可能包含多个回调。
            position = (
                f"{definition['line']}:{definition['column']}"
                if definition["name"].startswith("<anonymous@")
                else str(definition["line"])
            )
            symbol_id = (
                f"{script['language']}:symbol:{script['path']}:"
                f"{definition['qualname']}@{position}"
            )
            owner_id = module_id
            owner_kind = OwnerKind.MODULE
            scope = definition["scope_key"]
            if scope.startswith("class:"):
                class_label = scope.removeprefix("class:")
                class_name, _, line_text = class_label.rpartition("@")
                class_line = (
                    int(line_text) if line_text.isdigit() else definition["line"]
                )
                owner_id = (
                    f"{script['language']}:class:{script['path']}:"
                    f"{class_name}@{class_line}"
                )
                owner_kind = OwnerKind.CLASS
                owners[owner_id] = OwnerFact(
                    owner_id=owner_id,
                    language=script["language"],
                    kind=OwnerKind.CLASS,
                    path=Path(script["path"]),
                    line=class_line,
                    evidence=provider_evidence(
                        script, class_line, 1, EvidenceCapability.SOURCE_BOUND_MAY
                    ),
                )
            symbols[symbol_id] = SymbolFact(
                symbol_id=symbol_id,
                language=script["language"],
                kind=definition["kind"],
                owner_id=owner_id,
                owner_kind=owner_kind,
                visibility=Visibility.UNKNOWN,
                exported=bool(definition.get("exported_names")),
                path=Path(script["path"]),
                line=definition["line"],
                end_line=definition["end_line"],
                lines=definition["end_line"] - definition["line"] + 1,
                parameter_count=definition["parameter_count"],
                name=definition["name"],
                qualname=definition["qualname"],
                evidence=provider_evidence(
                    script,
                    definition["line"],
                    definition.get("column", 1),
                    EvidenceCapability.SOURCE_BOUND_MAY,
                ),
            )
            if "column" in definition:
                position = (script["path"], definition["line"], definition["column"])
                if position in locations:
                    raise ValueError(
                        f"duplicate authored script source location: {position}"
                    )
                locations[position] = symbol_id
            definition_rows.append((script, definition, symbol_id))
            if "type_capability" in definition:
                type_capability = EvidenceCapability(definition["type_capability"])
                signature_evidence = provider_evidence(
                    script,
                    definition["line"],
                    definition.get("column", 1),
                    type_capability,
                    definition["type_unknown_reason"],
                )
                if signature_evidence is None:
                    raise ValueError("script signature missing compiler provenance")
                signatures.append(
                    ScriptCallableSignatureFact(
                        symbol_id=symbol_id,
                        parameter_types=tuple(definition["parameter_types"]),
                        return_type=definition["return_type"],
                        exported_names=tuple(definition["exported_names"]),
                        module_directives=tuple(definition["module_directives"]),
                        function_directives=tuple(definition["function_directives"]),
                        next_route_candidate=definition["next_route_candidate"],
                        async_declared=definition["async_declared"],
                        contains_jsx=definition["contains_jsx"],
                        evidence=signature_evidence,
                    )
                )

    edges: list[UsageEdge] = []
    unresolved: list[UnresolvedCallFact] = []
    for script, definition, source_id in definition_rows:
        for reference in definition.get("callback_references", ()):
            target = reference["target"]
            point = (
                (target["path"], target["line"], target["column"])
                if target is not None
                else None
            )
            target_id = locations.get(point) if point is not None else None
            contextual_capability = (
                EvidenceCapability.SOURCE_BOUND_MAY
                if reference["typed"]
                else EvidenceCapability.UNKNOWN
            )
            contextual_reason = (
                ""
                if reference["typed"]
                else "JSX prop has no compiler-proven contextual callable type"
            )
            attribute_evidence = provider_evidence(
                script,
                reference["line"],
                reference["column"] + 1,
                contextual_capability,
                contextual_reason,
            )
            if attribute_evidence is None:
                raise ValueError("JSX attribute missing compiler provenance")
            attribute_bindings.append(
                ScriptAttributeBindingFact(
                    source_id=source_id,
                    target_id=target_id,
                    attribute=reference["attribute"],
                    evidence=attribute_evidence,
                )
            )
            if target_id is not None:
                edges.append(
                    UsageEdge(
                        source_id=source_id,
                        target_id=target_id,
                        kind=UsageKind.CALLABLE_REFERENCE,
                        path=Path(script["path"]),
                        line=reference["line"],
                        confidence="high",
                        evidence=provider_evidence(
                            script,
                            reference["line"],
                            reference["column"] + 1,
                            EvidenceCapability.SOURCE_BOUND_MAY,
                        ),
                    )
                )
        # A TypeScript symbol resolution locates a real authored declaration,
        # never an identifier with coincidentally equal spelling. Its target
        # is MAY dispatch because runtime method/variable rebinding is open.
        for call in definition.get("callsites", ()):
            target = call.get("target")
            point = (
                (target["path"], target["line"], target["column"])
                if target is not None
                else None
            )
            target_id = locations.get(point) if point is not None else None
            if target_id is None:
                reason = (
                    "TypeChecker has no unique authored implementation in this snapshot"
                )
                unresolved.append(
                    UnresolvedCallFact(
                        source_id=source_id,
                        path=Path(script["path"]),
                        line=call["line"],
                        column=call["column"] + 1,
                        callee_expression=call.get("callee", ""),
                        reason=reason,
                        evidence=provider_evidence(
                            script,
                            call["line"],
                            call["column"] + 1,
                            EvidenceCapability.UNKNOWN,
                            reason,
                        ),
                    )
                )
                continue
            edges.append(
                UsageEdge(
                    source_id=source_id,
                    target_id=target_id,
                    kind=UsageKind.MAY_DISPATCH,
                    path=Path(script["path"]),
                    line=call["line"],
                    confidence="high",
                    evidence=provider_evidence(
                        script,
                        call["line"],
                        call["column"] + 1,
                        EvidenceCapability.SOURCE_BOUND_MAY,
                    ),
                )
            )

    return RepositoryTopology(
        symbols=tuple(sorted(symbols.values(), key=lambda item: item.symbol_id)),
        owners=tuple(sorted(owners.values(), key=lambda item: item.owner_id)),
        script_signatures=tuple(sorted(signatures, key=lambda item: item.symbol_id)),
        script_attribute_bindings=tuple(attribute_bindings),
        unresolved_calls=tuple(
            sorted(
                unresolved,
                key=lambda item: (
                    item.path.as_posix(),
                    item.line,
                    item.column,
                    item.source_id,
                ),
            )
        ),
        edges=tuple(
            sorted(
                edges,
                key=lambda item: (
                    item.path.as_posix(),
                    item.line,
                    item.source_id,
                    item.target_id,
                    item.kind,
                ),
            )
        ),
    )
