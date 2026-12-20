"""从统一多语言源码事实生成可增量更新的 API 目录并提供 BM25 召回。"""

from __future__ import annotations

import ast
import bisect
import hashlib
import json
import math
import re
import shutil
import sqlite3
from contextlib import closing
import sys
import time
from collections import Counter, defaultdict, deque
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from tree_sitter import Node, Parser, Tree

from .analysis_snapshot import (
    LanguageUnit,
    RepositoryAnalysisSnapshot,
    python_units,
    store_content_bytes,
)
from . import catalog_storage as storage
from .config import (
    GuardConfig,
    graph_cache_key,
    is_test_path,
    is_tool_generated_path,
    private_cache_directory,
)
from .cpp_build_contract import load_compilation_database
from .cpp_topology import cpp_topology
from .evidence_lookup import (
    graph_session,
    native_source_bytes,
    query_graph,
)
from .audit_target import AuditTarget
from .project_profiles import (
    ProjectProfile,
    apply_project_profile,
    resolve_profile_reference,
    get_project_profile,
)
from .source_inputs import (
    audit_project_config,
    native_project_config,
    script_project_config,
    source_language,
    unsupported_source_language,
)
from .topology_facts import SymbolFact
from .worktree_content import WorktreeReader, WorktreeReadStats, git_worktree_paths

_API_SCHEMA = "repository-quality-guard/api-catalog-v3"
_FIELD_WEIGHTS = {
    "symbol": 5.0,
    "signature": 3.0,
    "docstring": 2.0,
    "path": 1.2,
    "types": 2.5,
    "comments": 2.0,
    "aliases": 2.0,
}
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_CJK_WHOLE_TOKEN_MAX = 4
_CJK_TRIGRAM_MIN = 3
_WORD = re.compile(r"[\u4e00-\u9fff]+|\d+(?:\.\d+)?|[^\W\d_](?:(?![\u4e00-\u9fff])\w)*")


@dataclass(slots=True, frozen=True)
class _ApiRecord:
    """保存声明或样式资源的静态检索事实。"""

    symbol: str
    kind: str
    path: str
    line: int
    signature: str
    docstring: str
    types: str
    visibility: str
    language: str = "python"
    provider: str = "python-ast"
    binding: str = "SOURCE_OBSERVED"
    provider_version: str = ""
    toolchain_id: str = ""
    invocation_digest: str = ""
    unknown_reason: str = ""
    symbol_id: str = ""
    source_sha256: str = ""
    source_snapshot_sha256: str = ""
    source_start_byte: int = 0
    source_end_byte: int = 0
    source_end_line: int = 0
    declaration_provider: str = "bifrost-native"
    declaration_invocation_digest: str = ""
    provider_language: str = ""
    declaration_role: str = ""
    comments: str = ""
    aliases: str = ""
    alias_sources: str = ""


@dataclass(slots=True, frozen=True)
class _ApiSearchHit:
    """保存一次 API BM25 检索命中及其得分。"""

    record: _ApiRecord
    score: float
    matched_fields: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()


@dataclass(slots=True, frozen=True)
class _FileState:
    """保存单个生产源码文件的增量目录状态。"""

    digest: str
    size: int
    mtime_ns: int


def apply_search_strategy(
    profile: ProjectProfile | None,
    query: str,
    hits: list[Any],
    root: Path,
    limit: int,
) -> list[Any]:
    """Apply one optional Profile-owned reranker to Core BM25 hits.

    Args:
        profile: Frozen project Profile, or None for generic policy.
        query: User search query.
        hits: Core-owned BM25 hit objects.
        root: Repository root supplied as reranking evidence.
        limit: Maximum number of hits returned to the caller.

    Returns:
        Reordered or filtered subset of the original Core hit objects.

    Raises:
        ValueError: A Profile synthesizes objects outside the Core result set.
    """
    if profile is None or profile.search_strategy is None:
        return hits
    strategy = profile.search_strategy()
    reranked = list(strategy.rerank(query, tuple(hits), root))
    if any(item not in hits for item in reranked):
        raise ValueError(
            "Profile SearchStrategy may only rerank/filter Core search hits"
        )
    return reranked[:limit]


def _render(node: ast.AST | None) -> str:
    """把 AST 节点稳定渲染为源码声明文本。"""
    if node is None:
        return ""
    return ast.unparse(node)


def _argument_text(arguments: ast.arguments) -> str:
    """渲染函数参数和类型注解，不执行目标模块。"""
    parts: list[str] = []
    positional = [*arguments.posonlyargs, *arguments.args]
    default_offset = len(positional) - len(arguments.defaults)
    for index, argument in enumerate(positional):
        item = argument.arg
        if argument.annotation is not None:
            item += f": {_render(argument.annotation)}"
        if index >= default_offset:
            item += f" = {_render(arguments.defaults[index - default_offset])}"
        parts.append(item)
    if arguments.vararg is not None:
        item = f"*{arguments.vararg.arg}"
        if arguments.vararg.annotation is not None:
            item += f": {_render(arguments.vararg.annotation)}"
        parts.append(item)
    elif arguments.kwonlyargs:
        parts.append("*")
    for argument, default in zip(
        arguments.kwonlyargs, arguments.kw_defaults, strict=True
    ):
        item = argument.arg
        if argument.annotation is not None:
            item += f": {_render(argument.annotation)}"
        if default is not None:
            item += f" = {_render(default)}"
        parts.append(item)
    if arguments.kwarg is not None:
        item = f"**{arguments.kwarg.arg}"
        if arguments.kwarg.annotation is not None:
            item += f": {_render(arguments.kwarg.annotation)}"
        parts.append(item)
    return ", ".join(parts)


