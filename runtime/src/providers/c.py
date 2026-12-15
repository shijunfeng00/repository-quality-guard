"""Opt-in Clang C translation-unit binding evidence for the shared snapshot."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

from ..analysis_snapshot import RepositoryAnalysisSnapshot
from ..cpp_build_contract import (
    CompilerFamily,
    TranslationUnitBuildSpec,
    compilation_variant_identity,
    load_compilation_database_variants,
)
from ..process_lifecycle import run_bounded_command


def observe_c_translation_unit(
    snapshot: RepositoryAnalysisSnapshot,
    spec: TranslationUnitBuildSpec,
    trusted_compile: bool = False,
) -> dict[str, object]:
    """Observe direct C calls and unresolved function-pointer calls with real Clang AST.

    The authored C translation-unit command is the sole compiler contract. The
    provider never substitutes Clang for a GCC/MSVC command, derives C results
    from C++, or promotes indirect calls to a guessed runtime target.

    Args:
        snapshot: Sole source owner for the translation unit.
        spec: Original build-database command, retaining macros and include flags.
        trusted_compile: Explicit authorization to execute the authored compiler.

    Returns:
        Stable source-bound compiler observations and call evidence, or an
        explicit NOT_MEASURED/UNKNOWN status without invented bindings.
    """
    unit = snapshot.language_units.get(spec.path)
    result: dict[str, object] = {
        "status": "NOT_MEASURED",
        "path": spec.path,
        "provider": "clang-c-ast",
        "compiler_family": spec.family.value,
        "compilation_identity": compilation_variant_identity(spec),
        "source_sha256": (
            hashlib.sha256(unit.source.encode("utf-8")).hexdigest()
            if unit is not None
            else None
        ),
        "declarations": (),
        "calls": (),
        "binding_proof": "UNKNOWN",
    }
    if unit is None or unit.language != "c" or Path(spec.path).suffix.lower() != ".c":
        return {**result, "reason": "not an authored C translation unit"}
    if spec.family is not CompilerFamily.CLANG:
        return {**result, "reason": "authored compiler is not Clang"}
    if snapshot.label not in {"WORKTREE", "DIRECTORY", "FIXTURE"}:
        return {**result, "reason": "revision compilation is not certified"}
    if not trusted_compile:
        return {**result, "reason": "compiler execution not authorized"}
    variants = load_compilation_database_variants(snapshot).get(spec.path, ())
    if spec not in variants:
        return {
            **result,
            "status": "UNKNOWN",
            "reason": "build command not in compilation database",
        }
    source = (snapshot.root / spec.path).resolve()
    if not source.is_relative_to(snapshot.root.resolve()) or not source.is_file():
        return {
            **result,
            "status": "UNKNOWN",
            "reason": "source absent or outside repository",
        }
    if hashlib.sha256(source.read_bytes()).hexdigest() != result["source_sha256"]:
        return {**result, "status": "UNKNOWN", "reason": "stale source identity"}
    command = spec.native_syntax_command()
    if not command or command[-1] != "-fsyntax-only":
        return {**result, "status": "UNKNOWN", "reason": "unsupported compiler command"}
    if shutil.which(command[0]) is None and not Path(command[0]).is_file():
        return {**result, "reason": "compiler unavailable"}
    compiler = (
        shutil.which(command[0]) if not Path(command[0]).is_absolute() else command[0]
    )
    if compiler is None:
        return {**result, "reason": "compiler unavailable"}
    compiler_path = Path(compiler).resolve(strict=True)
    version_result = run_bounded_command((str(compiler_path), "--version"), timeout=10)
    if version_result.returncode != 0:
        return {**result, "status": "UNKNOWN", "reason": "compiler version unavailable"}
    result["provider_version"] = version_result.stdout.splitlines()[0]
    result["compiler"] = str(compiler_path)
    result["compiler_sha256"] = hashlib.sha256(compiler_path.read_bytes()).hexdigest()
    command = (
        str(compiler_path),
        *command[1:-1],
        "-Xclang",
        "-ast-dump=json",
        command[-1],
    )
    try:
        completed = run_bounded_command(command, timeout=30, cwd=spec.directory)
    except subprocess.TimeoutExpired:
        return {**result, "status": "UNKNOWN", "reason": "compiler timeout"}
    if completed.returncode != 0:
        return {
            **result,
            "status": "COMPILER_REPORTED_FAILURE",
            "returncode": completed.returncode,
            "diagnostics": completed.stderr[:4000],
        }
    tree = json.loads(completed.stdout)
    source_length = len(unit.source.encode("utf-8"))
    declarations: list[dict[str, object]] = []
    clang_ids: dict[str, str] = {}
    functions: list[dict[str, object]] = []
    for declaration in tree.get("inner", ()):
        kind = declaration.get("kind")
        if kind not in {"FunctionDecl", "TypedefDecl", "VarDecl"}:
            continue
        loc = declaration.get("loc", {})
        offset = loc.get("offset")
        if not isinstance(offset, int) or not 0 <= offset < source_length:
            continue
        file = loc.get("file")
        declared_file = Path(file) if file else None
        if declared_file is not None and not declared_file.is_absolute():
            declared_file = spec.directory / declared_file
        if loc.get("includedFrom") or (
            declared_file is not None and declared_file.resolve() != source
        ):
            continue
        name = declaration.get("name")
        if not isinstance(name, str):
            continue
        identity = hashlib.sha256(
            f"{result['source_sha256']}\0{spec.path}\0{kind}\0{name}\0{offset}".encode(
                "utf-8"
            )
        ).hexdigest()[:24]
        info: dict[str, object] = {
            "symbol_id": f"c:{identity}",
            "kind": kind,
            "name": name,
            "type": declaration.get("type", {}).get("qualType", ""),
            "offset": offset,
            "linkage": (
                "internal"
                if declaration.get("storageClass") == "static"
                else "external"
            )
            if kind == "FunctionDecl"
            else "not_applicable",
            "binding_proof": "MUST",
        }
        declarations.append(info)
        clang_ids[declaration["id"]] = str(info["symbol_id"])
        if kind == "FunctionDecl":
            functions.append(declaration)
    calls: list[dict[str, object]] = []
    for function in functions:
        origin_id = clang_ids[function["id"]]
        stack = [function]
        while stack:
            node = stack.pop()
            if node.get("kind") == "CallExpr":
                callee = (node.get("inner") or [None])[0]
                while callee is not None and callee.get("kind") in {
                    "ImplicitCastExpr",
                    "ParenExpr",
                    "CStyleCastExpr",
                }:
                    callee = (callee.get("inner") or [None])[0]
                ref = callee.get("referencedDecl", {}) if callee else {}
                target = (
                    clang_ids.get(ref.get("id"))
                    if ref.get("kind") == "FunctionDecl"
                    else None
                )
                calls.append(
                    {
                        "caller": origin_id,
                        "callee": target,
                        "referenced_kind": ref.get("kind", "UNKNOWN"),
                        "referenced_name": ref.get("name", ""),
                        "binding_proof": "MUST" if target is not None else "UNKNOWN",
                    }
                )
            stack.extend(reversed(node.get("inner", ())))
    return {
        **result,
        "status": "C_AST_VERIFIED",
        "declarations": tuple(declarations),
        "calls": tuple(calls),
        "binding_proof": "MUST",
        "command": command,
    }
