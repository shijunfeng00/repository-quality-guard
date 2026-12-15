"""Prove a narrow class of inert Python calls using existing native dispatch."""

from __future__ import annotations

import ast
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from functools import cache
import hashlib
import shutil

from .analysis_snapshot import RepositoryAnalysisSnapshot
from .config import get_graph_cli_executable
from .evidence_lookup import graph_session, query_graph
from .native_schema_references import native_query_root

InertCallProof = Callable[[str, ast.Call], bool]


def _immutable_literal(value: ast.expr | None) -> bool:
    """Recognize expressions whose evaluation only creates immutable values."""
    return isinstance(value, ast.Constant) or (
        isinstance(value, ast.Tuple)
        and all(_immutable_literal(item) for item in value.elts)
    )


def _single_return(node: ast.stmt) -> ast.Return | None:
    """Select the authored return of a small, ordinary function.

    Args:
        node: One module statement in the captured source.

    Returns:
        The only non-docstring statement when it is an unwrapped return.
    """
    if not isinstance(node, ast.FunctionDef) or node.decorator_list:
        return None
    body = (
        node.body[1:] if ast.get_docstring(node, clean=False) is not None else node.body
    )
    return body[0] if len(body) == 1 and isinstance(body[0], ast.Return) else None


def _span(node: ast.stmt | ast.expr, offsets: list[int]) -> tuple[int, int]:
    """Convert a Python syntax range to the native UTF-8 byte coordinates.

    Args:
        node: An authored node from the immutable audit source.
        offsets: Byte offset of each line start in the same source.

    Returns:
        Start-inclusive and end-exclusive byte offsets.
    """
    return (
        offsets[node.lineno - 1] + node.col_offset,
        offsets[node.end_lineno - 1] + node.end_col_offset,
    )


def _proven_spans(
    native: dict, path: str, digest: str, literal_bodies: set[tuple[int, int]]
) -> set[tuple[int, int]]:
    """Join exact dispatch, formal binding and native body completion.

    Args:
        native: Source-bound native semantic records.
        path: File that owns the audited caller and eligible target bodies.
        digest: SHA256 of the captured source bytes.
        literal_bodies: Existing proven immutable-literal body ranges.

    Returns:
        Unambiguous call spans with a supported inert body certificate.
    """
    bodies = {
        procedure["identity"]["procedure_wire_id"]: procedure["identity"]
        for procedure in native["procedures"]
        if isinstance(procedure.get("callee_body_completion"), dict)
        and procedure["callee_body_completion"].get("callee_body_normal_completion")
        == "PROVEN"
        and procedure["callee_body_completion"].get("scope")
        == "CALLEE_BODY_AFTER_ENTRY_ONLY"
    }
    spans = set()
    seen = set()
    ambiguous = set()
    for procedure in native["procedures"]:
        identity = procedure["identity"]
        if not identity["snapshot_match"] or identity["source_sha256"] != digest:
            continue
        for call in procedure["calls"]:
            source = call["source"]
            if not source or source["source_path"] != path:
                continue
            location = source["source_range"]
            span = (location["start_byte"], location["end_byte"])
            if span in seen:
                ambiguous.add(span)
            seen.add(span)
            dispatch = call.get("dispatch")
            if not isinstance(dispatch, dict):
                continue
            candidates = dispatch.get("candidates")
            if (
                not isinstance(candidates, list)
                or dispatch.get("coverage") != "exhaustive"
                or dispatch.get("outcome") != "complete"
                or dispatch.get("boundaries") != []
                or len(candidates) != 1
            ):
                continue
            candidate = candidates[0]
            target = candidate["target"]
            if (
                candidate["proof"] != "proven"
                or candidate["completeness"] != "complete"
                or not target["snapshot_match"]
                or target["source_sha256"] != digest
                or target["source"]["source_path"] != path
            ):
                continue
            source_range = target["source"]["source_range"]
            if (source_range["start_byte"], source_range["end_byte"]) in literal_bodies:
                spans.add(span)
                continue
            bindings = candidate.get("call_bindings")
            if (
                bodies.get(target["procedure_wire_id"]) == target
                and isinstance(bindings, dict)
                and bindings.get("outcome") == "complete"
                and bindings.get("coverage") == "exhaustive"
            ):
                spans.add(span)
    return spans - ambiguous


