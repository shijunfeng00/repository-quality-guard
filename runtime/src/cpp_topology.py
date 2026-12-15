"""Clang-backed C++ provider for normalized repository topology facts."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import tempfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from threading import Thread
from typing import Any

from .analysis_snapshot import RepositoryAnalysisSnapshot
from .cpp_build_contract import load_compilation_database
from .multilang import (
    clang_error_detail,
    clang_include_args,
    clang_line_range,
    cpp_semantic_invocation,
    exploratory_clang_invocation,
)
from .process_lifecycle import (
    register_owned_child_process,
    unregister_owned_child_process,
)
from .topology_facts import (
    EvidenceCapability,
    OwnerFact,
    OwnerKind,
    RepositoryTopology,
    SourceEvidence,
    SymbolFact,
    UsageEdge,
    UsageKind,
    Visibility,
)

_CPP_FUNCTION_RE = re.compile(
    r"(?P<kind>FunctionDecl|CXXMethodDecl|CXXConstructorDecl|CXXDestructorDecl)\s+"
    r"(?P<id>0x[0-9A-Fa-f]+)\s+(?:prev\s+0x[0-9A-Fa-f]+\s+)?<(?P<range>[^>]+)>\s+.*?"
    r"(?P<name>[~A-Za-z_][A-Za-z0-9_:~]*)\s+'(?P<sig>[^']+)'"
)
_CPP_NAMESPACE_RE = re.compile(
    r"NamespaceDecl\s+(?P<id>0x[0-9A-Fa-f]+)\s+(?:prev\s+0x[0-9A-Fa-f]+\s+)?<(?P<range>[^>]+)>\s+"
    r".*?\s(?P<name>[A-Za-z_][A-Za-z0-9_]*)$"
)
_CPP_RECORD_RE = re.compile(
    r"CXXRecordDecl\s+(?P<id>0x[0-9A-Fa-f]+)\s+(?:prev\s+0x[0-9A-Fa-f]+\s+)?<(?P<range>[^>]+)>\s+"
    r".*?\b(?P<tag>class|struct)\s+(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s+definition$"
)
_CPP_FIELD_RE = re.compile(
    r"FieldDecl\s+(?P<id>0x[0-9A-Fa-f]+)\s+<(?P<range>[^>]+)>\s+"
    r".*?\s(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s+'"
)
_CPP_ACCESS_RE = re.compile(
    r"AccessSpecDecl\s+0x[0-9A-Fa-f]+\s+<[^>]+>\s+.*?\b(public|protected|private)$"
)
_CPP_DECL_REF_RE = re.compile(
    r"DeclRefExpr\s+0x[0-9A-Fa-f]+\s+<[^>]+>\s+.*?\b"
    r"(?P<decl_kind>Function|CXXMethod|Var)\s+(?P<target>0x[0-9A-Fa-f]+)\s+'"
)
_CPP_LAMBDA_RE = re.compile(r"LambdaExpr\s+(?P<id>0x[0-9A-Fa-f]+)\s+<(?P<range>[^>]+)>")
_CPP_LAMBDA_LOCATION_RE = re.compile(
    r"\(lambda at (?P<path>.+):(?P<line>\d+):(?P<column>\d+)\)"
)
_CPP_VAR_RE = re.compile(
    r"VarDecl\s+(?P<id>0x[0-9A-Fa-f]+)\s+<(?P<range>[^>]+)>\s+.*?"
    r"\s(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s+'"
)
_CPP_MEMBER_REF_RE = re.compile(
    r"MemberExpr\s+0x[0-9A-Fa-f]+\s+<[^>]+>\s+.*?"
    r"(?:->|\.)(?P<name>[~A-Za-z_][A-Za-z0-9_:~]*)\s+"
    r"(?P<target>0x[0-9A-Fa-f]+)$"
)
_CPP_OVERRIDE_RE = re.compile(r"Overrides:\s*\[\s*(?P<target>0x[0-9A-Fa-f]+)\b")
_CPP_INSTANTIATED_FROM_RE = re.compile(
    r"\binstantiated_from\s+(?P<target>0x[0-9A-Fa-f]+)\b"
)
_CPP_CONCEPT_RE = re.compile(
    r"ConceptDecl\s+(?P<id>0x[0-9A-Fa-f]+)\s+<(?P<range>[^>]+)>\s+"
    r".*?\s(?P<name>[A-Za-z_][A-Za-z0-9_]*)$"
)
_CPP_AST_NODE_RE = re.compile(r"(?P<kind>[A-Za-z][A-Za-z0-9_]*)\s+0x[0-9A-Fa-f]+\b")
_CPP_CONCEPT_REF_RE = re.compile(
    r"ConceptSpecializationExpr\s+0x[0-9A-Fa-f]+\s+<[^>]+>\s+.*?\b"
    r"Concept\s+(?P<target>0x[0-9A-Fa-f]+)\s+'"
)

_CPP_CALLABLE_KIND = {
    "FunctionDecl": "function",
    "CXXMethodDecl": "method",
    "CXXConstructorDecl": "constructor",
    "CXXDestructorDecl": "destructor",
}


def _cpp_visibility(value: str) -> Visibility:
    """Map a Clang access specifier onto normalized visibility."""
    if value == "public":
        return Visibility.PUBLIC
    if value == "protected":
        return Visibility.PROTECTED
    if value == "private":
        return Visibility.PRIVATE
    return Visibility.UNKNOWN


def _cpp_project_path(
    candidate: Path | None,
    authored_paths: dict[Path, str],
) -> str | None:
    """Return repository-relative path only for files owned by the input snapshot."""
    if candidate is None:
        return None
    return authored_paths.get(candidate)


def _cpp_scope_qualname(stack: list[dict[str, Any]]) -> str:
    """Return the authored namespace/class lexical scope from an AST stack."""
    names = [
        str(item["name"])
        for item in stack
        if item["kind"] in {"namespace", "class"} and "name" in item and item["name"]
    ]
    return "::".join(names)


def _cpp_nearest(stack: list[dict[str, Any]], kind: str) -> dict[str, Any] | None:
    """Return the nearest active AST context of ``kind``."""
    return next((item for item in reversed(stack) if item["kind"] == kind), None)


@dataclass(slots=True)
class _CppTopologyFacts:
    """Mutable compiler-proven facts accumulated across C++ translation units."""

    symbols: dict[str, SymbolFact] = field(default_factory=dict)
    owners: dict[str, OwnerFact] = field(default_factory=dict)
    symbol_columns: dict[str, int] = field(default_factory=dict)
    source_hashes: dict[str, str] = field(default_factory=dict)
    edges: set[UsageEdge] = field(default_factory=set)
    clang_targets: dict[str, str] = field(default_factory=dict)
    pending_edges: list[tuple[str, str, UsageKind, Path, int, str]] = field(
        default_factory=list
    )
    pending_bases: list[tuple[str, str, Path, int]] = field(default_factory=list)
    pending_static_dispatches: list[tuple[str, str, Path, int, int]] = field(
        default_factory=list
    )
    class_by_qualname: dict[str, str] = field(default_factory=dict)
    authored_paths: dict[Path, str] = field(default_factory=dict)
    lambda_counts: defaultdict[tuple[str, int], int] = field(
        default_factory=lambda: defaultdict(int)
    )


@dataclass(slots=True)
class _CppAstCursor:
    """Per-translation-unit Clang AST traversal context."""

    stack: list[dict[str, Any]] = field(default_factory=list)
    location_file: Path | None = None
    location_line: int | None = None
    location_column: int | None = None


@dataclass(slots=True, frozen=True)
class _CppCallableIdentity:
    """Resolved normalized identity for one authored C++ callable declaration."""

    symbol_id: str
    owner_id: str
    owner_kind: OwnerKind
    visibility: Visibility
    qualname: str
    kind: str
    existing: SymbolFact | None = None
    instantiated: bool = False


def _record_cpp_module_owner(facts: _CppTopologyFacts, path: str) -> str:
    """Record and return the normalized module owner for one authored C++ file."""
    owner_id = f"cpp:module:{path}"
    if owner_id not in facts.owners:
        facts.owners[owner_id] = OwnerFact(
            owner_id=owner_id,
            language="cpp",
            kind=OwnerKind.MODULE,
            path=Path(path),
            line=1,
        )
    return owner_id


def _consume_cpp_namespace_declaration(
    facts: _CppTopologyFacts,
    cursor: _CppAstCursor,
    text: str,
    column: int,
) -> bool:
    """Consume one authored namespace declaration when the AST line carries one."""
    namespace = _CPP_NAMESPACE_RE.search(text)
    if namespace is None or column < 0:
        return False
    location_file, start, _end = clang_line_range(
        namespace.group("range"), cursor.location_file
    )
    cursor.location_file = location_file
    path = _cpp_project_path(location_file, facts.authored_paths)
    context: dict[str, Any] = {
        "kind": "namespace",
        "column": column,
        "name": "",
        "owner_id": "",
    }
    if path is not None and start is not None:
        parent_scope = _cpp_scope_qualname(cursor.stack)
        name = namespace.group("name")
        qualname = f"{parent_scope}::{name}" if parent_scope else name
        owner_id = f"cpp:namespace:{qualname}"
        facts.owners[owner_id] = OwnerFact(
            owner_id=owner_id,
            language="cpp",
            kind=OwnerKind.NAMESPACE,
            path=Path(path),
            line=start,
        )
        context.update(name=name, owner_id=owner_id)
    cursor.stack.append(context)
    return True


def _consume_cpp_record_declaration(
    facts: _CppTopologyFacts,
    cursor: _CppAstCursor,
    text: str,
    column: int,
) -> bool:
    """Consume one authored class/struct definition and its architectural owner."""
    record = _CPP_RECORD_RE.search(text)
    if record is None or column < 0:
        return False
    location_file, start, end = clang_line_range(
        record.group("range"), cursor.location_file
    )
    cursor.location_file = location_file
    path = _cpp_project_path(location_file, facts.authored_paths)
    context: dict[str, Any] = {
        "kind": "class",
        "column": column,
        "name": "",
        "owner_id": "",
        "access": "private" if record.group("tag") == "class" else "public",
    }
    if path is not None and start is not None and end is not None:
        parent_scope = _cpp_scope_qualname(cursor.stack)
        name = record.group("name")
        qualname = f"{parent_scope}::{name}" if parent_scope else name
        owner_id = f"cpp:class:{qualname}"
        parent_owner = _cpp_nearest(cursor.stack, "namespace")
        if parent_owner is not None and parent_owner["owner_id"]:
            parent_owner_id = str(parent_owner["owner_id"])
            parent_kind = OwnerKind.NAMESPACE
        else:
            parent_owner_id = _record_cpp_module_owner(facts, path)
            parent_kind = OwnerKind.MODULE
        facts.owners[owner_id] = OwnerFact(
            owner_id=owner_id,
            language="cpp",
            kind=OwnerKind.CLASS,
            path=Path(path),
            line=start,
        )
        facts.symbols[owner_id] = SymbolFact(
            symbol_id=owner_id,
            language="cpp",
            kind="class",
            owner_id=parent_owner_id,
            owner_kind=parent_kind,
            visibility=Visibility.PUBLIC,
            path=Path(path),
            line=start,
            end_line=end,
            lines=end - start + 1,
            name=name,
            qualname=qualname,
        )
        facts.symbol_columns[owner_id] = cursor.location_column or 1
        facts.clang_targets[record.group("id")] = owner_id
        facts.class_by_qualname[qualname] = owner_id
        context.update(name=name, owner_id=owner_id, qualname=qualname)
    cursor.stack.append(context)
    return True


def _consume_cpp_access_declaration(
    cursor: _CppAstCursor,
    text: str,
) -> bool:
    """Consume an explicit C++ access-specifier node for the active class context."""
    access = _CPP_ACCESS_RE.search(text)
    if access is None:
        return False
    class_context = _cpp_nearest(cursor.stack, "class")
    if class_context is not None:
        class_context["access"] = access.group(1)
    return True


def _consume_cpp_concept_declaration(
    facts: _CppTopologyFacts,
    cursor: _CppAstCursor,
    text: str,
    column: int,
) -> bool:
    """Consume one authored named concept as normalized protocol evidence."""
    concept = _CPP_CONCEPT_RE.search(text)
    if concept is None or column < 0:
        return False
    location_file, start, end = clang_line_range(
        concept.group("range"), cursor.location_file
    )
    cursor.location_file = location_file
    path = _cpp_project_path(location_file, facts.authored_paths)
    context: dict[str, Any] = {
        "kind": "concept",
        "column": column,
        "name": "",
        "symbol_id": "",
    }
    if path is not None and start is not None and end is not None:
        scope = _cpp_scope_qualname(cursor.stack)
        name = concept.group("name")
        qualname = f"{scope}::{name}" if scope else name
        symbol_id = f"cpp:concept:{qualname}"
        owner = _cpp_nearest(cursor.stack, "namespace")
        if owner is not None and owner["owner_id"]:
            owner_id = str(owner["owner_id"])
            owner_kind = OwnerKind.NAMESPACE
        else:
            owner_id = _record_cpp_module_owner(facts, path)
            owner_kind = OwnerKind.MODULE
        facts.symbols[symbol_id] = SymbolFact(
            symbol_id=symbol_id,
            language="cpp",
            kind="protocol",
            owner_id=owner_id,
            owner_kind=owner_kind,
            visibility=Visibility.PUBLIC,
            path=Path(path),
            line=start,
            end_line=end,
            lines=end - start + 1,
            name=name,
            qualname=qualname,
        )
        facts.symbol_columns[symbol_id] = cursor.location_column or 1
        facts.clang_targets[concept.group("id")] = symbol_id
        context.update(name=name, symbol_id=symbol_id)
    cursor.stack.append(context)
    return True


def _consume_cpp_template_declaration(
    cursor: _CppAstCursor,
    text: str,
    node: tuple[str, int] | None,
    column: int,
) -> bool:
    """Consume one function-template context from compiler AST evidence."""
    if node is None or node[0] != "FunctionTemplateDecl":
        return False
    range_match = re.search(r"<(?P<range>[^>]+)>", text)
    if range_match is not None:
        location_file, _start, _end = clang_line_range(
            range_match.group("range"), cursor.location_file
        )
        cursor.location_file = location_file
    cursor.stack.append(
        {
            "kind": "template",
            "column": column,
            "protocol_targets": set(),
        }
    )
    return True


def _resolve_cpp_callable_identity(
    facts: _CppTopologyFacts,
    cursor: _CppAstCursor,
    declaration: re.Match[str],
    text: str,
    path: str,
) -> _CppCallableIdentity:
    """Resolve owner, visibility and stable identity for one C++ callable."""
    instantiated_from = _CPP_INSTANTIATED_FROM_RE.search(text)
    if (
        instantiated_from is not None
        and instantiated_from.group("target") in facts.clang_targets
    ):
        existing = facts.symbols[facts.clang_targets[instantiated_from.group("target")]]
        return _CppCallableIdentity(
            symbol_id=existing.symbol_id,
            owner_id=existing.owner_id,
            owner_kind=existing.owner_kind,
            visibility=existing.visibility,
            qualname=existing.qualname,
            kind=existing.kind,
            existing=existing,
            instantiated=True,
        )

    prev_match = re.search(r"\bprev\s+(0x[0-9A-Fa-f]+)\b", text)
    previous_clang_id = prev_match.group(1) if prev_match is not None else ""
    previous_symbol_id = (
        facts.clang_targets[previous_clang_id]
        if previous_clang_id in facts.clang_targets
        else ""
    )
    if previous_symbol_id:
        existing = facts.symbols[previous_symbol_id]
        return _CppCallableIdentity(
            symbol_id=existing.symbol_id,
            owner_id=existing.owner_id,
            owner_kind=existing.owner_kind,
            visibility=existing.visibility,
            qualname=existing.qualname,
            kind=existing.kind,
            existing=existing,
        )

    parent_match = re.search(r"\bparent\s+(0x[0-9A-Fa-f]+)\b", text)
    parent_clang_id = parent_match.group(1) if parent_match is not None else ""
    parent_class_id = (
        facts.clang_targets[parent_clang_id]
        if parent_clang_id in facts.clang_targets
        else ""
    )
    class_context = _cpp_nearest(cursor.stack, "class")
    class_owner_id = parent_class_id
    if class_context is not None and class_context["owner_id"]:
        class_owner_id = str(class_context["owner_id"])

    name = declaration.group("name").split("::")[-1]
    scope = _cpp_scope_qualname(cursor.stack)
    if class_owner_id and class_owner_id in facts.symbols:
        scope = facts.symbols[class_owner_id].qualname
    qualname = f"{scope}::{name}" if scope else name
    signature = declaration.group("sig")
    symbol_id = f"cpp:symbol:{qualname}:{signature}"
    kind = _CPP_CALLABLE_KIND[declaration.group("kind")]

    if class_owner_id:
        access = str(class_context["access"]) if class_context is not None else ""
        return _CppCallableIdentity(
            symbol_id=symbol_id,
            owner_id=class_owner_id,
            owner_kind=OwnerKind.CLASS,
            visibility=_cpp_visibility(access),
            qualname=qualname,
            kind=kind,
        )

    namespace = _cpp_nearest(cursor.stack, "namespace")
    if namespace is not None and namespace["owner_id"]:
        owner_id = str(namespace["owner_id"])
        owner_kind = OwnerKind.NAMESPACE
    else:
        owner_id = _record_cpp_module_owner(facts, path)
        owner_kind = OwnerKind.MODULE
    visibility = Visibility.INTERNAL if " static " in f" {text} " else Visibility.PUBLIC
    return _CppCallableIdentity(
        symbol_id=symbol_id,
        owner_id=owner_id,
        owner_kind=owner_kind,
        visibility=visibility,
        qualname=qualname,
        kind=kind,
    )


def _record_cpp_callable_symbol(
    facts: _CppTopologyFacts,
    declaration: re.Match[str],
    identity: _CppCallableIdentity,
    path: str,
    start: int,
    end: int,
    column: int,
) -> None:
    """Record the widest authored span for one stable callable identity."""
    candidate = SymbolFact(
        symbol_id=identity.symbol_id,
        language="cpp",
        kind=identity.kind,
        owner_id=identity.owner_id,
        owner_kind=identity.owner_kind,
        visibility=identity.visibility,
        path=Path(path),
        line=start,
        end_line=end,
        lines=end - start + 1,
        name=declaration.group("name").split("::")[-1],
        qualname=identity.qualname,
        signature=declaration.group("sig"),
    )
    if identity.existing is None or candidate.lines > identity.existing.lines:
        facts.symbols[identity.symbol_id] = candidate
        facts.symbol_columns[identity.symbol_id] = column
    facts.clang_targets[declaration.group("id")] = identity.symbol_id


def _consume_cpp_variable_declaration(
    cursor: _CppAstCursor,
    text: str,
    node: tuple[str, int] | None,
    column: int,
) -> bool:
    """Open a local-variable context so a child lambda can inherit its reference id."""
    if node is None or node[0] != "VarDecl":
        return False
    variable = _CPP_VAR_RE.search(text)
    if variable is None:
        return False
    cursor.stack.append(
        {
            "kind": "variable",
            "column": column,
            "clang_id": variable.group("id"),
        }
    )
    return True


def _callable_usage_kind(cursor: _CppAstCursor) -> UsageKind:
    """Classify callable consumption from active compiler-proven call contexts."""
    calls = [item for item in cursor.stack if item["kind"] == "call"]
    if any(bool(item["resolved"]) for item in calls):
        return UsageKind.CALLBACK_REGISTRATION
    if calls:
        calls[-1]["resolved"] = True
        return UsageKind.DIRECT_CALL
    return UsageKind.CALLABLE_REFERENCE


def _consume_cpp_lambda_expression(
    facts: _CppTopologyFacts,
    cursor: _CppAstCursor,
    text: str,
    column: int,
) -> bool:
    """Record one authored lambda as a nested callable and typed usage edge."""
    expression = _CPP_LAMBDA_RE.search(text)
    if expression is None or column < 0:
        return False
    location_file, start, end = clang_line_range(
        expression.group("range"), cursor.location_file
    )
    lambda_location = _CPP_LAMBDA_LOCATION_RE.search(text)
    if start is None and lambda_location is not None:
        start = int(lambda_location.group("line"))
        end = start if end is None else end
        if location_file is None:
            location_file = Path(lambda_location.group("path"))
    cursor.location_file = location_file
    path = _cpp_project_path(location_file, facts.authored_paths)
    outer = _cpp_nearest(cursor.stack, "function")
    if (
        path is None
        or start is None
        or end is None
        or outer is None
        or not outer["symbol_id"]
    ):
        cursor.stack.append(
            {
                "kind": "function",
                "column": column,
                "symbol_id": "",
                "line": start or 1,
                "parameter_count": 0,
                "instantiated": False,
            }
        )
        return True

    source_id = str(outer["symbol_id"])
    source = facts.symbols[source_id]
    count_key = (path, start)
    facts.lambda_counts[count_key] += 1
    ordinal = facts.lambda_counts[count_key]
    name = f"<lambda@{start}:{ordinal}>"
    qualname = f"{source.qualname}::{name}"
    symbol_id = f"cpp:lambda:{path}:{start}:{ordinal}"
    facts.symbols[symbol_id] = SymbolFact(
        symbol_id=symbol_id,
        language="cpp",
        kind="function",
        owner_id=source.owner_id,
        owner_kind=source.owner_kind,
        visibility=Visibility.INTERNAL,
        path=Path(path),
        line=start,
        end_line=end,
        lines=end - start + 1,
        name=name,
        qualname=qualname,
        nested=True,
    )
    facts.symbol_columns[symbol_id] = cursor.location_column or 1
    facts.clang_targets[expression.group("id")] = symbol_id
    variable = _cpp_nearest(cursor.stack, "variable")
    if variable is not None:
        facts.clang_targets[str(variable["clang_id"])] = symbol_id
    facts.edges.add(
        UsageEdge(
            source_id=source_id,
            target_id=symbol_id,
            kind=_callable_usage_kind(cursor),
            path=Path(path),
            line=start,
            column=cursor.location_column or 1,
        )
    )
    cursor.stack.append(
        {
            "kind": "function",
            "column": column,
            "symbol_id": symbol_id,
            "line": start,
            "parameter_count": 0,
            "instantiated": False,
        }
    )
    return True


def _consume_cpp_function_declaration(
    facts: _CppTopologyFacts,
    cursor: _CppAstCursor,
    text: str,
    column: int,
) -> bool:
    """Consume one authored C++ function/method declaration or definition."""
    declaration = _CPP_FUNCTION_RE.search(text)
    if declaration is None or column < 0:
        return False
    location_file, start, end = clang_line_range(
        declaration.group("range"), cursor.location_file
    )
    cursor.location_file = location_file
    context: dict[str, Any] = {
        "kind": "function",
        "column": column,
        "symbol_id": "",
        "line": start or 1,
        "parameter_count": 0,
        "instantiated": False,
    }
    path = _cpp_project_path(location_file, facts.authored_paths)
    authored = path is not None and start is not None and end is not None
    if not authored or " implicit " in f" {text} ":
        cursor.stack.append(context)
        return True

    identity = _resolve_cpp_callable_identity(facts, cursor, declaration, text, path)
    _record_cpp_callable_symbol(
        facts,
        declaration,
        identity,
        path,
        start,
        end,
        cursor.location_column or 1,
    )
    context.update(
        symbol_id=identity.symbol_id,
        line=start,
        instantiated=identity.instantiated,
    )

    template = _cpp_nearest(cursor.stack, "template")
    if template is not None:
        for target in sorted(template["protocol_targets"]):
            facts.pending_edges.append(
                (
                    identity.symbol_id,
                    target,
                    UsageKind.PROTOCOL_HOOK,
                    Path(path),
                    start,
                    "high",
                )
            )
    if " virtual" in text or " pure" in text:
        facts.edges.add(
            UsageEdge(
                source_id=identity.symbol_id,
                target_id=identity.owner_id,
                kind=UsageKind.PROTOCOL_HOOK,
                path=Path(path),
                line=start,
                column=cursor.location_column or 1,
            )
        )
    cursor.stack.append(context)
    return True


def _consume_cpp_field_relation(
    facts: _CppTopologyFacts,
    cursor: _CppAstCursor,
    text: str,
) -> bool:
    """Consume one authored class-field declaration."""
    field_match = _CPP_FIELD_RE.search(text)
    if field_match is None:
        return False
    location_file, start, end = clang_line_range(
        field_match.group("range"), cursor.location_file
    )
    cursor.location_file = location_file
    path = _cpp_project_path(location_file, facts.authored_paths)
    class_context = _cpp_nearest(cursor.stack, "class")
    if (
        path is None
        or start is None
        or end is None
        or class_context is None
        or not class_context["owner_id"]
    ):
        return True
    owner_id = str(class_context["owner_id"])
    name = field_match.group("name")
    symbol_id = f"cpp:field:{owner_id}:{name}"
    facts.symbols[symbol_id] = SymbolFact(
        symbol_id=symbol_id,
        language="cpp",
        kind="field",
        owner_id=owner_id,
        owner_kind=OwnerKind.CLASS,
        visibility=_cpp_visibility(str(class_context["access"])),
        path=Path(path),
        line=start,
        end_line=end,
        lines=end - start + 1,
        name=name,
        qualname=f"{facts.symbols[owner_id].qualname}::{name}",
    )
    facts.symbol_columns[symbol_id] = cursor.location_column or 1
    facts.clang_targets[field_match.group("id")] = symbol_id
    return True


def _consume_cpp_inheritance_relation(
    facts: _CppTopologyFacts,
    cursor: _CppAstCursor,
    text: str,
) -> bool:
    """Capture one compiler-emitted base-class relationship for the active class."""
    stripped = text.lstrip(" |`-")
    if not stripped.startswith(("public '", "protected '", "private '")):
        return False
    class_context = _cpp_nearest(cursor.stack, "class")
    if class_context is None or not class_context["owner_id"]:
        return True
    base_match = re.search(
        r"(?:public|protected|private)\s+'[^']+':'(?P<base>[^']+)'",
        text,
    )
    if base_match is None:
        return True
    class_symbol = facts.symbols[str(class_context["owner_id"])]
    facts.pending_bases.append(
        (
            class_symbol.symbol_id,
            base_match.group("base"),
            class_symbol.path,
            class_symbol.line,
        )
    )
    return True


def _consume_cpp_protocol_relation(
    facts: _CppTopologyFacts,
    cursor: _CppAstCursor,
    text: str,
) -> bool:
    """Capture override or named-concept protocol evidence from one AST line."""
    override = _CPP_OVERRIDE_RE.search(text)
    concept_ref = _CPP_CONCEPT_REF_RE.search(text)
    if override is None and concept_ref is None:
        return False
    function = _cpp_nearest(cursor.stack, "function")
    if function is not None and function["symbol_id"]:
        source_id = str(function["symbol_id"])
        target = (
            override.group("target")
            if override is not None
            else concept_ref.group("target")
        )
        kind = UsageKind.OVERRIDE if override is not None else UsageKind.PROTOCOL_HOOK
        source = facts.symbols[source_id]
        facts.pending_edges.append(
            (source_id, target, kind, source.path, source.line, "high")
        )
        return True
    if concept_ref is not None:
        template = _cpp_nearest(cursor.stack, "template")
        if template is not None:
            template["protocol_targets"].add(concept_ref.group("target"))
    return True


def _consume_cpp_parameter_relation(
    facts: _CppTopologyFacts,
    cursor: _CppAstCursor,
    node: tuple[str, int] | None,
) -> bool:
    """Increment the normalized parameter count for one callable parameter node."""
    if node is None or node[0] != "ParmVarDecl":
        return False
    function = _cpp_nearest(cursor.stack, "function")
    if function is None or not function["symbol_id"]:
        return True
    source_id = str(function["symbol_id"])
    count = int(function["parameter_count"]) + 1
    function["parameter_count"] = count
    if count > facts.symbols[source_id].parameter_count:
        facts.symbols[source_id] = replace(
            facts.symbols[source_id], parameter_count=count
        )
    return True


def _consume_cpp_structural_relation(
    facts: _CppTopologyFacts,
    cursor: _CppAstCursor,
    text: str,
    node: tuple[str, int] | None,
) -> None:
    """Dispatch structural AST evidence to stable node-kind handlers."""
    if _consume_cpp_field_relation(facts, cursor, text):
        return
    if _consume_cpp_inheritance_relation(facts, cursor, text):
        return
    if _consume_cpp_protocol_relation(facts, cursor, text):
        return
    _consume_cpp_parameter_relation(facts, cursor, node)


def _consume_cpp_reference_relation(
    facts: _CppTopologyFacts,
    cursor: _CppAstCursor,
    text: str,
    column: int,
) -> None:
    """Capture field/callable usage for the active authored C++ callable."""
    function = _cpp_nearest(cursor.stack, "function")
    if function is None or not function["symbol_id"]:
        return
    source_id = str(function["symbol_id"])
    site_path = _cpp_project_path(cursor.location_file, facts.authored_paths)
    if site_path is None or cursor.location_line is None:
        return
    site_line = cursor.location_line
    site_column = cursor.location_column or 1
    member_ref = _CPP_MEMBER_REF_RE.search(text)
    decl_ref = _CPP_DECL_REF_RE.search(text)
    if member_ref is not None:
        target_clang = member_ref.group("target")
        if bool(function["instantiated"]) and column >= 0:
            cursor.stack.append(
                {
                    "kind": "static_dispatch_candidate",
                    "column": column,
                    "source_id": source_id,
                    "target_clang": target_clang,
                    "path": Path(site_path),
                    "line": site_line,
                    "source_column": site_column,
                    "dispatched": False,
                }
            )
    elif decl_ref is not None:
        target_clang = decl_ref.group("target")
    else:
        return
    if target_clang not in facts.clang_targets:
        return
    target_id = facts.clang_targets[target_clang]
    if target_id not in facts.symbols:
        return
    target_symbol = facts.symbols[target_id]
    if target_symbol.kind == "field":
        usage_kind = UsageKind.FIELD_ACCESS
    elif target_symbol.kind in {*_CPP_CALLABLE_KIND.values(), "function"}:
        usage_kind = _callable_usage_kind(cursor)
    else:
        return
    facts.edges.add(
        UsageEdge(
            source_id=source_id,
            target_id=target_id,
            kind=usage_kind,
            path=Path(site_path),
            line=site_line,
            column=site_column,
        )
    )


def _consume_cpp_static_polymorphic_relation(
    facts: _CppTopologyFacts,
    cursor: _CppAstCursor,
    text: str,
    node: tuple[str, int] | None,
) -> None:
    """Capture compiler-proven CRTP/static-polymorphic dispatch evidence.

    A relation is emitted only for an instantiated template member expression whose
    receiver subtree contains Clang's explicit ``BaseToDerived`` cast evidence.
    """
    if node is None or node[0] != "CXXStaticCastExpr" or "<BaseToDerived" not in text:
        return
    candidate = _cpp_nearest(cursor.stack, "static_dispatch_candidate")
    if candidate is None or bool(candidate["dispatched"]):
        return
    candidate["dispatched"] = True
    facts.pending_static_dispatches.append(
        (
            str(candidate["source_id"]),
            str(candidate["target_clang"]),
            Path(candidate["path"]),
            int(candidate["line"]),
            int(candidate["source_column"]),
        )
    )


def _consume_cpp_call_context(
    cursor: _CppAstCursor,
    node: tuple[str, int] | None,
    column: int,
) -> None:
    """Open one call-expression context so child references can be classified."""
    if node is None or node[0] not in {
        "CallExpr",
        "CXXMemberCallExpr",
        "CXXOperatorCallExpr",
        "CUDAKernelCallExpr",
    }:
        return
    cursor.stack.append(
        {
            "kind": "call",
            "column": column,
            "resolved": False,
        }
    )


def _update_cpp_ast_location(cursor: _CppAstCursor, text: str) -> None:
    """Update Clang's compressed source location without regex on every AST line."""
    range_start = text.find("<")
    if range_start < 0:
        return
    range_end = text.find(">", range_start + 1)
    if range_end < 0:
        return
    start = text[range_start + 1 : range_end].partition(",")[0].strip()
    if start.startswith("col:"):
        cursor.location_column = int(start[4:])
        return
    if start.startswith("line:"):
        line, separator, column = start[5:].partition(":")
        cursor.location_line = int(line)
        if separator:
            cursor.location_column = int(column)
        return
    if start == "invalid sloc":
        return
    location_file, line, _end = clang_line_range(start, cursor.location_file)
    if location_file is not None:
        cursor.location_file = location_file
    if line is not None:
        cursor.location_line = line
    _, separator, column = start.rpartition(":")
    if separator and column.isdigit():
        cursor.location_column = int(column)


