"""Add opt-in syntax and compiler-location evidence to the one repository graph.

This module owns concrete projection mechanics; it does not create a second graph,
subclass the graph owner, or promote syntax/LLVM locations into semantic proof.
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import hashlib
from typing import Any

from .llvm_source_evidence import observe_clang_llvm_source
from .providers.java_native import observe_java_compilation
from .providers.java_semantic import observe_java_semantics
from .providers.go import observe_go_semantics
from .syntax_projection import SyntaxFact
from .cpp_build_contract import TranslationUnitBuildSpec
from .topology_facts import RelationNode


def materialize_syntax_facts(graph: Any) -> tuple[SyntaxFact, ...]:
    """Insert explicitly requested syntax facts into this *same* relation graph.

    This operation reuses the existing relation nodes and edges. Syntactic
    containment is not a semantic call, control-flow or type binding. It is
    intentionally opt-in: the normal Python graph remains unchanged.

    Args:
        graph: 唯一 Graph owner，含 Snapshot 和关系索引。

    Returns:
        Immutable original syntax facts (with UNKNOWN binding proof).
    """
    if graph.syntax_facts_by_id:
        return tuple(
            sorted(
                graph.syntax_facts_by_id.values(),
                key=lambda fact: (
                    fact.path,
                    fact.start_byte,
                    fact.end_byte,
                    fact.kind,
                    fact.raw_kind,
                ),
            )
        )
    facts = graph.source_syntax_facts()
    by_path: dict[str, list[SyntaxFact]] = defaultdict(list)
    for fact in facts:
        by_path[fact.path].append(fact)
        graph.syntax_facts_by_id[fact.node_id] = fact
        qualified = ".".join(x for x in (fact.scope, fact.name) if x)
        graph.nodes[fact.node_id] = RelationNode(
            node_id=fact.node_id,
            kind="syntax:" + fact.kind.lower(),
            path=fact.path,
            module=fact.path,
            qualname=qualified,
            name=fact.name,
            line=fact.line,
            end_line=fact.end_line,
            lines=max(1, fact.end_line - fact.line + 1),
            parameter_count=0,
            decorators=(),
            bases=(),
            owner=fact.scope,
            private=fact.name.startswith("_"),
            nested=bool(fact.scope),
            test=False,
            fingerprint=fact.source_sha256[:20],
        )
    for path, source_facts in sorted(by_path.items()):
        # Outer intervals come first, including equally sized module roots.
        ordered = sorted(
            source_facts,
            key=lambda f: (
                f.start_byte,
                -f.end_byte,
                0 if f.kind == "MODULE" else 1,
                f.node_id,
            ),
        )
        stack: list[SyntaxFact] = []
        for fact in ordered:
            while stack and not (
                stack[-1].start_byte <= fact.start_byte
                and fact.end_byte <= stack[-1].end_byte
            ):
                stack.pop()
            if stack:
                graph.add_evidence_edge(
                    stack[-1].node_id, fact.node_id, "SYNTAX_CONTAINS"
                )
            stack.append(fact)
    return facts


def link_clang_llvm_source(
    graph: Any,
    spec: TranslationUnitBuildSpec,
    trusted_compile: bool = False,
) -> dict[str, object]:
    """Map verified Clang debug instructions back to this graph's syntax nodes.

    LLVM instruction SSA remains *instruction-level only*. The edges added
    here mean a source debug-location association, not a proven source
    data-flow relationship, compiler symbol identity, or call target.

    Args:
        graph: 唯一 Graph owner，含 Snapshot 和关系索引。
        spec: Existing authoritative compilation-database build contract.
        trusted_compile: Explicit authorization to invoke Clang.

    Returns:
        The original LLVM observation plus conservative source graph links.
    """
    observed = observe_clang_llvm_source(
        graph.snapshot, spec, trusted_compile=trusted_compile
    )
    if observed["status"] != "MUST":
        return {**observed, "graph_links": (), "graph_binding_proof": "UNKNOWN"}
    facts = tuple(
        fact
        for fact in graph.materialize_source_syntax()
        if fact.path == spec.path and fact.source_sha256 == observed["source_sha256"]
    )
    links: list[dict[str, object]] = []
    ir_digest = str(observed["ir_sha256"])
    raw_source = graph.snapshot.language_units[spec.path].source.encode("utf-8")
    lines = raw_source.splitlines(keepends=True)
    line_starts = [0]
    for part in lines:
        line_starts.append(line_starts[-1] + len(part))
    for index, instruction in enumerate(observed["instructions"]):
        if instruction["source_binding"] != "MUST":
            continue
        line = instruction["source_line"]
        column = instruction["source_column"]
        # LLVM debug columns use source-character positions, while syntax
        # offsets are bytes. Restrict exact association to ASCII-only lines;
        # otherwise an apparent match would not constitute location evidence.
        if not isinstance(line, int) or not 1 <= line <= len(lines):
            continue
        if not isinstance(column, int) or not 1 <= column <= len(lines[line - 1]):
            continue
        if not lines[line - 1].isascii():
            continue
        byte_position = line_starts[line - 1] + column - 1
        eligible = [
            fact
            for fact in facts
            if fact.start_byte <= byte_position < fact.end_byte
            and fact.line <= line <= fact.end_line
        ]
        if not eligible:
            continue
        # Source *position* associations are distinct from binding proof.
        target = min(
            eligible,
            key=lambda fact: (
                fact.end_byte - fact.start_byte,
                fact.kind == "MODULE",
                fact.start_byte,
                fact.node_id,
            ),
        )
        instruction_id = f"llvm:{ir_digest[:20]}:{index}"
        graph.nodes[instruction_id] = RelationNode(
            node_id=instruction_id,
            kind="llvm:instruction",
            path=spec.path,
            module=spec.path,
            qualname=str(instruction["function"]),
            name=str(instruction["opcode"]),
            line=int(line),
            end_line=int(line),
            lines=1,
            parameter_count=0,
            decorators=(),
            bases=(),
            owner=target.node_id,
            private=False,
            nested=True,
            test=False,
            fingerprint=ir_digest[:20],
        )
        graph.add_evidence_edge(target.node_id, instruction_id, "LLVM_SOURCE_LOCATION")
        links.append(
            {
                "instruction_index": index,
                "instruction_node_id": instruction_id,
                "source_syntax_node_id": target.node_id,
                "location_proof": "MUST",
                "source_byte_offset": byte_position,
                "source_kind": target.kind,
                "source_raw_kind": target.raw_kind,
                "source_span": (target.start_byte, target.end_byte),
                "semantic_binding_proof": "UNKNOWN",
            }
        )
    return {
        **observed,
        "graph_links": tuple(links),
        "graph_unmatched_debug_instructions": observed["mapped_instructions"]
        - len(links),
        "graph_binding_proof": "UNKNOWN",
    }


def link_c_compiler_source(
    graph: Any,
    spec: TranslationUnitBuildSpec,
    trusted_compile: bool = False,
) -> dict[str, object]:
    """Attach Clang-proven C declarations and direct bindings to the shared Graph.

    Args:
        graph: Canonical repository relation graph owning the source snapshot.
        spec: Authored C translation-unit compile command.
        trusted_compile: Explicit authorization for native compiler invocation.

    Returns:
        Compiler observations and source-bound graph edges. An indirect call
        receives no guessed target; source-resolved direct calls only are linked.
    """
    from .providers.c import observe_c_translation_unit

    observed = observe_c_translation_unit(graph.snapshot, spec, trusted_compile)
    if observed["status"] != "C_AST_VERIFIED":
        return {**observed, "graph_links": ()}
    source = graph.snapshot.language_units[spec.path].source.encode("utf-8")
    for declaration in observed["declarations"]:
        offset = int(declaration["offset"])
        line = source[:offset].count(b"\n") + 1
        symbol_id = str(declaration["symbol_id"])
        graph.nodes[symbol_id] = RelationNode(
            node_id=symbol_id,
            kind="compiler:c-" + str(declaration["kind"]).lower(),
            path=spec.path,
            module=spec.path,
            qualname=str(declaration["name"]),
            name=str(declaration["name"]),
            line=line,
            end_line=line,
            lines=1,
            parameter_count=0,
            decorators=(),
            bases=(),
            owner=spec.path,
            private=declaration["linkage"] == "internal",
            nested=False,
            test=False,
            fingerprint=str(observed["source_sha256"])[:20],
        )
    links: list[tuple[str, str]] = []
    for call in observed["calls"]:
        if call["binding_proof"] != "MUST":
            continue
        caller = str(call["caller"])
        target = str(call["callee"])
        if caller not in graph.nodes or target not in graph.nodes:
            raise ValueError("C compiler reference missing from authored declarations")
        graph.add_evidence_edge(caller, target, "C_COMPILER_RESOLVED_CALL")
        links.append((caller, target))
    return {**observed, "graph_links": tuple(links)}


def link_java_compiled_sources(
    graph: Any, trusted_compile: bool = False
) -> dict[str, object]:
    """Attach a real javac source-set acceptance witness to the single graph.

    Args:
        graph: Existing graph owner of the authoritative source snapshot.
        trusted_compile: Explicit permission to compile isolated Java input.

    Returns:
        Versioned compiler-result provenance and MODULE-level source-set links.
        These links do not attest to individual Java symbol or runtime bindings.
    """
    result = observe_java_compilation(graph.snapshot, trusted_compile)
    if result["status"] != "JAVA_SOURCE_SET_TYPECHECKED":
        return {**result, "graph_links": ()}
    facts = graph.materialize_source_syntax()
    java_roots = {
        fact.path: fact
        for fact in facts
        if fact.language == "java" and fact.kind == "MODULE"
    }
    links: list[tuple[str, str]] = []
    for path, digest in result["sources"]:
        root = java_roots.get(path)
        if root is None or root.source_sha256 != digest:
            continue
        witness_id = (
            "javac:"
            + hashlib.sha256((path + "\0" + digest).encode("utf-8")).hexdigest()[:24]
        )
        graph.nodes[witness_id] = RelationNode(
            node_id=witness_id,
            kind="compiler:java-source-set",
            path=path,
            module=path,
            qualname=path,
            name="javac",
            line=1,
            end_line=1,
            lines=1,
            parameter_count=0,
            decorators=(),
            bases=(),
            owner=root.node_id,
            private=False,
            nested=False,
            test=False,
            fingerprint=digest[:20],
        )
        graph.add_evidence_edge(root.node_id, witness_id, "JAVA_COMPILER_SOURCE_SET")
        links.append((root.node_id, witness_id))
    return {**result, "graph_links": tuple(links)}


def link_java_semantic_source(
    graph: Any,
    trusted_compile: bool = False,
    classpath: tuple[Path, ...] = (),
    modulepath: tuple[Path, ...] = (),
) -> dict[str, object]:
    """Attach javac-resolved symbols without inventing runtime dispatch edges.

    Args:
        graph: Only repository relation graph and immutable Snapshot.
        trusted_compile: Explicit authorization for real compiler execution.
        classpath: Explicitly supplied dependency paths.
        modulepath: Explicitly supplied module paths.

    Returns:
        Native compiler evidence and verified in-source reference associations.
    """
    observed = observe_java_semantics(
        graph.snapshot, trusted_compile, classpath, modulepath
    )
    if observed["status"] != "JAVA_SEMANTIC_VERIFIED":
        return {**observed, "graph_links": ()}
    digest_by_path = dict(observed["sources"])
    symbol_ids: dict[str, str] = {}
    declarations = (
        *((row, row["name"], "java:type") for row in observed["types"]),
        *((row, row["symbol"], "java:method") for row in observed["methods"]),
    )
    for item, identifier, kind in declarations:
        name = str(identifier)
        path = str(item["path"])
        digest = digest_by_path[path]
        identity = hashlib.sha256(
            f"{path}\0{digest}\0{name}".encode("utf-8")
        ).hexdigest()[:24]
        node_id = f"java:{identity}"
        symbol_ids[name] = node_id
        graph.nodes[node_id] = RelationNode(
            node_id=node_id,
            kind=kind,
            path=path,
            module=path,
            qualname=name,
            name=name.rsplit("#", 1)[-1],
            line=int(item["line"]),
            end_line=int(item["line"]),
            lines=1,
            parameter_count=0,
            decorators=(),
            bases=(str(item["superclass"]),) if "superclass" in item else (),
            owner=path,
            private=False,
            nested=False,
            test=False,
            fingerprint=digest[:20],
        )
    links: list[dict[str, str]] = []
    for declaration in observed["types"]:
        subtype = symbol_ids[str(declaration["name"])]
        for supertype in (
            str(declaration["superclass"]),
            *(str(declaration["interfaces"]).strip("[]").split(", ")),
        ):
            parent = symbol_ids.get(supertype)
            if parent is not None and parent != subtype:
                graph.add_evidence_edge(subtype, parent, "JAVA_COMPILER_INHERITANCE")
                links.append(
                    {
                        "caller": subtype,
                        "callee": parent,
                        "dispatch": "INHERITANCE",
                        "execution_proof": "NOT_APPLICABLE",
                    }
                )
    for call in observed["calls"]:
        caller = symbol_ids.get(str(call["caller"]))
        target = symbol_ids.get(str(call["callee"]))
        if caller is None or target is None:
            continue
        graph.add_evidence_edge(caller, target, "JAVA_COMPILER_RESOLVED_REFERENCE")
        links.append(
            {
                "caller": caller,
                "callee": target,
                "dispatch": str(call["dispatch"]),
                "execution_proof": "UNKNOWN",
            }
        )
    return {**observed, "graph_links": tuple(links)}


def link_go_semantic_source(
    graph: Any,
    trusted_compile: bool = False,
    build_tags: tuple[str, ...] = (),
) -> dict[str, object]:
    """Attach compiler-resolved Go declarations and direct references to one graph.

    Args:
        graph: Existing relation graph owning the sole source Snapshot.
        trusted_compile: Permission to execute the real Go toolchain.
        build_tags: Explicit Go build constraint tags.

    Returns:
        Source-bound Go type facts and in-repository call edges, never invented
        runtime interface implementations or closure execution.
    """
    observed = observe_go_semantics(graph.snapshot, trusted_compile, build_tags)
    if observed["status"] != "GO_TYPES_VERIFIED":
        return {**observed, "graph_links": ()}
    digests = dict(observed["sources"])
    ids: dict[str, str] = {}
    for item in (*observed["types"], *observed["functions"]):
        path, name = str(item["path"]), str(item["symbol"])
        digest = digests[path]
        identifier = (
            "go:"
            + hashlib.sha256(f"{path}\0{digest}\0{name}".encode("utf-8")).hexdigest()[
                :24
            ]
        )
        ids[name] = identifier
        graph.nodes[identifier] = RelationNode(
            node_id=identifier,
            kind=(
                "go:type"
                if item in observed["types"]
                else "go:method"
                if item["kind"] == "method"
                else "go:function"
            ),
            path=path,
            module=str(item["package"]),
            qualname=name,
            name=name,
            line=int(item["line"]),
            end_line=int(item["line"]),
            lines=1,
            parameter_count=0,
            decorators=(),
            bases=(),
            owner=path,
            private=False,
            nested=False,
            test=False,
            fingerprint=digest[:20],
        )
    for closure in observed["closures"]:
        path, name = str(closure["path"]), str(closure["symbol"])
        digest = digests[path]
        identifier = (
            "go:"
            + hashlib.sha256(f"{path}\0{digest}\0{name}".encode("utf-8")).hexdigest()[
                :24
            ]
        )
        ids[name] = identifier
        graph.nodes[identifier] = RelationNode(
            node_id=identifier,
            kind="go:closure",
            path=path,
            module="",
            qualname=name,
            name=name,
            line=int(closure["line"]),
            end_line=int(closure["line"]),
            lines=1,
            parameter_count=0,
            decorators=(),
            bases=(),
            owner=str(closure["owner"]),
            private=False,
            nested=True,
            test=False,
            fingerprint=digest[:20],
        )
    links: list[dict[str, str]] = []
    for call in observed["calls"]:
        origin = ids.get(str(call["caller"]))
        target = ids.get(str(call["callee"]))
        if origin is None or target is None:
            continue
        graph.add_evidence_edge(origin, target, "GO_TYPES_RESOLVED_REFERENCE")
        links.append(
            {
                "caller": origin,
                "callee": target,
                "dispatch": str(call["dispatch"]),
                "execution_proof": "UNKNOWN",
            }
        )
    return {**observed, "graph_links": tuple(links)}


def link_rust_semantic_source(
    graph: Any,
    trusted_compile: bool = False,
    features: tuple[str, ...] = (),
) -> dict[str, object]:
    """Attach verified Rust local references without asserting runtime dispatch.

    Args:
        graph: Only existing graph owner for the immutable Snapshot.
        trusted_compile: Explicit Cargo and analyzer execution authorization.
        features: Explicit Cargo feature selection.

    Returns:
        Compiler/analyzer evidence with local reference edges, if proven.
    """
    from .providers.rust import observe_rust_semantics

    observed = observe_rust_semantics(graph.snapshot, trusted_compile, features)
    if observed["status"] != "RUST_SEMANTIC_VERIFIED":
        return {**observed, "graph_links": ()}
    digests = dict(observed["sources"])
    symbols: dict[tuple[str, str], str] = {}
    for declaration in observed["declarations"]:
        if declaration["cfg_state"] == "INACTIVE":
            continue
        path = str(declaration["path"])
        name = str(declaration["symbol"])
        container = str(declaration["container"])
        qualified = f"{container}::{name}" if container else name
        digest = digests[path]
        key = (path, qualified)
        node_id = (
            "rust:"
            + hashlib.sha256(
                f"{path}\0{digest}\0{qualified}".encode("utf-8")
            ).hexdigest()[:24]
        )
        symbols[key] = node_id
        start = declaration["range"]["start"]
        kind = (
            "rust:method" if container and declaration["kind"] == 6 else "rust:symbol"
        )
        graph.nodes[node_id] = RelationNode(
            node_id=node_id,
            kind=kind,
            path=path,
            module=path,
            qualname=qualified,
            name=name,
            line=start["line"] + 1,
            end_line=start["line"] + 1,
            lines=1,
            parameter_count=0,
            decorators=(),
            bases=(),
            owner=container or path,
            private=False,
            nested=bool(container),
            test=False,
            fingerprint=digest[:20],
        )
    links: list[dict[str, str]] = []
    for call in observed["calls"]:
        if call["binding_proof"] != "MUST":
            continue
        origin = symbols.get((str(call["path"]), str(call["caller"])))
        target = symbols.get((str(call["target_path"]), str(call["target"])))
        if origin is None or target is None:
            continue
        graph.add_evidence_edge(origin, target, "RUST_ANALYZER_RESOLVED_REFERENCE")
        links.append(
            {
                "caller": origin,
                "callee": target,
                "binding_proof": "MUST",
                "execution_proof": "UNKNOWN",
            }
        )
    return {**observed, "graph_links": tuple(links)}
