"""Consume certified native declaration references for schema annotations."""

from __future__ import annotations

import ast
import shutil
from collections import defaultdict
from contextlib import nullcontext
from pathlib import Path

from . import evidence_lookup
from .native_audit import native_query_root
from .analysis_snapshot import RepositoryAnalysisSnapshot
from .config import get_graph_cli_executable
from .evidence_lookup import (
    GraphQueryResult,
    native_source_bytes,
    query_graph,
)
from .topology_facts import RepositoryTopology
from .typed_consumers import (
    NativeSchemaBinding,
    candidate_reads,
    rebound_module_names,
    typed_consumer_bindings,
)


def native_schema_bindings(
    snapshot: RepositoryAnalysisSnapshot,
    topology: RepositoryTopology,
    audited_paths: frozenset[str],
    *,
    contract_target: str | None = None,
    declarations: GraphQueryResult | None = None,
) -> tuple[dict[tuple[str, str, str], NativeSchemaBinding], tuple[str, ...]]:
    """Associate authored schema annotations with native proven references.

    Args:
        snapshot: Existing immutable source and AST owner.
        topology: Existing domain schema fields and consumer declarations.
        audited_paths: Authorized paths for the current scan.
        contract_target: When set, resolve annotations for this consumer
            and producer returns (empty receiver key).
        declarations: Existing native snapshot for a contract query.

    Returns:
        Native declaration identities for exact annotation spans and coverage notes.
        Missing and unproven references never create a negative proof.
    """
    schemas = {
        field.schema_symbol_id: field.path.as_posix()
        for field in topology.typed_schema_fields
    }
    by_name = defaultdict(set)
    for schema in schemas:
        by_name[schema.rpartition(".")[2]].add(schema)
    if not schemas:
        return {}, ()
    functions = {
        (s.path.as_posix(), s.line): s
        for s in topology.symbols
        if s.language == "python" and s.kind in {"function", "method"} and not s.foreign
    }
    # Existing domain declarations are candidate selectors only; the native
    # reference at the exact annotation span establishes the identity.
    direct = {
        (
            row.path.as_posix(),
            row.consumer_symbol_id,
            row.receiver,
        ): row.schema_symbol_id
        for row in typed_consumer_bindings(snapshot, topology)
    }
    candidates = defaultdict(list)
    for path in sorted(audited_paths & snapshot.units.keys()):
        unit = snapshot.units[path]
        if unit.tree is None:
            continue
        # Offsets are UTF-8 bytes in both CPython AST and Graph SourceMapping.
        offsets = [0]
        for line in unit.source.encode().split(b"\n"):
            offsets.append(offsets[-1] + len(line) + 1)
        rebound = rebound_module_names(unit.tree)
        # Authored import spelling only narrows the candidate search. It does
        # not resolve a module, establish a binding, or select a schema. The
        # certified native hit at the annotation's byte span owns that result.
        imported_names = defaultdict(set)
        for statement in unit.tree.body:
            if isinstance(statement, ast.ImportFrom):
                for alias in statement.names:
                    if alias.name != "*":
                        imported_names[alias.asname or alias.name].add(alias.name)
        for declaration in ast.walk(unit.tree):
            if not isinstance(declaration, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            symbol = functions.get((path, declaration.lineno))
            if symbol is None or symbol.nested or declaration.decorator_list:
                continue
            annotations = [
                (arg.arg, arg.annotation)
                for arg in (
                    *declaration.args.posonlyargs,
                    *declaration.args.args,
                    *declaration.args.kwonlyargs,
                )
                if contract_target is None or symbol.symbol_id == contract_target
            ]
            if contract_target is not None:
                annotations.append(("", declaration.returns))
            for receiver, annotation in annotations:
                if isinstance(annotation, ast.Name):
                    schema = direct.get((path, symbol.symbol_id, receiver))
                    if annotation.id in rebound:
                        continue
                    possible = {schema} if schema is not None else set()
                    possible.update(by_name.get(annotation.id, ()))
                    for imported in imported_names.get(annotation.id, ()):
                        possible.update(by_name.get(imported, ()))
                    spelling = annotation.id
                elif isinstance(annotation, ast.Attribute):
                    root = annotation.value
                    while isinstance(root, ast.Attribute):
                        root = root.value
                    if not isinstance(root, ast.Name) or root.id in rebound:
                        continue
                    possible = by_name.get(annotation.attr, ())
                    spelling = annotation.attr
                else:
                    continue
                if not possible or (
                    contract_target is None
                    and not any(
                        operation in {"GET_DEFAULT", "GET_NO_DEFAULT"}
                        for stmt in declaration.body
                        for _, _, _, _, operation in candidate_reads(stmt, {receiver})
                    )
                ):
                    continue
                end = offsets[annotation.end_lineno - 1] + annotation.end_col_offset
                start = end - len(spelling.encode())
                for schema in possible:
                    candidates[schema].append(
                        (path, symbol.symbol_id, receiver, start, end)
                    )
    if not candidates or shutil.which(get_graph_cli_executable()) is None:
        return {}, ()
    # A contract query already owns the declarations session. Its reference
    # requests must share that verified root and native declaration identity.
    # Audit without declarations instead publishes its captured source bytes.
    with (
        nullcontext(snapshot.root)
        if declarations is not None
        else native_query_root(snapshot)
    ) as root:
        return resolve_native_type_references(
            snapshot, topology, root, schemas, candidates, declarations
        )


def resolve_native_type_references(
    snapshot: RepositoryAnalysisSnapshot,
    topology: RepositoryTopology,
    root: Path,
    schemas: dict[str, str],
    candidates: dict[str, list[tuple[str, str, str, int, int]]],
    declarations: GraphQueryResult | None,
) -> tuple[dict[tuple[str, str, str], NativeSchemaBinding], tuple[str, ...]]:
    """Join native class references to declaration identities and verified source spans.

    Args:
        snapshot: Immutable bytes of the analyzed workspace.
        topology: Repository declaration identities and enclosing symbols.
        root: Native query root corresponding to the snapshot.
        schemas: Declaration symbol IDs mapped to their source files.
        candidates: Authored reference spans grouped by candidate declaration.
        declarations: Optional declarations result from the same native query root.

    Returns:
        Confirmed bindings keyed by source file, enclosing symbol, and operand
        name, with coverage notices for incomplete native answers.
    """
    selected = {schemas[schema] for schema in candidates}
    selected.update(path for rows in candidates.values() for path, *_ in rows)
    for path in selected:
        if (root / path).read_bytes() != snapshot.units[path].source.encode():
            raise ValueError(f"Native schema reference source changed: {path}")
    resolved = {}
    ambiguous = set()
    partial_queries = 0
    with (
        evidence_lookup.graph_session(root, timeout_seconds=120)
        if declarations is None
        else nullcontext()
    ):
        if declarations is None:
            declarations = query_graph(root, "declarations", language="python")
        if declarations.query_failed:
            raise RuntimeError(
                f"Native Graph declarations failed: {declarations.diagnostics}"
            )
        # Python domain module names and Bifrost package roots need not use
        # the same spelling. A unique declaration in identical source bytes
        # is the join key; the native ID, not the domain FQN, owns identity.
        native_anchors = defaultdict(list)
        for row in declarations.records:
            if row["kind"] not in {"class", "function", "method"}:
                continue
            source_range = row["source_range"]
            native_anchors[
                (
                    row["source_path"],
                    row["kind"],
                    row["name"],
                    source_range["start_line"],
                    source_range["end_line"],
                )
            ].append(row["declaration_id"])
        domain_ids = {}
        for symbol in topology.symbols:
            if symbol.language != "python" or symbol.foreign:
                continue
            matches = native_anchors.get(
                (
                    symbol.path.as_posix(),
                    symbol.kind,
                    symbol.name,
                    symbol.line,
                    symbol.end_line,
                ),
                (),
            )
            if len(matches) == 1:
                domain_ids[(symbol.path.as_posix(), symbol.symbol_id)] = matches[0]
        partial_queries += int(declarations.status != "COMPLETE")
        for schema, rows in sorted(candidates.items()):
            target_id = domain_ids.get((schemas[schema], schema))
            if target_id is None:
                continue
            answer = query_graph(
                root,
                "references",
                target_id=target_id,
                file=schemas[schema],
                language="python",
            )
            if answer.query_failed:
                raise RuntimeError(
                    f"Native Graph references failed for {schema}: {answer.status}, "
                    f"termination={answer.provider_run.get('termination')}, "
                    f"diagnostics={answer.diagnostics}"
                )
            if answer.snapshot.get("sha256") != declarations.snapshot.get("sha256"):
                raise ValueError("Native schema reference SourceSnapshot changed")
            partial_queries += int(answer.status != "COMPLETE")
            if answer.status not in {"COMPLETE", "PARTIAL"}:
                continue
            (result,) = answer.records
            if (
                result.get("proof_authority") != "native"
                or result.get("proof_authority_certified") is not True
            ):
                continue
            if not answer.native_document or not any(
                t.get("declaration_id") == target_id
                and t.get("source_path") == schemas[schema]
                for t in answer.native_document["targets"]
            ):
                continue
            # Index only authored annotation positions. Do not rescan every
            # candidate for every reference hit returned by the provider.
            by_span = defaultdict(list)
            for path, symbol_id, receiver, start, end in rows:
                enclosing_id = domain_ids.get((path, symbol_id))
                if enclosing_id is not None:
                    by_span[(path, enclosing_id, start, end)].append(
                        (path, symbol_id, receiver)
                    )
            for hit in result["hits"]:
                if hit.get("proof") != "proven":
                    continue
                enclosing = hit.get("enclosing") or {}
                path = hit["source_path"]
                if enclosing.get("source_path") != path:
                    continue
                source_range = hit["source_range"]
                start, end = source_range["start_byte"], source_range["end_byte"]
                for key in by_span.get(
                    (path, enclosing.get("declaration_id"), start, end), ()
                ):
                    binding = NativeSchemaBinding(
                        schema,
                        target_id,
                        enclosing["declaration_id"],
                        answer.snapshot["sha256"],
                        answer.provider_run["sha256"],
                        start,
                        end,
                    )
                    if key in resolved and resolved[key] != binding:
                        ambiguous.add(key)
                    resolved[key] = binding
        # Verify the full snapshot again through the same scoped workspace.
        sources = native_source_bytes(root, declarations, selected, language="python")
    for path, content in sources.items():
        if content != snapshot.units[path].source.encode():
            raise ValueError(f"Native schema reference source changed: {path}")
    verified = {
        key: value
        for key, value in resolved.items()
        if key not in ambiguous
        and key[0] in sources
        and schemas[value.schema_symbol_id] in sources
    }
    candidate_keys = {row[:3] for rows in candidates.values() for row in rows}
    unresolved = len(candidate_keys - verified.keys())
    notes = ()
    if unresolved or partial_queries:
        notes = (
            f"Native Graph schema references: UNKNOWN coverage; "
            f"{unresolved}/{len(candidate_keys)} annotation candidates unproven, "
            f"{partial_queries} non-complete queries. Certified positive evidence retained.",
        )
    return verified, notes