def _populate_cpp_sources(
    facts: _CppTopologyFacts,
    snapshot: RepositoryAnalysisSnapshot,
    root: Path,
) -> None:
    """Materialize authored C++ source units for isolated compiler analysis."""
    for path, unit in snapshot.language_units.items():
        if unit.language != "cpp":
            continue
        destination = (root / path).resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(unit.source, encoding="utf-8")
        facts.authored_paths[destination] = path


def _consume_cpp_ast_line(
    facts: _CppTopologyFacts,
    cursor: _CppAstCursor,
    text: str,
) -> None:
    """Route one Clang AST line through normalized semantic handlers."""
    _update_cpp_ast_location(cursor, text)
    if cursor.location_file not in facts.authored_paths:
        return
    node_match = _CPP_AST_NODE_RE.search(text)
    node = (
        (node_match.group("kind"), node_match.start("kind"))
        if node_match is not None
        else None
    )
    column = node[1] if node is not None else -1
    if column >= 0:
        while cursor.stack and int(cursor.stack[-1]["column"]) >= column:
            cursor.stack.pop()
    if _consume_cpp_namespace_declaration(facts, cursor, text, column):
        return
    if _consume_cpp_record_declaration(facts, cursor, text, column):
        return
    if _consume_cpp_access_declaration(cursor, text):
        return
    if _consume_cpp_concept_declaration(facts, cursor, text, column):
        return
    if _consume_cpp_template_declaration(cursor, text, node, column):
        return
    if _consume_cpp_function_declaration(facts, cursor, text, column):
        return
    if _consume_cpp_variable_declaration(cursor, text, node, column):
        return
    if _consume_cpp_lambda_expression(facts, cursor, text, column):
        return
    _consume_cpp_structural_relation(facts, cursor, text, node)
    _consume_cpp_static_polymorphic_relation(facts, cursor, text, node)
    _consume_cpp_reference_relation(facts, cursor, text, column)
    _consume_cpp_call_context(cursor, node, column)


