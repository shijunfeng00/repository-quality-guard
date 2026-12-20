"""Bind local get overrides to qualified annotations using native references."""

from __future__ import annotations

import ast
import hashlib
import shutil
from collections import Counter, defaultdict

from .config import get_graph_cli_executable
from .evidence_lookup import graph_session, query_graph
from .native_schema_references import resolve_native_type_references, native_query_root
from .source_inputs import mapping_import_demand
from .typed_consumers import rebound_module_names


def _local_import_bindings(result, snapshot, audited_paths, root):
    """Retain unambiguous native local bindings only for matching source bytes."""
    if (
        result.query_failed
        or result.status not in {"COMPLETE", "PARTIAL"}
        or not result.snapshot.get("sha256")
        or not result.provider_run.get("sha256")
    ):
        return frozenset()
    counts = Counter(
        (row.get("source_path"), row.get("local_name"))
        for row in result.records
        if (row.get("path") or {}).get("lexical_scopes") == []
    )
    source_counts = Counter(row.get("source_path") for row in result.records)
    file_rows = result.coverage.get("files", ())
    complete_files = {
        file["path"]
        for file in file_rows
        if file.get("parse_completeness") == "complete"
        and file.get("raw_import_statements") == 0
        and file.get("structured_imports") == source_counts[file.get("path")]
    }
    local = set()
    for row in result.records:
        path = row.get("source_path")
        name = row.get("local_name")
        unit = snapshot.units.get(path) if path in audited_paths else None
        resolution = row.get("resolution") or {}
        targets = resolution.get("target_files") or ()
        if (
            unit is None
            or path not in complete_files
            or not name
            or counts[(path, name)] != 1
            or (row.get("path") or {}).get("lexical_scopes") != []
            or row.get("source_sha256")
            != hashlib.sha256(unit.source.encode()).hexdigest()
            or resolution.get("status") != "local"
            or resolution.get("certainty") != "proven"
            or not targets
        ):
            continue
        # A live worktree may change after the Audit snapshot. A positive local
        # target is usable only while each target still matches captured bytes.
        try:
            if (root / path).read_bytes() != unit.source.encode() or any(
                target not in snapshot.units
                or not (root / target).resolve().is_relative_to(root.resolve())
                or (root / target).read_bytes()
                != snapshot.units[target].source.encode()
                for target in targets
            ):
                continue
        except OSError:
            continue
        local.add((path, name))
    return frozenset(local)


def mapping_imports(snapshot, audited_paths):
    """Bind requested mapping imports independently of cross-module ownership.

    Args:
        snapshot: Immutable source revision owned by this scan.
        audited_paths: Selected modules in the current pass.
    Returns:
        Exact local import bindings after provider and byte verification.
    """
    if shutil.which(get_graph_cli_executable()) is None:
        return frozenset()
    # 只为真实 get 消费及其映射类型候选请求原生导入证据；身份验证继续由
    # 原 provider 的词法作用域、源哈希、完整解析和已证目标文件合同负责。
    import_paths = [
        path
        for path in sorted(audited_paths & snapshot.units.keys())
        if (unit := snapshot.units[path]).tree is not None
        and mapping_import_demand(unit.tree)
    ]
    if not import_paths:
        return frozenset()
    local_imports = set()
    with native_query_root(snapshot) as root, graph_session(root, timeout_seconds=120):
        for path in import_paths:
            imports = query_graph(root, "imports", file=path, language="python")
            local_imports.update(
                _local_import_bindings(imports, snapshot, {path}, root)
            )
    return frozenset(local_imports)


