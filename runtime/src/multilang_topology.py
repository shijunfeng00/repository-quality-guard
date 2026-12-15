"""Cross-language adapters for the normalized repository topology graph."""

from __future__ import annotations

import shutil
from typing import Any

from .analysis_snapshot import RepositoryAnalysisSnapshot
from .cpp_build_contract import load_compilation_database
from .cpp_topology import cpp_topology
from .multilang import SCRIPT_LANGUAGES, node_facts
from .script_topology import script_topology
from .topology_facts import RepositoryTopology, merge_topologies


def normalized_multilang_topology(
    snapshot: RepositoryAnalysisSnapshot,
    script_facts: list[dict[str, Any]] | None = None,
    cpp_paths: list[str] | None = None,
    cpp_unit_results: list[dict[str, Any]] | None = None,
) -> RepositoryTopology:
    """Build normalized JS/TS/C++ topology from one shared analysis snapshot.

    CSS/HTML intentionally emit no callable/owner topology. C++ build contracts remain
    distinct from optional Clang semantic facts; unavailable provider evidence is N/A.

    Args:
        snapshot: Shared repository source snapshot.
        script_facts: Optional already-parsed JS/TS/CSS facts from the bundled parser.
        cpp_paths: Optional explicit C++ paths to project through Clang.

    Returns:
        Merged normalized topology containing only statically proven language facts.
    """
    facts = node_facts(snapshot) if script_facts is None else script_facts
    scripts = [item for item in facts if item["language"] in SCRIPT_LANGUAGES]
    script_graph = script_topology(scripts)

    if cpp_paths is None:
        cpp_translation_units = {
            path
            for path in snapshot.language_paths
            if snapshot.language_units[path].language == "cpp"
            and path.lower().endswith((".c", ".cc", ".cpp", ".cxx"))
        }
        build_specs = load_compilation_database(snapshot)
        requested_cpp = sorted(
            cpp_translation_units.intersection(build_specs)
            if build_specs else cpp_translation_units
        )
    else:
        requested_cpp = sorted(dict.fromkeys(cpp_paths))
    if not requested_cpp:
        return script_graph
    fallback_clang = shutil.which("clang++") or shutil.which("clang")
    partial_symbols = []
    partial_owners = []
    partial_edges = []
    cpp_graph = cpp_topology(
        snapshot, requested_cpp, fallback_clang,
        partial_symbols=partial_symbols,
        partial_owners=partial_owners,
        partial_edges=partial_edges,
        unit_results=cpp_unit_results,
    )
    # Evidence Graph is a read-only diagnostic surface: retain failed-GCC AST facts
    # only with explicit UNKNOWN provenance and low-confidence edges. Audit/QG rules
    # consume the strict topology path and never receive these partial observations.
    trusted_symbol_ids = {item.symbol_id for item in cpp_graph.symbols}
    trusted_owner_ids = {item.owner_id for item in cpp_graph.owners}
    trusted_edge_keys = {
        (
            item.source_id,
            item.target_id,
            item.kind,
            item.path,
            item.line,
            item.column,
        )
        for item in cpp_graph.edges
    }
    partial_symbol_index = {}
    for item in sorted(partial_symbols, key=lambda value: (value.path.as_posix(), value.line, value.symbol_id)):
        if item.symbol_id in trusted_symbol_ids:
            continue
        previous = partial_symbol_index.get(item.symbol_id)
        if previous is None or (item.lines, item.path.as_posix(), item.line) > (previous.lines, previous.path.as_posix(), previous.line):
            partial_symbol_index[item.symbol_id] = item
    partial_owner_index = {}
    for item in sorted(partial_owners, key=lambda value: (value.path.as_posix(), value.line, value.owner_id)):
        if item.owner_id not in trusted_owner_ids:
            partial_owner_index.setdefault(item.owner_id, item)
    partial_edge_index = {}
    for item in sorted(partial_edges, key=lambda value: (value.path.as_posix(), value.line, value.source_id, value.target_id)):
        key = (
            item.source_id,
            item.target_id,
            item.kind,
            item.path,
            item.line,
            item.column,
        )
        if key not in trusted_edge_keys:
            partial_edge_index.setdefault(key, item)
    partial_graph = RepositoryTopology(
        symbols=tuple(partial_symbol_index.values()),
        owners=tuple(partial_owner_index.values()),
        edges=tuple(partial_edge_index.values()),
    )
    return merge_topologies((script_graph, cpp_graph, partial_graph))
