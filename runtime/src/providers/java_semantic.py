"""Opt-in, source-bound javac semantic symbols over the canonical Snapshot."""

from __future__ import annotations

import base64
import hashlib
import os
import shutil
import subprocess
import tempfile
from pathlib import Path, PurePosixPath

from ..analysis_snapshot import RepositoryAnalysisSnapshot
from ..process_lifecycle import run_bounded_command

_PROBE = Path(__file__).with_name("JavaSemanticProbe.java")


def observe_java_semantics(
    snapshot: RepositoryAnalysisSnapshot,
    trusted_compile: bool = False,
    classpath: tuple[Path, ...] = (),
    modulepath: tuple[Path, ...] = (),
) -> dict[str, object]:
    """Resolve Java source declarations/calls through the actual JDK compiler APIs.

    Args:
        snapshot: Sole immutable Java source owner.
        trusted_compile: Authorization to invoke the local JDK on staged sources.
        classpath: Explicit existing dependency paths for the source project.
        modulepath: Explicit existing module dependency paths for the source project.

    Returns:
        Source-identified compiler symbols and dispatch distinctions. Missing
        dependencies, compilation errors, or untrusted input produce no bindings.

    Raises:
        ValueError: Invalid Snapshot path or malformed dependency configuration.
    """
    units = {
        path: unit
        for path, unit in (
            snapshot.language_units | snapshot.syntax_candidate_units
        ).items()
        if unit.language == "java"
    }
    identities = tuple(
        (path, hashlib.sha256(unit.source.encode("utf-8")).hexdigest())
        for path, unit in sorted(units.items())
    )
    result: dict[str, object] = {
        "status": "NOT_MEASURED",
        "provider": "jdk-compiler-tree-elements",
        "snapshot": snapshot.label,
        "sources": identities,
        "types": (),
        "methods": (),
        "calls": (),
        "binding_proof": "UNKNOWN",
    }
    if not units:
        return result
    for path in units:
        p = PurePosixPath(path)
        if (
            p.is_absolute()
            or ".." in p.parts
            or p.as_posix() != path
            or "\\" in path
            or p.suffix != ".java"
        ):
            raise ValueError(f"Invalid Java Snapshot source: {path}")
    for entry in (*classpath, *modulepath):
        if not entry.is_absolute() or not entry.exists():
            raise ValueError(
                f"Java project dependency must be an existing absolute path: {entry}"
            )
    if not trusted_compile:
        return {**result, "status": "UNKNOWN_NOT_AUTHORIZED"}
    if snapshot.label not in {"WORKTREE", "DIRECTORY", "FIXTURE"}:
        return {**result, "status": "NOT_MEASURED_REVISION"}
    java, javac = shutil.which("java"), shutil.which("javac")
    if java is None or javac is None:
        return {**result, "status": "UNKNOWN_COMPILER_UNAVAILABLE"}
    version = run_bounded_command((javac, "-version"), timeout=10)
    if version.returncode != 0:
        return {**result, "status": "UNKNOWN_COMPILER_UNAVAILABLE"}
    version_text = (version.stdout + version.stderr).strip()
    with tempfile.TemporaryDirectory(prefix="rqg-java-semantic-") as dirname:
        root = Path(dirname)
        source_dir = root / "sources"
        helper_dir = root / "helper"
        source_dir.mkdir()
        helper_dir.mkdir()
        for path, unit in sorted(units.items()):
            destination = source_dir / path
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(unit.source, encoding="utf-8")
        helper_compile = run_bounded_command(
            (javac, "-d", str(helper_dir), str(_PROBE)), timeout=30, cwd=root
        )
        if helper_compile.returncode != 0:
            raise RuntimeError(
                f"RQG Java semantic probe failed to compile: {helper_compile.stderr}"
            )
        options: list[str] = []
        if classpath:
            options.extend(("--class-path", os.pathsep.join(map(str, classpath))))
        if modulepath:
            options.extend(("--module-path", os.pathsep.join(map(str, modulepath))))
        command = (
            java,
            "-cp",
            str(helper_dir),
            "JavaSemanticProbe",
            str(source_dir),
            *options,
            *(str(source_dir / path) for path in sorted(units)),
        )
        try:
            observed = run_bounded_command(command, timeout=30, cwd=root)
        except subprocess.TimeoutExpired:
            return {
                **result,
                "status": "UNKNOWN_COMPILER_TIMEOUT",
                "compiler_version": version_text,
            }
        if observed.returncode != 0:
            if observed.returncode != 2:
                raise RuntimeError(
                    "RQG Java semantic probe failure: " + observed.stderr[:4000]
                )
            return {
                **result,
                "status": "COMPILER_REPORTED_FAILURE",
                "compiler_version": version_text,
                "diagnostics": observed.stderr[:4000],
                "returncode": observed.returncode,
            }
        declarations: list[dict[str, object]] = []
        methods: list[dict[str, object]] = []
        calls: list[dict[str, object]] = []
        for line in observed.stdout.splitlines():
            parts = line.split("\t")
            if not parts or parts[0] not in {"TYPE", "METHOD", "CALL"}:
                raise ValueError(f"Unknown javac semantic record: {line}")
            fields = [
                base64.b64decode(part, validate=True).decode("utf-8")
                for part in parts[1:]
            ]
            if not fields or fields[0] not in units:
                raise ValueError("Java semantic record source not in Snapshot")
            if parts[0] == "TYPE" and len(fields) == 5:
                path, name, lineno, superclass, interfaces = fields
                declarations.append(
                    {
                        "path": path,
                        "name": name,
                        "line": int(lineno),
                        "superclass": superclass,
                        "interfaces": interfaces,
                        "binding_proof": "MUST",
                    }
                )
            elif parts[0] == "METHOD" and len(fields) == 5:
                path, symbol, lineno, returns, modifiers = fields
                methods.append(
                    {
                        "path": path,
                        "symbol": symbol,
                        "line": int(lineno),
                        "returns": returns,
                        "modifiers": modifiers,
                        "binding_proof": "MUST",
                    }
                )
            elif parts[0] == "CALL" and len(fields) == 5:
                path, caller, callee, lineno, dispatch = fields
                if dispatch not in {"DIRECT", "MAY_DISPATCH"}:
                    raise ValueError("Unknown Java dispatch classification")
                calls.append(
                    {
                        "path": path,
                        "caller": caller,
                        "callee": callee,
                        "line": int(lineno),
                        "dispatch": dispatch,
                        "symbol_resolution": "MUST",
                        "execution_proof": "UNKNOWN",
                    }
                )
            else:
                raise ValueError("Malformed Java semantic record")
        return {
            **result,
            "status": "JAVA_SEMANTIC_VERIFIED",
            "compiler_version": version_text,
            "types": tuple(declarations),
            "methods": tuple(methods),
            "calls": tuple(calls),
            "binding_proof": "MUST",
            "classpath": tuple(str(x) for x in classpath),
            "modulepath": tuple(str(x) for x in modulepath),
        }