def native_mapping_overrides(snapshot, topology, audited_paths, local_imports=None):
    """Return exact function/receiver pairs whose local class owns get.

    Name matches only select candidate declarations. Native positive reference
    evidence, exact source spans and snapshot verification establish identity.
    Unavailable or ambiguous evidence never creates an override proof.

    Args:
        snapshot: Immutable repository source bytes and parsed units.
        topology: Existing declaration and method ownership facts.
        audited_paths: Relative paths whose rule findings are requested.
        local_imports: Same-pass imports collected alongside topology, if available.

    Returns:
        Override triples and source-bound native local import bindings.
    """
    if (
        snapshot is None
        or topology is None
        or shutil.which(get_graph_cli_executable()) is None
    ):
        return frozenset(), frozenset()
    symbols = [s for s in topology.symbols if s.language == "python" and not s.foreign]
    classes = {s.symbol_id: s for s in symbols if s.kind == "class"}
    overrides = defaultdict(set)
    for method in symbols:
        if (
            method.kind != "method"
            or method.name != "get"
            or method.owner_id not in classes
        ):
            continue
        owner = classes[method.owner_id]
        unit = snapshot.units.get(owner.path.as_posix())
        if unit is None or unit.tree is None:
            continue
        node = next(
            (
                n
                for n in unit.tree.body
                if isinstance(n, ast.ClassDef)
                and n.lineno == owner.line
                and n.name == owner.name
            ),
            None,
        )
        if node is None or node.decorator_list or node.keywords or node.bases:
            continue
        get_definitions = [
            n
            for n in node.body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            and n.name == "get"
            and not n.decorator_list
        ]
        if len(get_definitions) != 1 or any(
            isinstance(n, ast.Name)
            and n.id == "get"
            and isinstance(n.ctx, (ast.Store, ast.Del))
            for statement in node.body
            if statement is not get_definitions[0]
            for n in ast.walk(statement)
        ):
            continue
        overrides[owner.name].add(owner.symbol_id)
    functions = {
        (s.path.as_posix(), s.line): s
        for s in symbols
        if s.kind in {"function", "method"}
    }
    schemas = {s.symbol_id: s.path.as_posix() for s in classes.values()}
    candidates = defaultdict(list)
    for path in sorted(audited_paths & snapshot.units.keys()):
        unit = snapshot.units[path]
        if unit.tree is None:
            continue
        offsets = [0]
        for line in unit.source.encode().split(b"\n"):
            offsets.append(offsets[-1] + len(line) + 1)
        rebound = rebound_module_names(unit.tree)
        for function in ast.walk(unit.tree):
            if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            symbol = functions.get((path, function.lineno))
            if symbol is None or symbol.nested or function.decorator_list:
                continue
            for arg in (
                *function.args.posonlyargs,
                *function.args.args,
                *function.args.kwonlyargs,
            ):
                annotation = arg.annotation
                if not isinstance(annotation, ast.Attribute):
                    continue
                base = annotation.value
                while isinstance(base, ast.Attribute):
                    base = base.value
                if not isinstance(base, ast.Name) or base.id in rebound:
                    continue
                # A parameter reassignment invalidates its source annotation.
                if any(
                    isinstance(n, ast.Name)
                    and n.id == arg.arg
                    and isinstance(n.ctx, (ast.Store, ast.Del))
                    for n in ast.walk(function)
                ):
                    continue
                if not any(
                    isinstance(n, ast.Call)
                    and isinstance(n.func, ast.Attribute)
                    and n.func.attr == "get"
                    and isinstance(n.func.value, ast.Name)
                    and n.func.value.id == arg.arg
                    and not n.args
                    and not n.keywords
                    for n in ast.walk(function)
                ):
                    continue
                end = offsets[annotation.end_lineno - 1] + annotation.end_col_offset
                start = end - len(annotation.attr.encode())
                for owner_id in overrides.get(annotation.attr, ()):
                    candidates[owner_id].append(
                        (path, symbol.symbol_id, arg.arg, start, end)
                    )
    if local_imports is None:
        local_imports = mapping_imports(snapshot, audited_paths)
    if not candidates:
        return frozenset(), local_imports
    with native_query_root(snapshot) as root, graph_session(root, timeout_seconds=120):
        declarations = query_graph(root, "declarations", language="python")
        bindings, _ = resolve_native_type_references(
            snapshot, topology, root, schemas, candidates, declarations
        )
    return (
        frozenset(
            (path, next(s.line for s in symbols if s.symbol_id == function), receiver)
            for path, function, receiver in bindings
        ),
        frozenset(local_imports),
    )