def _consume_cpp_translation_unit(
    facts: _CppTopologyFacts,
    root: Path,
    relative_path: str,
    command: list[str],
    cwd: Path,
) -> None:
    """Run one resolved Clang semantic-provider command and consume its AST evidence."""
    source = (root / relative_path).resolve()
    if source not in facts.authored_paths or not source.is_file():
        return
    process = subprocess.Popen(
        command,
        cwd=cwd,
        text=True,
        encoding="utf-8",
        errors="surrogateescape",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    register_owned_child_process(process)
    try:
        if process.stdout is None or process.stderr is None:
            process.kill()
            process.wait()
            raise RuntimeError(f"无法读取 C++ AST 输出：{relative_path}")
        diagnostics: list[str] = []

        def read_diagnostics() -> None:
            """Drain compiler diagnostics concurrently with AST consumption.

            Returns:
                None. The complete diagnostic stream remains available for the
                translation-unit outcome after stdout reaches EOF.
            """
            diagnostics.extend(process.stderr)

        diagnostic_reader = Thread(target=read_diagnostics, daemon=True)
        diagnostic_reader.start()
        cursor = _CppAstCursor()
        with process.stdout:
            for raw_line in process.stdout:
                _consume_cpp_ast_line(facts, cursor, raw_line.rstrip("\n"))
        return_code = process.wait()
        diagnostic_reader.join()
        stderr = "".join(diagnostics)
    finally:
        unregister_owned_child_process(process)
    if return_code != 0:
        detail = clang_error_detail(stderr)
        raise RuntimeError(f"C++ AST 解析失败 `{relative_path}`：{detail}")


def _cpp_primary_template_qualname(qualname: str) -> str:
    """Collapse template arguments while preserving the qualified primary name."""
    result: list[str] = []
    depth = 0
    for character in qualname:
        if character == "<":
            depth += 1
            continue
        if character == ">" and depth:
            depth -= 1
            continue
        if depth == 0:
            result.append(character)
    return "".join(result)


def _consume_cpp_pending_edges(facts: _CppTopologyFacts) -> None:
    """Resolve ordinary deferred Clang reference edges."""
    for source_id, target_clang, kind, path, line, confidence in facts.pending_edges:
        if target_clang not in facts.clang_targets:
            continue
        facts.edges.add(
            UsageEdge(
                source_id=source_id,
                target_id=facts.clang_targets[target_clang],
                kind=kind,
                path=path,
                line=line,
                confidence=confidence,
            )
        )


def _consume_cpp_pending_bases(facts: _CppTopologyFacts) -> None:
    """Resolve compiler-reported class bases, including template specializations."""
    for source_id, base_qualname, path, line in facts.pending_bases:
        resolved_base = base_qualname
        if resolved_base not in facts.class_by_qualname:
            resolved_base = _cpp_primary_template_qualname(base_qualname)
        if resolved_base not in facts.class_by_qualname:
            continue
        facts.edges.add(
            UsageEdge(
                source_id=source_id,
                target_id=facts.class_by_qualname[resolved_base],
                kind=UsageKind.INHERITANCE,
                path=path,
                line=line,
            )
        )


def _consume_cpp_pending_static_dispatches(facts: _CppTopologyFacts) -> None:
    """Resolve compiler-proven CRTP dispatch after owners and bases are known."""
    callable_kinds = {*_CPP_CALLABLE_KIND.values(), "function"}
    for source_id, target_clang, path, line, column in facts.pending_static_dispatches:
        if target_clang not in facts.clang_targets or source_id not in facts.symbols:
            continue
        target_id = facts.clang_targets[target_clang]
        if target_id not in facts.symbols:
            continue
        source = facts.symbols[source_id]
        target = facts.symbols[target_id]
        if (
            source.owner_kind is not OwnerKind.CLASS
            or target.owner_kind is not OwnerKind.CLASS
            or target.kind not in callable_kinds
        ):
            continue
        inherited = any(
            edge.kind is UsageKind.INHERITANCE
            and edge.source_id == target.owner_id
            and edge.target_id == source.owner_id
            for edge in facts.edges
        )
        if not inherited:
            continue
        facts.edges.add(
            UsageEdge(
                source_id=source_id,
                target_id=target_id,
                kind=UsageKind.STATIC_POLYMORPHIC_DISPATCH,
                path=path,
                line=line,
                confidence="high",
                column=column,
            )
        )


@lru_cache(maxsize=8)
def _cpp_compiler_identity(executable_path: str) -> tuple[str, str] | None:
    """Read the semantic compiler identity once per executable per process."""
    executable = Path(executable_path)
    try:
        binary_digest = hashlib.sha256(executable.read_bytes()).hexdigest()
        version_result = subprocess.run(
            [str(executable), "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if version_result.returncode != 0 or not version_result.stdout.strip():
        return None
    return version_result.stdout.splitlines()[0].strip(), binary_digest


def _cpp_provider_identity(
    spec: Any,
    command: list[str],
    relative_path: str,
    materialized_root: Path,
    source_sha256: str,
) -> tuple[str, str, str, str] | None:
    """Pin a Clang semantic invocation separately from the native build compiler."""
    executable = Path(command[0]).resolve()
    compiler_identity = _cpp_compiler_identity(str(executable))
    if compiler_identity is None:
        return None
    provider_version, binary_digest = compiler_identity
    provider = (
        "clang-ast-gcc-compatible"
        if getattr(spec, "family", None) is not None and str(spec.family.value) == "gcc"
        else "clang-ast"
    )
    toolchain_id = (
        f"native={spec.family.value}:{spec.compiler};semantic={provider_version};"
        f"clang_sha256={binary_digest}"
    )
    normalized_command = [
        argument.replace(str(materialized_root), "<snapshot>") for argument in command
    ]
    invocation_digest = hashlib.sha256(
        json.dumps(
            {
                "provider": provider,
                "provider_version": provider_version,
                "toolchain_id": toolchain_id,
                "relative_path": relative_path,
                "native_arguments": list(spec.arguments),
                "semantic_command": normalized_command,
                "source_sha256": source_sha256,
                "normalization": "gcc-cxx20-warning-and-fconcepts-v1",
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    return provider, provider_version, toolchain_id, invocation_digest


def _cpp_source_evidence(
    snapshot: RepositoryAnalysisSnapshot,
    path: Path,
    line: int,
    provider: str,
    provider_version: str,
    toolchain_id: str,
    invocation_digest: str,
    capability: EvidenceCapability = EvidenceCapability.SOURCE_BOUND_MAY,
    unknown_reason: str = "",
    column: int = 1,
    source_sha256: str | None = None,
) -> SourceEvidence | None:
    """Pin one Clang AST fact to its authored file and exact provider invocation."""
    relative = path.as_posix()
    unit = snapshot.language_units.get(relative)
    if unit is None:
        return None
    return SourceEvidence(
        path=path,
        line=max(1, line),
        column=max(1, column),
        source_sha256=(
            source_sha256
            if source_sha256 is not None
            else hashlib.sha256(unit.source.encode("utf-8")).hexdigest()
        ),
        provider=provider,
        provider_version=provider_version,
        toolchain_id=toolchain_id,
        invocation_digest=invocation_digest,
        capability=capability,
        unknown_reason=unknown_reason,
    )


def _attach_cpp_source_evidence(
    facts: _CppTopologyFacts,
    snapshot: RepositoryAnalysisSnapshot,
    provider: str,
    provider_version: str,
    toolchain_id: str,
    invocation_digest: str,
    capability: EvidenceCapability = EvidenceCapability.SOURCE_BOUND_MAY,
    unknown_reason: str = "",
    source_hashes: dict[str, str] | None = None,
) -> None:
    """Attach immutable source evidence to facts from one compiler AST invocation."""
    facts.symbols = {
        symbol_id: replace(
            symbol,
            evidence=_cpp_source_evidence(
                snapshot,
                symbol.path,
                symbol.line,
                provider,
                provider_version,
                toolchain_id,
                invocation_digest,
                capability,
                unknown_reason,
                column=facts.symbol_columns.get(symbol_id, 1),
                source_sha256=(source_hashes or {}).get(symbol.path.as_posix()),
            ),
        )
        for symbol_id, symbol in facts.symbols.items()
    }
    facts.owners = {
        owner_id: replace(
            owner,
            evidence=_cpp_source_evidence(
                snapshot,
                owner.path,
                owner.line,
                provider,
                provider_version,
                toolchain_id,
                invocation_digest,
                capability,
                unknown_reason,
                source_sha256=(source_hashes or {}).get(owner.path.as_posix()),
            ),
        )
        for owner_id, owner in facts.owners.items()
    }
    facts.edges = {
        replace(
            edge,
            evidence=_cpp_source_evidence(
                snapshot,
                edge.path,
                edge.line,
                provider,
                provider_version,
                toolchain_id,
                invocation_digest,
                capability,
                unknown_reason,
                column=edge.column,
                source_sha256=(source_hashes or {}).get(edge.path.as_posix()),
            ),
        )
        for edge in facts.edges
    }


def cpp_topology(
    snapshot: RepositoryAnalysisSnapshot,
    paths: list[str],
    fallback_clang: str | None,
    unit_results: list[dict[str, Any]] | None = None,
    partial_symbols: list[SymbolFact] | None = None,
    partial_owners: list[OwnerFact] | None = None,
    partial_edges: list[UsageEdge] | None = None,
) -> RepositoryTopology:
    """Project compiler-proven C++ owner/reuse facts into normalized topology.

    Clang node ids are transient resolution keys scoped to one compiler process. Stable
    graph identities use authored qualified names and signatures. Translation units are
    analyzed in a bounded pool; successful facts are source-bound, while partial AST facts
    from failed units are retained only as UNKNOWN/low-confidence observations.

    Args:
        snapshot: Shared repository source snapshot.
        paths: Repository-relative C++ translation units to inspect.
        fallback_clang: Best-effort Clang executable used only when no authoritative build contract exists.
        unit_results: Optional per-TU provider outcome ledger, kept in request order.
        partial_symbols: Optional sink for source-located declarations from failed TUs.
        partial_owners: Optional sink for owners of UNKNOWN partial declarations.
        partial_edges: Optional sink for low-confidence UNKNOWN relations from failed TUs.
            These sinks are intended for read-only evidence views, never quality-rule truth.

    Returns:
        Normalized C++ symbols, owners, and typed usage edges.
    """
    facts = _CppTopologyFacts()
    facts.source_hashes = {
        path: hashlib.sha256(unit.source.encode("utf-8")).hexdigest()
        for path, unit in snapshot.language_units.items()
        if unit.language == "cpp"
    }
    with tempfile.TemporaryDirectory(prefix="rqg-cpp-topology-") as directory:
        root = Path(directory).resolve()
        _populate_cpp_sources(facts, snapshot, root)
        requested_paths = sorted(dict.fromkeys(paths))
        include_args_by_path = clang_include_args(snapshot, root, requested_paths)
        build_specs = load_compilation_database(snapshot)

        def analyze_unit(
            relative_path: str,
        ) -> tuple[_CppTopologyFacts, dict[str, Any]]:
            """Analyze one translation unit without mutating the shared merge target."""
            spec = build_specs.get(relative_path)
            invocation = cpp_semantic_invocation(
                relative_path,
                root,
                build_specs,
                fallback_clang,
                include_args_by_path[relative_path],
            )
            exploratory = False
            if invocation is None and relative_path not in build_specs:
                invocation = exploratory_clang_invocation(
                    fallback_clang,
                    root / relative_path,
                    root,
                    include_args_by_path[relative_path],
                )
                exploratory = invocation is not None
            unit_facts = _CppTopologyFacts(
                authored_paths=facts.authored_paths,
                source_hashes=facts.source_hashes,
            )
            if invocation is None:
                return unit_facts, {
                    "path": relative_path,
                    "status": "UNAVAILABLE_NO_COMPATIBLE_PROVIDER",
                    "native_family": spec.family.value if spec else "unknown",
                }
            command, cwd = invocation
            identity = None
            if spec is not None and not exploratory:
                source_sha256 = facts.source_hashes.get(relative_path, "")
                identity = _cpp_provider_identity(
                    spec, command, relative_path, root, source_sha256
                )
            failed_detail = ""
            try:
                _consume_cpp_translation_unit(
                    unit_facts, root, relative_path, command, cwd
                )
            except RuntimeError as error:
                failed_detail = str(error)
            _consume_cpp_pending_edges(unit_facts)
            _consume_cpp_pending_bases(unit_facts)
            _consume_cpp_pending_static_dispatches(unit_facts)
            if spec is not None and not exploratory:
                if identity is None:
                    result = {
                        "path": relative_path,
                        "status": "UNPINNED_PROVIDER",
                        "native_family": spec.family.value,
                        "symbols": len(unit_facts.symbols),
                        "edges": len(unit_facts.edges),
                    }
                else:
                    capability = (
                        EvidenceCapability.UNKNOWN
                        if failed_detail
                        else EvidenceCapability.SOURCE_BOUND_MAY
                    )
                    unknown_reason = (
                        "Clang semantic AST was partial because the translation unit emitted compiler errors."
                        if failed_detail
                        else ""
                    )
                    _attach_cpp_source_evidence(
                        unit_facts,
                        snapshot,
                        *identity,
                        capability=capability,
                        unknown_reason=unknown_reason,
                        source_hashes=facts.source_hashes,
                    )
                    if failed_detail:
                        unit_facts.edges = {
                            replace(edge, confidence="low") for edge in unit_facts.edges
                        }
                    result = {
                        "path": relative_path,
                        "status": (
                            "PARTIAL"
                            if failed_detail and unit_facts.symbols
                            else "FAILED"
                            if failed_detail
                            else "PASS"
                        ),
                        "native_family": spec.family.value,
                        "provider": identity[0],
                        "provider_version": identity[1],
                        "symbols": len(unit_facts.symbols),
                        "edges": len(unit_facts.edges),
                        **({"detail": failed_detail[-1600:]} if failed_detail else {}),
                    }
            else:
                result = {
                    "path": relative_path,
                    "status": (
                        "EXPLORATORY_FAILED"
                        if exploratory and failed_detail
                        else "EXPLORATORY"
                        if exploratory
                        else "PASS"
                    ),
                    "native_family": "unknown",
                    "symbols": len(unit_facts.symbols),
                    "edges": len(unit_facts.edges),
                    **({"detail": failed_detail[-1600:]} if failed_detail else {}),
                }
            return unit_facts, result

        worker_count = min(4, max(1, len(requested_paths)))
        with ThreadPoolExecutor(max_workers=worker_count) as pool:
            analyzed = list(pool.map(analyze_unit, requested_paths))

        def evidence_rank(item: SourceEvidence | None) -> tuple[int, str]:
            """Prefer compiler-bound facts over partial/unknown observations."""
            if item is None:
                return (0, "")
            rank = {
                EvidenceCapability.UNKNOWN: 1,
                EvidenceCapability.SOURCE_BOUND_MAY: 2,
                EvidenceCapability.VERIFIED_MUST: 3,
            }[item.capability]
            return rank, item.invocation_digest

        def confidence_rank(value: str) -> int:
            return {"low": 1, "medium": 2, "high": 3}.get(value, 0)

        edge_index: dict[tuple[object, ...], UsageEdge] = {}
        for unit_facts, result in analyzed:
            if unit_results is not None:
                unit_results.append(result)
            if result["status"] in {"PARTIAL", "FAILED", "EXPLORATORY_FAILED"}:
                if (
                    partial_symbols is not None
                    and result["status"] == "PARTIAL"
                    and result.get("native_family") == "gcc"
                ):
                    partial_symbols.extend(
                        symbol
                        for symbol in unit_facts.symbols.values()
                        if symbol.evidence is not None
                        and symbol.evidence.capability is EvidenceCapability.UNKNOWN
                    )
                    if partial_owners is not None:
                        partial_owners.extend(
                            owner
                            for owner in unit_facts.owners.values()
                            if owner.evidence is not None
                            and owner.evidence.capability is EvidenceCapability.UNKNOWN
                        )
                    if partial_edges is not None:
                        partial_edges.extend(
                            edge
                            for edge in unit_facts.edges
                            if edge.evidence is not None
                            and edge.evidence.capability is EvidenceCapability.UNKNOWN
                        )
                # Failed TU facts remain excluded from quality-rule topology. Explicit
                # UNKNOWN sinks are available to read-only evidence/catalog projections.
                continue
            for symbol_id, symbol in unit_facts.symbols.items():
                previous = facts.symbols.get(symbol_id)
                if previous is None or evidence_rank(symbol.evidence) > evidence_rank(
                    previous.evidence
                ):
                    facts.symbols[symbol_id] = symbol
            for owner_id, owner in unit_facts.owners.items():
                previous = facts.owners.get(owner_id)
                if previous is None or evidence_rank(owner.evidence) > evidence_rank(
                    previous.evidence
                ):
                    facts.owners[owner_id] = owner
            for edge in unit_facts.edges:
                key = (
                    edge.source_id,
                    edge.target_id,
                    edge.kind,
                    edge.path,
                    edge.line,
                    edge.column,
                )
                previous = edge_index.get(key)
                candidate_rank = (
                    confidence_rank(edge.confidence),
                    evidence_rank(edge.evidence),
                )
                previous_rank = (
                    (
                        confidence_rank(previous.confidence),
                        evidence_rank(previous.evidence),
                    )
                    if previous is not None
                    else (-1, (0, ""))
                )
                if previous is None or candidate_rank > previous_rank:
                    edge_index[key] = edge
        facts.edges = set(edge_index.values())
    return RepositoryTopology(
        symbols=tuple(sorted(facts.symbols.values(), key=lambda item: item.symbol_id)),
        owners=tuple(sorted(facts.owners.values(), key=lambda item: item.owner_id)),
        edges=tuple(
            sorted(
                facts.edges,
                key=lambda item: (
                    item.path.as_posix(),
                    item.line,
                    item.column,
                    item.source_id,
                    item.target_id,
                    item.kind,
                ),
            )
        ),
    )


def _source_call_inventory(path: str, source: bytes, root=None) -> RepositoryTopology | None:
    """只枚举无预处理、无重载的独立自由函数。每条边还须通过原生绑定复核。"""
    from .syntax_projection import offline_parser

    if root is None:
        library, parser = offline_parser("cpp", path)
        root = parser.parse(source).root_node
    if root.has_error:
        return None
    owner = OwnerFact(path, "cpp", OwnerKind.MODULE, Path(path), 1)
    symbols = {}
    bodies = {}
    for node in root.named_children:
        if node.type == "comment":
            continue
        if node.type != "function_definition":
            return None
        decl = node.child_by_field_name("declarator")
        body = node.child_by_field_name("body")
        if decl is None or decl.type != "function_declarator" or body is None:
            return None
        identifier = decl.child_by_field_name("declarator")
        if identifier is None or identifier.type != "identifier":
            return None
        name = identifier.text.decode()
        if name in symbols:
            return None
        private = any(
            child.type == "storage_class_specifier" and child.text == b"static"
            for child in node.named_children
        )
        start = node.start_point[0] + 1
        end = node.end_point[0] + 1
        symbols[name] = SymbolFact(
            f"{path}::{name}", "cpp", "function", path, OwnerKind.MODULE,
            Visibility.INTERNAL if private else Visibility.PUBLIC,
            Path(path), start, end, end - start + 1, name=name, qualname=name,
            exported=not private,
        )
        bodies[name] = body
    # 参数遮蔽和默认表达式中的引用都破坏“仅由函数体调用”的前提。
    for body in bodies.values():
        decl = body.parent.child_by_field_name("declarator")
        parameters = decl.child_by_field_name("parameters")
        if parameters is None or body.type != "compound_statement":
            return None
        pending = [parameters]
        while pending:
            node = pending.pop()
            if node.type.startswith("preproc_") or (
                node.type == "identifier" and node.text.decode() in symbols
            ):
                return None
            pending.extend(node.named_children)
    edges = []
    for name, body in bodies.items():
        for statement in body.named_children:
            pending = [statement]
            seen_call = False
            while pending:
                node = pending.pop()
                if node.type.startswith("preproc_") or node.type in {
                    "lambda_expression", "qualified_identifier", "field_expression",
                }:
                    return None
                if node.type == "identifier" and node.text.decode() in symbols:
                    parent = node.parent
                    if (seen_call or parent.type != "call_expression"
                            or parent.child_by_field_name("function") != node):
                        return None
                    seen_call = True
                    line, column = node.start_point
                    edges.append(UsageEdge(
                        symbols[name].symbol_id, symbols[node.text.decode()].symbol_id,
                        UsageKind.DIRECT_CALL, Path(path), line + 1, column=column + 1,
                    ))
                pending.extend(node.named_children)
    return RepositoryTopology(tuple(symbols.values()), (owner,), tuple(edges))


def _compiled_call_inventory(snapshot, path, build_root):
    """已有编译合同可为复杂单元补充证据。"""
    import shutil

    # Git revision compilation databases may contain the original workspace's
    # absolute paths. Resolve their recorded command there, while Clang reads
    # only the revision snapshot's independently materialized source bytes.
    build_snapshot = replace(snapshot, root=build_root) if build_root else snapshot
    spec = load_compilation_database(build_snapshot).get(path)
    if spec is None:
        return None
    try:
        database_path = spec.database.relative_to(build_snapshot.root).as_posix()
    except ValueError:
        return None
    recorded_database = snapshot.native_project_configs.get(database_path)
    if recorded_database is None:
        return None
    # Worktree loading consults the physical build database; ensure Clang
    # cannot consume a different build contract from the captured snapshot.
    if snapshot.label in {"WORKTREE", "DIRECTORY"} and (
        spec.database.read_text(encoding="utf-8") != recorded_database
    ):
        raise ValueError("C++ compilation database changed during scan")
    results: list[dict[str, Any]] = []
    topology = cpp_topology(
        build_snapshot, [path], shutil.which("clang++"), unit_results=results
    )
    if snapshot.label in {"WORKTREE", "DIRECTORY"} and (
        spec.database.read_text(encoding="utf-8") != recorded_database
    ):
        raise ValueError("C++ compilation database changed during scan")
    if (
        len(results) != 1
        or results[0].get("status") != "PASS"
        or results[0].get("native_family") != "clang"
        or not topology.edges
    ):
        return None
    return topology


def native_certified_cpp_calls(
    snapshot: RepositoryAnalysisSnapshot,
    *,
    build_root: Path | None = None,
) -> tuple[RepositoryTopology, dict[str, object]] | None:
    """Return a strictly corroborated single-TU C++ topology, or no proof.

    An independent syntax or compiler inventory is required. Graph contributes exact native
    call identities and bindings, never a separate name-derived graph.
    Unsupported translation units retain their existing audit behavior.

    Args:
        snapshot: Captured source and compilation configuration to corroborate.
        build_root: Optional workspace root used to resolve recorded build commands.

    Returns:
        The verified topology and native call receipt, or None when proof is unavailable.
    """
    import shutil

    from .config import get_graph_cli_executable
    from .evidence_lookup import graph_session, native_source_bytes, query_graph
    from .native_schema_references import native_query_root

    if shutil.which(get_graph_cli_executable()) is None:
        return None
    paths = [
        path
        for path in snapshot.language_paths
        if snapshot.language_units[path].language in {"c", "cpp"}
    ]
    # No cross-TU or header alias claims until those incoming references have
    # a closed native/compiler inventory.
    if len(paths) != 1 or not paths[0].lower().endswith((".cpp", ".cc", ".cxx")):
        return None
    path = paths[0]
    source = snapshot.language_units[path].source.encode("utf-8")
    topology = _source_call_inventory(path, source)
    provider = "tree-sitter+bifrost"
    if topology is None:
        if not shutil.which("clang++"):
            return None
        topology = _compiled_call_inventory(snapshot, path, build_root)
        provider = "clang+bifrost"
    if topology is None or not topology.edges:
        return None
    if any(symbol.path.as_posix() != path for symbol in topology.symbols):
        return None
    direct = [edge for edge in topology.edges if edge.kind is UsageKind.DIRECT_CALL]
    if not direct or any(
        edge.confidence != "high" or edge.path.as_posix() != path for edge in direct
    ):
        return None
    digest = hashlib.sha256(source).hexdigest()
    offsets = [0]
    for line in source.split(b"\n"):
        offsets.append(offsets[-1] + len(line) + 1)

    # Exact path/line/name/range uniqueness is mandatory (e.g. same-line
    # overloads are open). Identity itself comes from native plus independent inventory.
    def symbol_for(identity: dict[str, object]) -> SymbolFact | None:
        """按同源文件、声明名称和范围关联唯一的候选符号。

        Args:
            identity: 原生调用目标的快照摘要、源码位置和声明身份。

        Returns:
            与当前源码字节一致且范围唯一的符号；缺失、歧义或快照不符时为 None。
        """
        location = identity.get("source")
        if (
            not identity.get("snapshot_match")
            or identity.get("source_sha256") != digest
            or not isinstance(location, dict)
        ):
            return None
        segments = location.get("declaration_segments")
        span = location.get("source_range")
        if (
            location.get("source_path") != path
            or not isinstance(segments, list)
            or not segments
            or not isinstance(span, dict)
        ):
            return None
        choices = [
            s
            for s in topology.symbols
            if s.path.as_posix() == path
            and s.name == segments[-1]
            and s.line == span.get("start_line")
            and s.end_line == span.get("end_line")
        ]
        return choices[0] if len(choices) == 1 else None

    with native_query_root(snapshot) as root, graph_session(root, timeout_seconds=120):
        declarations = query_graph(root, "declarations")
        native = query_graph(root, "flow-state", file=path)
        if declarations.query_failed or native.query_failed:
            raise RuntimeError("Native C++ Graph query failed")
        if native.snapshot.get("sha256") != declarations.snapshot.get("sha256"):
            raise ValueError("Native C++ source snapshot changed")
        if native_source_bytes(root, declarations, {path}).get(path) != source:
            raise ValueError("Native C++ source bytes changed")
    projected = native.coverage.get("native_semantics")
    if (
        not isinstance(projected, dict)
        or projected.get("source_sha256") != digest
        or not native.snapshot.get("sha256")
        or not native.provider_run.get("sha256")
    ):
        return None
    native_calls = {}
    for procedure in projected["procedures"]:
        owner = symbol_for(procedure["identity"])
        if owner is None:
            return None
        evidence = {row["evidence_id"]: row for row in procedure["evidence"]}
        # Only per-call dispatch gaps can be discharged by the matching
        # exhaustive candidate check below. Unscoped missing calls remain open.
        for gap in procedure["gaps"]:
            if gap["capability"] not in {"calls", "callable_references"}:
                continue
            subject = gap["subject"]
            if not any(
                call["point_id"] == gap["point_id"]
                and (
                    (
                        gap["capability"] == "calls"
                        and subject == {"kind": "call_site", "id": call["call_site_id"]}
                    )
                    or (
                        gap["capability"] == "callable_references"
                        and subject == {"kind": "value", "id": call["callee_value_id"]}
                    )
                )
                for call in procedure["calls"]
            ):
                return None
        for call in procedure["calls"]:
            loc = call.get("source")
            proof = evidence.get(call["evidence_id"])
            if (
                call["invocation_mode"] != "ordinary"
                or call["execution_timing"] != "same_evaluation"
                or not isinstance(loc, dict)
                or loc.get("source_path") != path
                or not proof
                or proof["proof"] != "proven"
                or proof["completeness"] != "complete"
            ):
                return None
            span = loc.get("source_range")
            dispatch = call["dispatch"]
            candidates = dispatch.get("candidates") or []
            if (
                not isinstance(span, dict)
                or dispatch.get("outcome") != "complete"
                or dispatch.get("coverage") != "exhaustive"
                or dispatch.get("boundaries")
                or len(candidates) != 1
            ):
                return None
            candidate = candidates[0]
            target = symbol_for(candidate["target"])
            bindings = candidate["call_bindings"]
            if (
                target is None
                or candidate["proof"] != "proven"
                or candidate["completeness"] != "complete"
                or bindings.get("outcome") != "complete"
                or bindings.get("coverage") != "exhaustive"
            ):
                return None
            groups = [b for b in bindings["bindings"] if b["kind"] == "argument_group"]
            mappings = [m for group in groups for m in group["mappings"]]
            if (
                any(group["coverage"] != "exhaustive" for group in groups)
                or any(
                    m["proof"] != "proven"
                    or m["completeness"] != "complete"
                    or m["actual"]["procedure"]["procedure_wire_id"]
                    != procedure["identity"]["procedure_wire_id"]
                    or m["formal"]["procedure"]["procedure_wire_id"]
                    != candidate["target"]["procedure_wire_id"]
                    for m in mappings
                )
                or sorted(
                    (m["source_index"], m["actual"]["value_id"]) for m in mappings
                )
                != sorted(
                    (i, arg["value_id"]) for i, arg in enumerate(call["arguments"])
                )
            ):
                return None
            start = span.get("start_byte")
            line = span.get("start_line")
            if (
                not isinstance(start, int)
                or not isinstance(line, int)
                or not (1 <= line < len(offsets))
            ):
                return None
            key = (
                owner.symbol_id,
                target.symbol_id,
                path,
                line,
                start - offsets[line - 1] + 1,
            )
            if key in native_calls:
                return None
            native_calls[key] = {
                "call_site_id": call["call_site_id"],
                "source_range": span,
                "callee": candidate["target"],
                "bindings": bindings,
            }
    inventory_keys = [
        (e.source_id, e.target_id, e.path.as_posix(), e.line, e.column) for e in direct
    ]
    if (
        len(set(inventory_keys)) != len(inventory_keys)
        or set(inventory_keys) != native_calls.keys()
    ):
        return None
    return topology, {
        "provider": provider,
        "source_path": path,
        "source_sha256": digest,
        "source_snapshot_sha256": native.snapshot["sha256"],
        "provider_run_sha256": native.provider_run["sha256"],
        "calls": list(native_calls.values()),
    }