def _type_text(node: ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    """汇总类基类、参数和返回类型，供接口能力检索加权。"""
    values: list[str] = []
    if isinstance(node, ast.ClassDef):
        values.extend(_render(base) for base in node.bases)
    else:
        arguments = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
        if node.args.vararg is not None:
            arguments.append(node.args.vararg)
        if node.args.kwarg is not None:
            arguments.append(node.args.kwarg)
        values.extend(_render(argument.annotation) for argument in arguments)
        values.append(_render(node.returns))
    return " ".join(value for value in values if value)


def _record(
    node: ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef,
    module: str,
    qualname: str,
    kind: str,
    path: str,
) -> _ApiRecord:
    """从单个定义节点构造接口检索记录。"""
    if isinstance(node, ast.ClassDef):
        bases = ", ".join(_render(base) for base in node.bases)
        signature = f"class {qualname}" + (f"({bases})" if bases else "")
    else:
        signature = f"{qualname}({_argument_text(node.args)})"
        return_type = _render(node.returns)
        if return_type:
            signature += f" -> {return_type}"
    name = qualname.rsplit(".", 1)[-1]
    private = name.startswith("_") and not (
        name.startswith("__") and name.endswith("__")
    )
    return _ApiRecord(
        symbol=f"{module}.{qualname}" if module else qualname,
        kind=kind,
        path=path,
        line=node.lineno,
        signature=signature,
        docstring=ast.get_docstring(node, clean=True) or "",
        types=_type_text(node),
        visibility="private" if private else "public",
        language="python",
        provider="python-ast",
        binding="SOURCE_OBSERVED",
    )


_CATALOG_LANGUAGES = {
    "python",
    "javascript",
    "typescript",
    "cpp",
    "html",
    "java",
    "go",
    "rust",
    "c",
    "css",
    "header",
}


def _catalog_language(path: str, config: GuardConfig) -> str:
    """Keep the provider label separate from the source language."""
    language = source_language(path, config) or unsupported_source_language(
        path, config
    )
    return "header" if language == "cpp" and path.endswith(".h") else language


def _qualified(record: _ApiRecord) -> str:
    """Remove display provenance without losing receiver names."""
    return record.symbol.split("::")[-1].split("@")[0]


def _attach_aliases(root, documents, records):
    """Join exact inline code citations to declarations on each bilingual line."""
    aliases = defaultdict(list)
    with WorktreeReader(root, shared_reads=True) as reader:
        for path, expected in documents.items():
            status = reader.inspect(path)
            if status is None or not status.regular:
                raise ValueError(f"目录说明已删除: {path}")
            digest, data = reader.read(path, status, include_body=True)
            if digest != expected or data is None:
                raise ValueError(f"目录说明已变化: {path}")
            for number, line in enumerate(
                data.decode("utf-8", "replace").splitlines(), 1
            ):
                if "`" not in line or not re.search(r"[一-鿿]", line):
                    continue
                for name in re.findall(r"`([A-Za-z_$][.\w$]*)(?:\(\))?`", line):
                    aliases[name].append((line, f"{path}:{number}"))
    for index, record in enumerate(records):
        refs = [
            ref
            for key in dict.fromkeys(
                [_qualified(record), _qualified(record).rsplit(".", 1)[-1]]
            )
            for ref in aliases.get(key, ())
        ]
        if refs:
            records[index] = replace(
                record,
                aliases="\n".join(line for line, _ in refs),
                alias_sources="\n".join(source for _, source in refs),
            )


def _unlisted_naming_inputs(paths: tuple[str, ...]) -> list[str]:
    """Include ancestor metadata read directly by the Python and Rust adapters.

    Git may omit these paths from the normal source listing. They influence
    qualified names but must never become searchable source records.
    """
    markers = {
        ".py": ("pyproject.toml", "setup.py", "__init__.py"),
        ".rs": ("Cargo.toml",),
    }
    visited = set()
    dependencies = set()
    for relative in paths:
        if not relative.endswith((".py", ".rs")) or is_tool_generated_path(relative):
            continue
        path = Path(relative)
        suffix = relative[-3:]
        for parent in path.parents:
            key = (suffix, parent)
            if key in visited:
                break
            visited.add(key)
            dependencies.update((parent / name).as_posix() for name in markers[suffix])
    return sorted(dependencies.difference(paths))


def _catalog_input_state(
    root: Path, config: GuardConfig, output: Path
) -> tuple[
    tuple[Path, ...], dict[str, _FileState], str, WorktreeReadStats, dict[str, str]
]:
    """Capture catalog sources and their declaration dependencies."""
    try:
        paths, _ = git_worktree_paths(root)
    except RuntimeError:
        if (root / ".git").exists():
            raise
        paths = tuple(
            sorted(path.relative_to(root).as_posix() for path in root.rglob("*"))
        )
    # Direct callers leave the default policy origin empty. CLI labels it generic.
    policy = asdict(config)
    if policy["profile_source"] == "":
        policy["profile_source"] = "generic"
    signatures = hashlib.sha256(json.dumps(policy, sort_keys=True).encode("utf-8"))
    signatures.update(json.dumps([_FIELD_WEIGHTS, sorted(_CATALOG_LANGUAGES)]).encode())
    documents = {}
    files = {}
    with WorktreeReader(root, shared_reads=True) as reader:
        for relative in paths:
            if is_tool_generated_path(relative):
                continue
            language = _catalog_language(relative, config)
            documentation = (
                relative.lower().endswith(".md")
                and not (root / relative).is_relative_to(output)
                and not is_test_path(relative, config.project_name)
            )
            selected = language in _CATALOG_LANGUAGES and not is_test_path(
                relative, config.project_name
            )
            # A file may affect native declarations even if the catalog does
            # not report records for it, such as build config or a test module.
            if not (
                language
                or documentation
                or audit_project_config(relative)
                or native_project_config(relative, config)
                or script_project_config(relative, config)
                or Path(relative).name in {".gitignore", ".ignore", ".bifrostignore"}
            ):
                continue
            status = reader.inspect(relative)
            if status is None or not status.regular:
                continue
            digest, _ = reader.read(relative, status)
            signatures.update(relative.encode("utf-8", errors="surrogateescape"))
            signatures.update(b"\0")
            signatures.update(digest.encode("ascii"))
            if documentation:
                documents[relative] = digest
            if selected:
                files[relative] = _FileState(
                    digest, status.target.st_size, status.target.st_mtime_ns
                )
        for relative in _unlisted_naming_inputs(paths):
            status = reader.inspect(relative)
            if status is None or not status.regular:
                continue
            if not (root / relative).resolve(strict=True).is_relative_to(root):
                raise ValueError(f"API 目录命名配置越出仓库范围: {relative}")
            digest, _ = reader.read(relative, status)
            signatures.update(relative.encode("utf-8", errors="surrogateescape"))
            signatures.update(b"\0")
            signatures.update(digest.encode("ascii"))
    return (
        tuple(root / relative for relative in files),
        files,
        signatures.hexdigest(),
        reader.stats,
        documents,
    )


def _catalog_digest(states: dict[str, _FileState]) -> str:
    """从稳定的逐文件内容摘要计算整个接口目录摘要。"""
    digest = hashlib.sha256()
    for relative, state in sorted(states.items()):
        digest.update(relative.encode("utf-8", errors="surrogateescape"))
        digest.update(b"\0")
        digest.update(state.digest.encode("ascii"))
        digest.update(b"\0")
    return digest.hexdigest()


def _extract_path_records(relative: str, tree: ast.Module | None) -> list[_ApiRecord]:
    """Project one Python unit's existing AST into local declaration metadata."""
    if tree is None:
        return []
    module = ".".join(Path(relative).with_suffix("").parts).removesuffix(".__init__")
    records: list[_ApiRecord] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            records.append(
                _record(
                    node=node,
                    module=module,
                    qualname=node.name,
                    kind="class",
                    path=relative,
                )
            )
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    records.append(
                        _record(
                            node=child,
                            module=module,
                            qualname=f"{node.name}.{child.name}",
                            kind="method",
                            path=relative,
                        )
                    )
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            records.append(
                _record(
                    node=node,
                    module=module,
                    qualname=node.name,
                    kind="function",
                    path=relative,
                )
            )
    return records


def _preceding_docstring(lines: list[str], line: int) -> str:
    """读取紧邻声明的 Doxygen 或 JSDoc 注释。"""
    cursor = line - 2
    if cursor < 0 or cursor >= len(lines):
        return ""
    if lines[cursor].strip().endswith("*/"):
        collected: list[str] = []
        while cursor >= 0:
            value = lines[cursor].strip()
            collected.append(value)
            if (
                value.startswith("/**")
                or value.startswith("/*! ")
                or value.startswith("/*!")
            ):
                break
            cursor -= 1
        if collected and (
            collected[-1].startswith("/**") or collected[-1].startswith("/*!")
        ):
            body = list(reversed(collected))
            return "\n".join(
                value.strip()
                .removeprefix("/**")
                .removeprefix("/*!")
                .removesuffix("*/")
                .strip(" *\t")
                for value in body
            ).strip()
        return ""
    collected = []
    while cursor >= 0:
        value = lines[cursor].strip()
        if not (value.startswith("///") or value.startswith("//!")):
            break
        collected.append(value[3:].strip())
        cursor -= 1
    return "\n".join(reversed(collected)).strip()


def _native_header(
    node: Node, data: bytes, start: int, end: int
) -> tuple[str, str, str]:
    """仅从原生声明字节范围提取语法头，不枚举额外符号。"""
    declaration = node.descendant_for_byte_range(start, end - 1)
    while declaration.parent is not None and (
        declaration.start_byte > start or declaration.end_byte < end
    ):
        declaration = declaration.parent
    if declaration.start_byte != start or declaration.end_byte != end:
        return "", "", "unknown"
    inner = declaration.child_by_field_name("declaration")
    if inner is not None:
        declaration = inner
    if declaration.type in {"lexical_declaration", "variable_declaration"}:
        declarators = [
            n for n in declaration.named_children if n.type == "variable_declarator"
        ]
        if len(declarators) == 1:
            declaration = declarators[0]
    body = declaration.child_by_field_name("body")
    if body is None:
        value = declaration.child_by_field_name("value")
        if value is not None:
            body = value.child_by_field_name("body")
    stop = body.start_byte if body is not None else end
    comments = ""
    if body is not None:
        comments = "\n".join(
            data[n.start_byte : n.end_byte].decode("utf-8")
            for n in body.named_children
            if n.type in {"comment", "line_comment", "block_comment"}
        )
    role = (
        "prototype"
        if declaration.type
        in {"declaration", "function_signature", "function_signature_item"}
        and body is None
        else "definition"
    )
    return (
        " ".join(data[start:stop].decode("utf-8").strip().rstrip(";").split()),
        comments,
        role,
    )


def _css_records(path: str, data: bytes, tree: Tree, digest: str):
    """Project stylesheet resources only, without creating graph edges."""
    stack = [tree.root_node]
    breaks = [m.end() for m in re.finditer(b"\n", data)]
    while stack:
        node = stack.pop()
        if node.type == "selectors":
            nodes = [n for n in node.named_children if n.type != "comment"]
            kind = "selector"
        elif node.type == "declaration":
            nodes = [
                n
                for n in node.named_children
                if n.type == "property_name"
                and data[n.start_byte : n.end_byte].startswith(b"--")
            ]
            kind = "custom-property"
        else:
            stack.extend(reversed(node.named_children))
            continue
        for part in nodes:
            if part.has_error:
                continue
            text = data[part.start_byte : part.end_byte].decode("utf-8")
            key = json.dumps(
                [path, kind, part.start_byte, part.end_byte, text]
            ).encode()
            yield _ApiRecord(
                text,
                kind,
                path,
                bisect.bisect_right(breaks, part.start_byte) + 1,
                text,
                "",
                "",
                "unknown",
                language="css",
                provider_language="css",
                declaration_role="resource",
                provider="tree-sitter",
                declaration_provider="tree-sitter",
                binding="SYNTAX_ONLY",
                symbol_id="css:" + hashlib.sha256(key).hexdigest(),
                source_sha256=digest,
                source_start_byte=part.start_byte,
                source_end_byte=part.end_byte,
                source_end_line=bisect.bisect_right(breaks, part.end_byte) + 1,
            )


def _enrich_cpp_records(
    root: Path,
    sources: dict[str, bytes],
    records: list[_ApiRecord],
    coverage: dict[str, dict[str, str]],
) -> list[_ApiRecord]:
    """原生声明为唯一身份；编译合同存在时补充经源码核验的语义证据。"""
    units = {
        path: LanguageUnit(path, "cpp", data.decode("utf-8"))
        for path, data in sources.items()
        if coverage[path]["language"] == "cpp"
    }
    if not units:
        return records
    snapshot = RepositoryAnalysisSnapshot(root, "DIRECTORY", {}, units)
    specs = load_compilation_database(snapshot)
    translation_units = sorted(path for path in units if path in specs)
    if not translation_units:
        return records
    outcomes: list[dict[str, Any]] = []
    partial: list[SymbolFact] = []
    topology = cpp_topology(
        snapshot,
        translation_units,
        shutil.which("clang++") or shutil.which("clang"),
        unit_results=outcomes,
        partial_symbols=partial,
    )
    for outcome in outcomes:
        if outcome["status"] != "PASS":
            path = outcome["path"]
            coverage[path]["status"] = "partial"
            coverage[path]["reason"] = str(outcome["status"])
    by_location = defaultdict(list)
    for symbol in (*topology.symbols, *partial):
        if symbol.evidence is not None:
            by_location[(symbol.path.as_posix(), symbol.line)].append(symbol)
    enriched = []
    for record in records:
        if record.language != "cpp":
            enriched.append(record)
            continue
        name = record.symbol.split("::", 1)[1].rsplit("@", 1)[0].replace("::", ".")
        matches = [
            symbol
            for symbol in by_location[(record.path, record.line)]
            if symbol.qualname.replace("::", ".") == name
            and symbol.evidence is not None
            and symbol.evidence.source_sha256 == record.source_sha256
        ]
        if len(matches) == 1:
            symbol = matches[0]
            evidence = symbol.evidence
            if evidence is None:
                raise ValueError("C++ 语义证据缺失")
            signature = record.signature
            match = re.fullmatch(
                r"(?P<return>.+?)\s+\((?P<parameters>.*)\)", symbol.signature
            )
            if match is not None:
                returned = match.group("return")
                parameters = match.group("parameters")
                signature = f"{returned} {symbol.qualname}({parameters})"
            record = replace(
                record,
                symbol=f"cpp:{record.path}::{symbol.qualname}@{record.line}",
                kind=symbol.kind,
                signature=signature,
                types=symbol.signature,
                visibility=symbol.visibility.value,
                provider=evidence.provider,
                provider_version=evidence.provider_version,
                toolchain_id=evidence.toolchain_id,
                invocation_digest=evidence.invocation_digest,
                binding=evidence.capability.value,
                unknown_reason=evidence.unknown_reason,
            )
        elif coverage[record.path]["status"] != "complete":
            record = replace(
                record,
                binding="UNKNOWN",
                unknown_reason=coverage[record.path]["reason"],
            )
        enriched.append(record)
    return enriched


def _extract_api_records(
    root: Path,
    paths: tuple[Path, ...],
    config: GuardConfig,
    states: dict[str, _FileState],
    prior_syntax: dict[str, list],
) -> tuple[
    list[_ApiRecord], dict[str, dict[str, str]], dict[str, list], dict[str, int]
]:
    """Reuse local syntax metadata when a native declaration's inputs match."""
    from tree_sitter_language_pack import cache_dir, get_parser

    selected = {path.relative_to(root).as_posix() for path in paths}
    work = {
        "native_declarations_queries": 0,
        "enrichment_records_reused": 0,
        "enrichment_records_updated": 0,
        "python_enrichment_files": 0,
        "tree_sitter_enrichment_files": 0,
        "enrichment_worktree_reads": 0,
        "enrichment_worktree_bytes": 0,
        "enrichment_cache_reads": 0,
    }
    if not selected:
        return [], {}, {}, work
    with graph_session(root, timeout_seconds=120, catalog_only=True):
        result = query_graph(root, "declarations", timeout_seconds=120)
        # Keep Graph requests outside the serialized worktree capture.
        captured: dict[str, bytes] = {}
        with WorktreeReader(root, shared_reads=True) as reader:
            for row in result.coverage["files"]:
                relative = row["path"]
                if relative not in selected:
                    continue
                if not (root / relative).resolve(strict=True).is_relative_to(root):
                    raise ValueError(f"Graph 快照源码路径无效: {relative}")
                status = reader.inspect(relative)
                if status is None or not status.regular:
                    raise ValueError(f"API Catalog 源码已删除: {relative}")
                digest, content = reader.read(relative, status, include_body=True)
                if content is None or digest != states[relative].digest:
                    raise ValueError(f"API Catalog 刷新期间源码发生变化: {relative}")
                captured[relative] = content
        sources = native_source_bytes(
            root, result, selected, source_reader=captured.__getitem__
        )
        del captured
    work["native_declarations_queries"] = 2
    work["enrichment_worktree_reads"] = reader.stats.content_files
    work["enrichment_worktree_bytes"] = reader.stats.content_bytes
    work["enrichment_cache_reads"] = reader.stats.cached_content_files
    native_files = {row["path"]: row for row in result.coverage["files"]}
    panics = bool(result.coverage["provider_panics"])
    file_coverage = {}
    for relative in selected:
        language = _catalog_language(relative, config)
        status = (
            native_files[relative]["status"] if relative in native_files else "omitted"
        )
        file_coverage[relative] = {
            "language": language,
            "status": "partial" if panics and status == "complete" else status,
            "reason": "provider_panic"
            if panics
            else ("" if status == "complete" else f"native_{status}"),
            "source_sha256": states[relative].digest if relative in sources else "",
        }
    python_metadata = {}
    parsers: dict[str, Parser] = {}
    trees: dict[str, Tree] = {}
    syntax: dict[str, list] = {}
    records = []
    offsets = {}
    lines = {}
    for path in sorted(sources):
        if file_coverage[path]["language"] == "css":
            if "css" not in parsers:
                parsers["css"] = get_parser("css")
            trees[path] = parsers["css"].parse(sources[path])
            records.extend(
                _css_records(path, sources[path], trees[path], states[path].digest)
            )
            file_coverage[path]["resource_status"] = (
                "partial" if trees[path].root_node.has_error else "complete"
            )
            file_coverage[path]["resource_provider"] = "tree-sitter"
    for row in result.records:
        relative = row["source_path"]
        if (
            relative not in selected
            or row["synthetic"]
            or row["kind"] not in {"function", "class"}
        ):
            continue
        if relative not in sources or row["source_range"] is None:
            file_coverage[relative]["status"] = "partial"
            file_coverage[relative]["reason"] = "source_range_unavailable"
            continue
        data = sources[relative]
        span = row["source_range"]
        start, end = span["start_byte"], span["end_byte"]
        line = span["start_line"]
        if relative not in offsets:
            offsets[relative] = [m.end() for m in re.finditer(b"\n", data)]
        if (
            not (0 <= start < end <= len(data))
            or bisect.bisect_right(offsets[relative], start) + 1 != line
        ):
            raise ValueError(f"Graph 声明源码范围无效: {relative}:{line}")
        name = row["qualified_name"]
        language = file_coverage[relative]["language"]
        kind = row["kind"]
        syntax_key = json.dumps(
            [
                relative,
                states[relative].digest,
                start,
                end,
                language,
                kind,
                name,
                row["signature"],
            ],
            ensure_ascii=True,
            separators=(",", ":"),
        )
        metadata = prior_syntax.get(syntax_key)
        if metadata is not None and len(metadata) == 8:
            work["enrichment_records_reused"] += 1
        else:
            work["enrichment_records_updated"] += 1
            signature = name + (row["signature"] or "")
            docstring = ""
            types = row["signature"] or ""
            visibility = "unknown"
            missing_header = False
            comments, role = "", "definition"
            if language == "python":
                if relative not in python_metadata:
                    try:
                        source = (
                            data.decode("utf-8")
                            .replace("\r\n", "\n")
                            .replace("\r", "\n")
                        )
                    except UnicodeDecodeError:
                        python_metadata[relative] = {}
                    else:
                        unit = python_units({relative: source})[relative]
                        python_metadata[relative] = {
                            record.symbol: record
                            for record in _extract_path_records(relative, unit.tree)
                        }
                old = python_metadata[relative].get(name)
                if old is not None and line <= old.line <= span["end_line"]:
                    signature, docstring, types, visibility, kind = (
                        old.signature,
                        old.docstring,
                        old.types,
                        old.visibility,
                        old.kind,
                    )
            else:
                if relative not in lines:
                    lines[relative] = data.decode("utf-8").splitlines()
                docstring = _preceding_docstring(lines[relative], line)
                if relative not in trees:
                    grammar = (
                        "tsx"
                        if relative.endswith(".tsx")
                        else ("cpp" if language == "header" else language)
                    )
                    if grammar not in parsers:
                        suffix = (
                            ".dll"
                            if sys.platform == "win32"
                            else (".dylib" if sys.platform == "darwin" else ".so")
                        )
                        if not (
                            Path(cache_dir()) / f"libtree_sitter_{grammar}{suffix}"
                        ).is_file():
                            raise RuntimeError(f"缺少离线 Grammar: {grammar}")
                        parsers[grammar] = get_parser(grammar)
                    trees[relative] = parsers[grammar].parse(data)
                header, comments, role = _native_header(
                    trees[relative].root_node, data, start, end
                )
                if header:
                    signature = header
                    types = types or header
                    if language in {"typescript", "javascript"} and header.startswith(
                        "export "
                    ):
                        visibility = "public"
                else:
                    missing_header = row["signature"] is None
            metadata = [
                signature,
                docstring,
                types,
                visibility,
                kind,
                missing_header,
                comments,
                role,
            ]
        syntax[syntax_key] = metadata
        (
            signature,
            docstring,
            types,
            visibility,
            kind,
            missing_header,
            comments,
            role,
        ) = metadata
        if missing_header:
            file_coverage[relative]["status"] = "partial"
            file_coverage[relative]["reason"] = "native_signature_unavailable"
        records.append(
            _ApiRecord(
                symbol=name
                if language == "python"
                else f"{language}:{relative}::{name}@{line}",
                kind=kind,
                path=relative,
                line=line,
                signature=signature,
                docstring=docstring,
                types=types,
                visibility=visibility,
                language=language,
                provider="bifrost-native",
                binding="SOURCE_OBSERVED"
                if file_coverage[relative]["status"] == "complete"
                else "UNKNOWN",
                unknown_reason=file_coverage[relative]["reason"],
                provider_version=result.provider_run["bifrost_version"],
                invocation_digest=result.provider_run["sha256"],
                declaration_invocation_digest=result.provider_run["sha256"],
                symbol_id=row["declaration_id"],
                provider_language=row["language"],
                declaration_role=role,
                comments=comments,
                source_sha256=states[relative].digest,
                source_snapshot_sha256=result.snapshot["sha256"],
                source_start_byte=start,
                source_end_byte=end,
                source_end_line=span["end_line"],
            )
        )
    records = _enrich_cpp_records(root, sources, records, file_coverage)
    records.sort(key=lambda item: (item.path, item.line, item.symbol, item.symbol_id))
    work["python_enrichment_files"] = len(python_metadata)
    work["tree_sitter_enrichment_files"] = len(trees)
    return records, file_coverage, syntax, work


def _tokenize(text: str) -> list[str]:
    """生成适合代码能力 BM25 的Unicode 单词、驼峰标识符与中文 n-gram 词项。"""
    tokens: list[str] = []
    for match in _WORD.finditer(text):
        token = match.group(0)
        if re.fullmatch(r"[\u4e00-\u9fff]+", token):
            if len(token) <= _CJK_WHOLE_TOKEN_MAX:
                tokens.append(token)
            tokens.extend(
                token[index : index + 2] for index in range(max(0, len(token) - 1))
            )
            if len(token) >= _CJK_TRIGRAM_MIN:
                tokens.extend(
                    token[index : index + 3] for index in range(len(token) - 2)
                )
        else:
            lowered = [
                part.lower()
                for piece in token.replace("-", "_").split("_")
                if piece
                for part in _CAMEL_BOUNDARY.split(piece)
                if part
            ]
            if len(lowered) > 1:
                lowered.append("".join(lowered))
            tokens.extend(lowered)
    return tokens


class _ApiBm25Index:
    """对 API 记录执行字段加权 BM25 检索，不依赖向量模型或 GPU。"""

    def __init__(self, records: list[_ApiRecord], cached: dict | None = None) -> None:
        """Build the term index from catalog rows and prior compatible postings.

        Args:
            records: Current declarations in catalog order.
            cached: Persisted index fields and document identifiers.

        Returns:
            None. Initializes posting and ranking state for the current declarations.
        """
        self.documents: dict[int, tuple[str, ...]] = {}
        self.postings: dict[str, dict[str, dict[int, int]]] = {
            field: defaultdict(dict) for field in _FIELD_WEIGHTS
        }
        self.lengths: dict[str, dict[int, int]] = {
            field: {} for field in _FIELD_WEIGHTS
        }
        if cached is not None:
            self.documents = {
                int(key): tuple(values) for key, values in cached["documents"].items()
            }
            for field in _FIELD_WEIGHTS:
                self.lengths[field] = {
                    int(key): count for key, count in cached["lengths"][field].items()
                }
                self.postings[field].update(
                    {
                        term: {int(key): count for key, count in documents.items()}
                        for term, documents in cached["postings"][field].items()
                    }
                )

        previous: dict[tuple[str, ...], deque[int]] = defaultdict(deque)
        for doc_id, values in self.documents.items():
            previous[values].append(doc_id)
        next_id = max(self.documents, default=-1) + 1
        self.records = {}
        additions = {}
        for record in records:
            values = (
                record.symbol,
                record.signature,
                record.docstring,
                record.path,
                record.types,
                record.comments,
                record.aliases,
            )
            reusable = previous.get(values)
            if reusable:
                document = reusable.popleft()
            else:
                document = next_id
                next_id += 1
                additions[document] = values
            self.records[document] = record
        removed = self.documents.keys() - self.records.keys()
        self._replace_postings(additions, removed)
        self.added = len(additions)
        self.removed = len(removed)
        self.order = {key: position for position, key in enumerate(self.records)}
        # Resource-only rows have no prose. They must not dilute code documentation.
        code_count = sum(record.declaration_role != "resource" for record in records)
        self.populations = {
            field: code_count if field in {"comments", "docstring"} else len(records)
            for field in _FIELD_WEIGHTS
        }
        self.averages = {
            field: sum(lengths.values()) / max(1, self.populations[field])
            for field, lengths in self.lengths.items()
        }

    def _replace_postings(
        self, additions: dict[int, tuple[str, ...]], removed: set[int]
    ) -> None:
        """Apply the posting work for only added and retired search documents."""
        for document, values in additions.items():
            self.documents[document] = values
            for field, text in zip(_FIELD_WEIGHTS, values, strict=True):
                frequencies = Counter(_tokenize(text))
                self.lengths[field][document] = sum(frequencies.values())
                for term, count in frequencies.items():
                    self.postings[field][term][document] = count
        for document in removed:
            values = self.documents.pop(document)
            for field, text in zip(_FIELD_WEIGHTS, values, strict=True):
                self.lengths[field].pop(document)
                for term in set(_tokenize(text)):
                    postings = self.postings[field][term]
                    del postings[document]
                    if not postings:
                        del self.postings[field][term]

    @classmethod
    def for_catalog(cls, root, output, records, refresh):
        """Apply the posting delta and publish the new query snapshot.

        Args:
            root: Checkout owning the declarations.
            output: Export directory used to scope private storage.
            records: Current records in deterministic catalog order.
            refresh: Input identity and native coverage from the catalog pass.

        Returns:
            Updated search index ready for immediate ranking.
        """
        path = storage.index_path(root, output, _WORD.pattern)
        try:
            payload = storage.prior_index(path, _FIELD_WEIGHTS, _ApiRecord)
            index = cls(records, payload)
        except (OSError, sqlite3.Error, KeyError, TypeError, ValueError, IndexError):
            index = cls(records)
        storage.publish(
            path,
            index,
            dict(
                order=list(index.records),
                averages=index.averages,
                populations=index.populations,
                identity=refresh["index_identity"],
                file_coverage=refresh["file_coverage"],
            ),
        )
        return index

    @classmethod
    def snapshot(cls, db, metadata):
        """Prepare a lazy read view for the existing BM25 scorer.

        Args:
            db: Transaction held open throughout ranking.
            metadata: Validated catalog order and normalization statistics.

        Returns:
            Search view whose posting and declaration readers share a snapshot.
        """
        index = cls([])
        index.order = {i: n for n, i in enumerate(metadata["order"])}
        index.records = storage.SnapshotRecords(db, len(index.order), _ApiRecord)
        index.averages = metadata["averages"]
        index.populations = metadata["populations"]
        index.postings = {
            f: storage.SnapshotTerms(db, f, index.lengths[f]) for f in _FIELD_WEIGHTS
        }
        return index

    def work(self) -> dict[str, int]:
        """Describe how many catalog records changed the index during refresh.

        Returns:
            Counts of records retained, added, and removed from postings.
        """
        return {
            "index_reused_records": len(self.records) - self.added,
            "index_added_records": self.added,
            "index_removed_records": self.removed,
        }

    def _rank(self, query_terms):
        """Score one posting route independently."""
        scores: dict[int, float] = defaultdict(float)
        for field, weight in _FIELD_WEIGHTS.items():
            total = self.populations[field]
            average = self.averages[field] or 1.0
            postings = self.postings[field]
            lengths = self.lengths[field]
            for term, query_count in query_terms.items():
                documents = postings.get(term)
                if not documents:
                    continue
                document_frequency = len(documents)
                inverse_frequency = math.log(
                    1 + (total - document_frequency + 0.5) / (document_frequency + 0.5)
                )
                # Preserve cold index insertion order for equal-score duplicate symbols.
                for record_id in sorted(documents, key=self.order.__getitem__):
                    frequency = documents[record_id]
                    denominator = frequency + 1.2 * (
                        1 - 0.75 + 0.75 * lengths[record_id] / average
                    )
                    scores[record_id] += (
                        weight
                        * inverse_frequency
                        * (frequency * 2.2 / denominator)
                        * (1 + 0.15 * math.log1p(query_count))
                    )
        for record_id in tuple(scores):
            if self.records[record_id].visibility == "public":
                scores[record_id] *= 1.08
        return sorted(
            scores, key=lambda i: (-scores[i], self.records[i].symbol, self.order[i])
        )

    def _related(self, terms):
        """Follow bilingual comment -> identifier -> corroborating comment."""
        if sum(1 for word in terms if not word.isascii() and len(word) == 2) < 3:
            return {}
        fields = ("docstring", "comments")
        anchors = defaultdict(set)
        for field in fields:
            for token in terms:
                if len(token) == 2 and not token.isascii():
                    for idx in self.postings[field].get(token, ()):
                        anchors[idx].add(token)
        ranked = {}

        def specificity(idx):
            """Prefer rare independent character pairs over frequent UI terms.

            Args:
                idx: Declaration containing at least one query pair.

            Returns:
                Sum of reciprocal frequencies across comment fields.
            """
            return sum(
                1 / sum(len(self.postings[f].get(t, ())) for f in fields)
                for t in sorted(anchors[idx])
            )

        for idx in sorted(anchors, key=lambda i: (-specificity(i), self.order[i]))[:12]:
            if not any(
                set(a).isdisjoint(b) for a in anchors[idx] for b in anchors[idx]
            ):
                continue
            r = self.records[idx]
            words = set(_tokenize(_qualified(r).split(".")[-1]))
            chars = set(_tokenize(r.docstring + " " + r.comments))
            peers = defaultdict(set)
            # An English bridge needs an explicit mention in the source prose.
            for word in sorted(words & chars):
                if not word.isascii() or len(word) < 3:
                    continue
                for other in self.postings["symbol"].get(word, ()):
                    if self.records[other].path == r.path:
                        continue
                    if word in _tokenize(
                        _qualified(self.records[other]).split(".")[-1]
                    ):
                        peers[other].add(word)
            if not peers:
                continue
            overlap = defaultdict(dict)
            for token in sorted(chars):
                if token.isascii() or len(token) != 2 or token in terms:
                    continue
                for field in fields:
                    posting = self.postings[field].get(token, {})
                    for other in peers.keys() & posting.keys():
                        overlap[other][token] = math.log1p(
                            len(self.records) / len(posting)
                        )
            for other, shared in overlap.items():
                if len(shared) < 2:
                    continue
                peer = self.records[other]
                normalization = math.sqrt(
                    (1 + len(r.docstring) + len(r.comments))
                    * (1 + len(peer.docstring) + len(peer.comments))
                )
                score = (
                    specificity(idx)
                    * sum(sorted(shared.values(), reverse=True)[:3])
                    / normalization
                )
                evidence = f"{r.path}:{r.line} {' '.join(sorted(anchors[idx]))} -> {' '.join(sorted(peers[other]))} + {' '.join(sorted(shared))}"
                if other not in ranked or score > ranked[other][0]:
                    ranked[other] = (score, evidence)
        return dict(
            sorted(ranked.items(), key=lambda item: (-item[1][0], self.order[item[0]]))
        )

    def search(
        self, query: str, limit: int = 10, *, terms: str | tuple[str, ...] = ""
    ) -> list[_ApiSearchHit]:
        """Fuse independent retrieval routes while preserving match provenance.

        Args:
            query: Original nonempty query used for exact-name priority.
            limit: Maximum number of declarations to return.
            terms: Additional independent queries, or a single legacy hint.

        Returns:
            Ranked declarations with matched fields and evidence locations.
        """
        if not query.strip() or limit <= 0:
            raise ValueError("API 检索 query 不能为空且 limit 必须为正")
        original = Counter(_tokenize(query))
        extra = (terms,) if isinstance(terms, str) else terms
        queries = (query, *extra)
        names = {text.strip() for text in queries if text.strip()}

        def exact_match(i):
            """Recognize a complete declaration name in any requested language.

            Args:
                i: Candidate ID in the shared index snapshot.

            Returns:
                True for an exact symbol, qualified name or leaf name.
            """
            record = self.records[i]
            name = _qualified(record)
            return not names.isdisjoint((record.symbol, name, name.rsplit(".", 1)[-1]))

        routes = []
        seen = set()
        for position, text in enumerate(queries):
            tokens = original if position == 0 else dict.fromkeys(_tokenize(text), 1)
            key = frozenset(tokens)
            if not tokens or key in seen:
                continue
            seen.add(key)
            ranked = self._rank(tokens)
            ranked.sort(key=lambda i: not exact_match(i))
            label = (
                "query"
                if not routes
                else "terms"
                if len(routes) == 1
                else f"query{len(routes) + 1}"
            )
            routes.append((label, ranked, tokens))
        related = self._related(original) if len(routes) == 1 else {}
        if related:
            expanded = dict.fromkeys(
                (
                    word
                    for i in list(related)[:3]
                    for word in _tokenize(_qualified(self.records[i]).split(".")[-1])[
                        -1:
                    ]
                ),
                1,
            )
            routes.append(("cooccurrence", list(related)[:3], {}))
            routes.append(("expansion", self._rank(expanded), expanded))
        scores = defaultdict(float)
        for _, ids, _ in routes:
            for rank, idx in enumerate(ids[: max(limit, 10)], 1):
                scores[idx] += 1 / (60 + rank)

        def priority(i):
            """Order equal-scoring candidates deterministically across refreshes.

            Args:
                i: Document ID participating in the fused ranking.

            Returns:
                Exact-match priority, negative score, bridge priority and catalog order.
            """
            return (not exact_match(i), -scores[i], i not in related, self.order[i])

        hits = []
        for idx in sorted(scores, key=priority)[:limit]:
            record = self.records[idx]
            fields = {}
            evidence = []
            for route, ids, tokens in routes:
                if idx not in ids[: max(limit, 10)]:
                    continue
                if route == "cooccurrence":
                    evidence.append(route + ": " + related[idx][1])
                    fields["symbol"] = None
                    fields.update(
                        dict.fromkeys(
                            f for f in ("comments", "docstring") if getattr(record, f)
                        )
                    )
                else:
                    evidence.append(f"{route}: {record.path}:{record.line}")
                    fields.update(
                        dict.fromkeys(
                            f
                            for f in _FIELD_WEIGHTS
                            if any(idx in self.postings[f].get(t, ()) for t in tokens)
                        )
                    )
            if "aliases" in fields:
                evidence.extend(record.alias_sources.splitlines())
            hits.append(
                _ApiSearchHit(record, scores[idx], tuple(fields), tuple(evidence))
            )
        return hits


def _record_group(record: _ApiRecord) -> str:
    """Return a stable language-qualified shard key, retaining Python paths."""
    top_level = record.path.split("/", 1)[0]
    return (
        top_level if record.language == "python" else f"{record.language}:{top_level}"
    )


def _group_filename(group: str) -> str:
    """把语言/顶层包键转换为跨平台稳定的 Markdown 文件名。"""
    return f"{re.sub(r'[^A-Za-z0-9_.-]+', '_', group.replace('.', '_'))}.md"


def _write_group(output: Path, group: str, records: list[_ApiRecord]) -> None:
    """重写一个顶层包对应的 Markdown shard。"""
    lines = [
        f"# API Catalog: {group}",
        "",
        "由源码自动生成。检索结果只负责候选召回，是否复用必须继续阅读真实源码。",
        "",
    ]
    current_path = ""
    for record in sorted(records, key=lambda item: (item.path, item.line, item.symbol)):
        if record.path != current_path:
            current_path = record.path
            lines.extend([f"## `{current_path}`", ""])
        escaped_signature = record.signature.replace("`", "\\`")
        lines.extend(
            [
                f"### `{record.symbol}`",
                "",
                f"- Language: `{record.language}`",
                f"- Kind: `{record.kind}`",
                f"- Visibility: `{record.visibility}`",
                f"- Provider: `{record.provider}`",
                f"- Provider version: `{record.provider_version or 'n/a'}`",
                f"- Toolchain: `{record.toolchain_id or 'n/a'}`",
                f"- Binding: `{record.binding}`",
                f"- Invocation digest: `{record.invocation_digest or 'n/a'}`",
                f"- Source: `{record.path}:{record.line}`",
                f"- Signature: `{escaped_signature}`",
            ]
        )
        if record.docstring:
            lines.extend(["", record.docstring])
        lines.append("")
    (output / _group_filename(group)).write_text("\n".join(lines), encoding="utf-8")


def _write_api_catalog(
    output: Path,
    records: list[_ApiRecord],
    states: dict[str, _FileState],
    file_coverage: dict[str, dict[str, str]],
    input_identity: dict[str, str],
    syntax: dict[str, list],
    changed_groups: set[str] | None = None,
) -> None:
    """写入 catalog.json，并只重写受影响的 Markdown package shard。"""
    output.mkdir(parents=True, exist_ok=True)
    groups: dict[str, list[_ApiRecord]] = defaultdict(list)
    for record in records:
        groups[_record_group(record)].append(record)
    existing_group_files = {
        path.name for path in output.glob("*.md") if path.name != "INDEX.md"
    }
    target_groups = set(groups) if changed_groups is None else set(changed_groups)
    for group in sorted(target_groups):
        path = output / _group_filename(group)
        if group in groups:
            _write_group(output, group, groups[group])
        elif path.exists():
            path.unlink()
    expected_group_files = {_group_filename(group) for group in groups}
    for filename in existing_group_files - expected_group_files:
        (output / filename).unlink(missing_ok=True)

    digest = _catalog_digest(states)
    index_lines = [
        "# Generated API Catalog",
        "",
        "由 Repository Quality Guard 从统一源码快照和语言 Provider 自动生成。请勿手工编辑。",
        "",
        f"- Schema: `{_API_SCHEMA}`",
        f"- Source digest: `{digest}`",
        f"- Files: {len(states)}",
        f"- Symbols: {len(records)}",
        "",
        "## Packages",
        "",
    ]
    for group in sorted(groups):
        index_lines.append(
            f"- [{group}]({_group_filename(group)}) — {len(groups[group])} symbols"
        )
    language_counts = Counter(record.language for record in records)
    index_lines.extend(["", "## Languages", ""])
    for language, count in sorted(language_counts.items()):
        index_lines.append(f"- `{language}` — {count} symbols")
    (output / "INDEX.md").write_text("\n".join(index_lines) + "\n", encoding="utf-8")
    payload = {
        "schema": _API_SCHEMA,
        "source_digest": digest,
        "files": {
            relative: asdict(state) for relative, state in sorted(states.items())
        },
        "records": [asdict(record) for record in records],
        "file_coverage": file_coverage,
        "coverage_scope": "native_declarations",
        **input_identity,
        "syntax_enrichment": syntax,
    }
    store_content_bytes(
        output / "catalog.json",
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
    )


def _resolve_scoped_paths(root: Path, changed_paths: tuple[str, ...]) -> set[str]:
    """把显式范围更新参数规范为仓库相对源码路径。"""
    resolved: set[str] = set()
    for value in changed_paths:
        path = Path(value)
        absolute = path if path.is_absolute() else root / path
        try:
            relative = absolute.resolve().relative_to(root.resolve()).as_posix()
        except ValueError as error:
            raise ValueError(f"增量接口文档路径不属于目标仓库: {value}") from error
        resolved.add(relative)
    return resolved


def _refresh_catalog(
    root: Path,
    output: Path,
    config: GuardConfig,
    changed_paths: tuple[str, ...] | None = None,
    force_full: bool = False,
    captured=None,
) -> tuple[list[_ApiRecord], dict[str, _FileState], dict[str, Any]]:
    """按全量、显式范围或自动变化检测刷新接口目录。"""
    started = time.perf_counter()
    root = root.resolve(strict=True)
    paths, states, input_digest, observed, documents = captured or _catalog_input_state(
        root, config, output
    )
    discovered = time.perf_counter()
    catalog_path = output / "catalog.json"
    cached_records: list[_ApiRecord] = []
    cached_states: dict[str, _FileState] = {}
    file_coverage: dict[str, dict[str, str]] = {}
    runtime_key = graph_cache_key()
    if runtime_key == "UNAVAILABLE":
        raise RuntimeError("缺少 rqg-graph Runtime，不能生成原生 API Catalog")
    prior_input_digest = None
    prior_syntax = {}
    cache_available = catalog_path.is_file() and not force_full
    if cache_available:
        payload = json.loads(catalog_path.read_text(encoding="utf-8"))
        if payload["schema"] != _API_SCHEMA:
            raise ValueError(f"API catalog schema 不匹配: {payload['schema']}")
        cache_available = (
            payload.get("graph_cache_key") == runtime_key
            and payload.get("root") == str(root)
            and "input_digest" in payload
        )
        if cache_available:
            cached_records = [_ApiRecord(**item) for item in payload["records"]]
            cached_states = {
                relative: _FileState(**state)
                for relative, state in payload["files"].items()
            }
            file_coverage = payload["file_coverage"]
            prior_input_digest = payload["input_digest"]
            prior_syntax = payload.get("syntax_enrichment", {})
    loaded = time.perf_counter()
    selected = set(states) ^ set(cached_states)
    selected.update(
        path
        for path in states.keys() & cached_states.keys()
        if states[path].digest != cached_states[path].digest
    )
    dependencies_changed = input_digest != prior_input_digest
    mode = "auto-incremental" if selected or dependencies_changed else "noop"
    if not cache_available:
        mode = "full"
    elif changed_paths is not None:
        scoped = _resolve_scoped_paths(root, changed_paths)
        if scoped - (set(states) | set(cached_states)):
            raise ValueError("增量接口文档路径不属于当前或历史源码")
        selected.update(scoped)
        mode = "scoped-incremental" if selected or dependencies_changed else "noop"
    checked = time.perf_counter()
    records = cached_records
    verified = WorktreeReadStats()
    enrichment_work = {}
    if selected or dependencies_changed:
        # Native declarations depend on a whole Workspace. Requery once and
        # compare shards; refreshing only edited declarations is unsound.
        records, file_coverage, syntax, enrichment_work = _extract_api_records(
            root, paths, config, states, prior_syntax
        )
        if documents:
            _attach_aliases(root, documents, records)
        _, _, final_input_digest, verified, _ = _catalog_input_state(
            root, config, output
        )
        if final_input_digest != input_digest or any(
            row["source_sha256"] and row["source_sha256"] != states[path].digest
            for path, row in file_coverage.items()
        ):
            raise ValueError("API Catalog 刷新期间源码发生变化")
        groups_before = defaultdict(list)
        groups_after = defaultdict(list)
        for record in cached_records:
            groups_before[_record_group(record)].append(record)
        for record in records:
            groups_after[_record_group(record)].append(record)
        changed_groups = {
            key
            for key in set(groups_before) | set(groups_after)
            if groups_before[key] != groups_after[key]
        }
        extracted = time.perf_counter()
        _write_api_catalog(
            output,
            records,
            states,
            file_coverage,
            {
                "graph_cache_key": runtime_key,
                "root": str(root),
                "input_digest": input_digest,
            },
            syntax,
            changed_groups=None if not cache_available else changed_groups,
        )
    else:
        extracted = time.perf_counter()
    written = time.perf_counter()
    return (
        records,
        states,
        {
            "mode": mode,
            "changed_files": len(selected),
            "hashed_files": observed.content_files + verified.content_files,
            "metadata_paths": observed.metadata_paths + verified.metadata_paths,
            "source_read_bytes": (
                observed.content_bytes
                + verified.content_bytes
                + enrichment_work.get("enrichment_worktree_bytes", 0)
            ),
            **enrichment_work,
            "fallback_files": dict(observed.fallback_files + verified.fallback_files),
            "discover_seconds": discovered - started,
            "load_seconds": loaded - discovered,
            "source_check_seconds": checked - started,
            "extract_seconds": extracted - checked,
            "write_seconds": written - extracted,
            "total_seconds": written - started,
            "source_digest": _catalog_digest(states),
            "index_identity": [
                input_digest,
                runtime_key,
                storage.catalog_stamp(output),
            ],
            "file_coverage": file_coverage,
        },
    )


def build_api_catalog(
    root: Path,
    output: Path,
    config: GuardConfig,
    changed_paths: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """生成或增量刷新接口文档与 BM25 机器目录。

    Args:
        root: 待建立接口目录的仓库根目录。
        output: 自动生成 Markdown 与 catalog.json 的目标目录。
        config: 已应用项目 profile 的质量守卫配置。
        changed_paths: 可选仓库相对受支持语言文件；提供时只刷新这些文件及受影响 shard。

    Returns:
        接口数量、刷新模式、变更文件数量、源码摘要和阶段耗时。
    """
    records, states, metrics = _refresh_catalog(
        root,
        output,
        config,
        changed_paths=changed_paths,
    )
    index_started = time.perf_counter()
    index = _ApiBm25Index.for_catalog(root, output, records, metrics)
    del metrics["index_identity"]
    indexed = time.perf_counter()
    index_seconds = indexed - index_started
    language_files = Counter(_catalog_language(path, config) for path in states)
    language_symbols = Counter(record.language for record in records)
    partial_languages = dict(
        Counter(
            item["language"]
            for item in metrics["file_coverage"].values()
            if item["status"] != "complete"
        )
    )
    uncovered_languages = {
        language: count
        for language, count in sorted(language_files.items())
        if count > 0
        and language_symbols[language] == 0
        and language in partial_languages
    }
    return {
        "symbols": len(records),
        "language_files": dict(sorted(language_files.items())),
        "language_symbols": dict(sorted(language_symbols.items())),
        "uncovered_languages": uncovered_languages,
        "partial_languages": partial_languages,
        "coverage": "PARTIAL"
        if uncovered_languages or partial_languages
        else "COMPLETE",
        "coverage_scope": "native_declarations",
        **metrics,
        **index.work(),
        "index_seconds": index_seconds,
        "total_with_index_seconds": metrics["total_seconds"] + index_seconds,
        "output": str(output),
    }


def search_output(root: Path, output: str | None) -> Path:
    """Resolve the export shared by API build and search.

    Args:
        root: Source checkout whose contents must stay clean.
        output: Optional explicit export directory.

    Returns:
        An absolute export path scoped to the checkout by default.
    """
    if output is not None:
        return Path(output).expanduser().resolve()
    parent = private_cache_directory("api-search")
    if parent.resolve().is_relative_to(root.resolve()):
        raise ValueError(
            "请将 REPO_QUALITY_GUARD_CACHE_DIR 设到项目外，或显式指定 --output"
        )
    return parent / hashlib.sha256(str(root.resolve()).encode()).hexdigest()


def search_api_catalog(
    root: Path,
    output: Path,
    config: GuardConfig,
    query: str,
    limit: int = 10,
    changed_paths: tuple[str, ...] | None = None,
    *,
    terms: str | tuple[str, ...] = "",
) -> tuple[list[_ApiSearchHit], dict[str, float | bool | int | str]]:
    """使用自动保持新鲜的接口目录执行 BM25 候选召回。

    Args:
        root: 待检索能力的仓库根目录。
        output: 自动接口目录所在目录。
        config: 已应用项目 profile 的质量守卫配置。
        query: 描述待复用能力的自然语言、符号名或类型词查询。
        limit: 最多返回的候选接口数量。
        terms: 一个附加查询或多个独立的查询文本。
        changed_paths: 可选仓库相对受支持语言文件；提供时刷新这些文件后再检索。

    Returns:
        候选接口及目录刷新、建索引和检索阶段耗时。
    """
    started = time.perf_counter()
    root = root.resolve(strict=True)
    captured = _catalog_input_state(root, config, output)
    _, states, digest, observed, _ = captured
    prepared = time.perf_counter()
    result = None
    if not changed_paths:
        try:
            with closing(
                storage.open_index(storage.index_path(root, output, _WORD.pattern))
            ) as db:
                metadata = json.loads(db.execute("SELECT body FROM meta").fetchone()[0])
                if metadata["identity"] == [
                    digest,
                    graph_cache_key(),
                    storage.catalog_stamp(output),
                ]:
                    index = _ApiBm25Index.snapshot(db, metadata)
                    indexed = time.perf_counter()
                    result = index.search(query, limit=limit, terms=terms)
        except (
            OSError,
            sqlite3.Error,
            KeyError,
            TypeError,
            IndexError,
            json.JSONDecodeError,
        ):
            result = None
    if result is not None:
        hits = result
        refresh = dict(
            mode="noop",
            changed_files=0,
            hashed_files=observed.content_files,
            metadata_paths=observed.metadata_paths,
            source_read_bytes=observed.content_bytes,
            source_digest=_catalog_digest(states),
            file_coverage=metadata["file_coverage"],
            source_check_seconds=prepared - started,
        )
    else:
        records, _states, refresh = _refresh_catalog(
            root, output, config, changed_paths=changed_paths, captured=captured
        )
        prepared = time.perf_counter()
        index = _ApiBm25Index.for_catalog(root, output, records, refresh)
        indexed = time.perf_counter()
        hits = index.search(query, limit=limit, terms=terms)
    finished = time.perf_counter()
    return hits, {
        "cache_hit": refresh["mode"] == "noop",
        "refresh_mode": str(refresh["mode"]),
        "changed_files": int(refresh["changed_files"]),
        "hashed_files": int(refresh["hashed_files"]),
        "metadata_paths": int(refresh["metadata_paths"]),
        "source_read_bytes": int(refresh["source_read_bytes"]),
        "native_declarations_queries": refresh.get("native_declarations_queries", 0),
        "enrichment_records_reused": refresh.get("enrichment_records_reused", 0),
        "enrichment_records_updated": refresh.get("enrichment_records_updated", 0),
        **index.work(),
        "source_digest": str(refresh["source_digest"]),
        "coverage": "PARTIAL"
        if any(
            item["status"] != "complete" for item in refresh["file_coverage"].values()
        )
        else "COMPLETE",
        "coverage_scope": "native_declarations",
        "catalog_prepare_seconds": prepared - started,
        "source_check_seconds": refresh["source_check_seconds"],
        "index_seconds": indexed - prepared,
        "search_seconds": finished - indexed,
        "total_seconds": finished - started,
    }


def profile_selection(root: Path, explicit: str | None):
    """解析 Profile 并展示配置来源。

    Args:
        root: 项目根目录。
        explicit: 显式指定的策略路径或名称。

    Returns:
        当前配置引用及其选择依据。
    """
    selection = resolve_profile_reference(root, explicit)
    match selection.source:
        case "explicit-cli":
            message = (
                f"[QG] Profile selected: '{selection.name}' (source=explicit-cli)."
            )
        case "auto-directory-name":
            message = (
                f"[QG] Auto-selected profile '{selection.name}' because repository directory "
                "name matches an available profile. (source=auto-directory-name)"
            )
        case "sealed-installed" | "sealed-installed-explicit":
            message = (
                f"[QG] Using sealed installed profile '{selection.name}'. "
                f"(source={selection.source})"
            )
        case "sealed-installed-generic":
            message = "[QG] Using sealed installed generic policy. (source=sealed-installed-generic)"
        case "generic":
            message = "[QG] No profile selected; using generic policy. (source=generic)"
        case _:
            raise ValueError(f"unknown Profile selection source: {selection.source}")
    sys.stdout.write(message + "\n")
    return selection


def api_catalog_context(
    target: AuditTarget, profile_name: str | None
) -> tuple[GuardConfig, ProjectProfile | None]:
    """Resolve the production catalog policy and its optional Profile hooks.

    Args:
        target: Resolved repository and focus selection.
        profile_name: Explicit Profile reference, or automatic selection when absent.

    Returns:
        Production-only catalog configuration and the selected Profile instance.
    """
    selection = profile_selection(target.root, profile_name)
    profile = get_project_profile(selection.reference)
    config = apply_project_profile(
        GuardConfig.load(target.root),
        selection.reference,
        selection_source=selection.source,
    ).with_overrides(include_tests=False)
    return config, profile