@contextmanager
def native_inert_calls(
    snapshot: RepositoryAnalysisSnapshot | None,
) -> Iterator[InertCallProof | None]:
    """Provide a cached proof for candidate calls in the audited source view.

    Args:
        snapshot: Audit-owned source bytes and already parsed Python syntax.

    Yields:
        A predicate on repository-relative paths and existing call nodes. Missing,
        ambiguous or unsupported evidence leaves the candidate eligible to report.
    """
    if (
        snapshot is None
        or (
            not snapshot.captured_revision
            and snapshot.label not in {"DIRECTORY", "WORKTREE", "INDEX"}
        )
        or shutil.which(get_graph_cli_executable()) is None
    ):
        yield None
        return

    with ExitStack() as stack:
        root = None
        unavailable = False

        @cache
        def proven(path: str) -> tuple[list[int], set[tuple[int, int]]]:
            """Acquire exact inert-call receipts once for this audit file.

            Args:
                path: Repository-relative path in the captured audit.

            Returns:
                Line byte offsets and native-confirmed call byte spans.
            """
            nonlocal root, unavailable
            unit = snapshot.units.get(path)
            if unavailable or unit is None or unit.tree is None:
                return [], set()
            data = unit.source.encode()
            offsets = [0]
            for line in data.split(b"\n"):
                offsets.append(offsets[-1] + len(line) + 1)
            # The immutable-literal case covers fresh tuple stores. A simple
            # formal return is a candidate for the shared native certificate.
            literal_bodies = set()
            has_formal_return = False
            for node in unit.tree.body:
                statement = _single_return(node)
                if statement is None:
                    continue
                if _immutable_literal(statement.value):
                    literal_bodies.add(_span(node, offsets))
                elif isinstance(statement.value, ast.Name):
                    formals = (
                        *node.args.posonlyargs,
                        *node.args.args,
                        *node.args.kwonlyargs,
                    )
                    has_formal_return |= any(
                        formal.arg == statement.value.id for formal in formals
                    )
            if not literal_bodies and not has_formal_return:
                return offsets, set()
            try:
                if root is None:
                    root = stack.enter_context(native_query_root(snapshot))
                    stack.enter_context(graph_session(root))
                result = query_graph(
                    root,
                    "flow-state",
                    file=path,
                    language="python",
                )
            except (OSError, RuntimeError):
                unavailable = True
                return offsets, set()
            native = result.coverage.get("native_semantics")
            digest = hashlib.sha256(data).hexdigest()
            if (
                result.query_failed
                or not isinstance(native, dict)
                or native.get("source_sha256") != digest
                or not isinstance(native.get("procedures"), list)
                or not result.snapshot.get("sha256")
                or not result.provider_run.get("sha256")
            ):
                return offsets, set()
            return offsets, _proven_spans(native, path, digest, literal_bodies)

        def is_inert(path: str, call: ast.Call) -> bool:
            """Require inert caller arguments and a matching body receipt.

            Args:
                path: Repository-relative source path.
                call: Authored call from the captured source tree.

            Returns:
                Whether the exact invocation stays within the proven scope.
            """
            if (
                not isinstance(call.func, ast.Name)
                or not all(_immutable_literal(argument) for argument in call.args)
                or not all(
                    keyword.arg is not None and _immutable_literal(keyword.value)
                    for keyword in call.keywords
                )
            ):
                return False
            offsets, spans = proven(path)
            return bool(spans) and _span(call, offsets) in spans

        yield is_inert
