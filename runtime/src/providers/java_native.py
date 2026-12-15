"""Opt-in javac source-set proof over the repository's one immutable Snapshot.

Compilation is explicitly authorized. A successful javac run proves that javac
accepted these exact source bytes as a source *set*, not a particular runtime
call edge, exact overload selection or closed-world type-system invariant.
"""

from __future__ import annotations

import hashlib
import subprocess
import shutil
import tempfile
from pathlib import Path, PurePosixPath

from ..analysis_snapshot import RepositoryAnalysisSnapshot
from ..process_lifecycle import run_bounded_command


def observe_java_compilation(
    snapshot: RepositoryAnalysisSnapshot, trusted_compile: bool = False
) -> dict[str, object]:
    """Compile only snapshot-owned Java sources inside an isolated temporary tree.

    Args:
        snapshot: The existing repository source snapshot; no original files are read.
        trusted_compile: Explicit permission to invoke javac on these sources.

    Returns:
        Source-bound compiler evidence or a truthful non-success status. The
        generated class files are digested before the isolated directory closes.

    Raises:
        ValueError: A snapshot source name could escape the staging directory.
    """
    candidates = {
        path: unit
        for path, unit in (
            snapshot.language_units | snapshot.syntax_candidate_units
        ).items()
        if unit.language == "java"
    }
    identities = tuple(
        (path, hashlib.sha256(unit.source.encode("utf-8")).hexdigest())
        for path, unit in sorted(candidates.items())
    )
    result: dict[str, object] = {
        "status": "NOT_MEASURED",
        "provider": "javac",
        "snapshot": snapshot.label,
        "sources": identities,
        "compiler_version": "UNKNOWN",
        "classes": (),
        "diagnostics": "",
        "binding_proof": "UNKNOWN",
    }
    if not identities:
        return result
    for path in candidates:
        relative = PurePosixPath(path)
        if (
            relative.is_absolute()
            or ".." in relative.parts
            or path != relative.as_posix()
            or not path.endswith(".java")
        ):
            raise ValueError(f"Java Snapshot 源路径不合法: {path}")
    if not trusted_compile:
        return {**result, "status": "UNKNOWN_NOT_AUTHORIZED"}
    if snapshot.label not in {"WORKTREE", "DIRECTORY", "FIXTURE"}:
        return {**result, "status": "NOT_MEASURED_REVISION"}
    compiler = shutil.which("javac")
    if compiler is None:
        return {**result, "status": "UNKNOWN_COMPILER_UNAVAILABLE"}
    version = run_bounded_command((compiler, "-version"), timeout=10)
    if version.returncode != 0:
        return {**result, "status": "UNKNOWN_COMPILER_UNAVAILABLE"}
    version_text = (version.stdout + version.stderr).strip()
    with tempfile.TemporaryDirectory(prefix="rqg-javac-source-") as staging:
        work = Path(staging)
        sources = work / "sources"
        classes = work / "classes"
        sources.mkdir()
        classes.mkdir()
        for path, unit in sorted(candidates.items()):
            staged = sources / path
            staged.parent.mkdir(parents=True, exist_ok=True)
            staged.write_text(unit.source, encoding="utf-8")
        command = (
            compiler,
            "-proc:none",
            "-implicit:none",
            "-encoding",
            "UTF-8",
            "-g:source,lines",
            "-classpath",
            str(classes),
            "-sourcepath",
            str(sources),
            "-d",
            str(classes),
            *(str(sources / path) for path in sorted(candidates)),
        )
        try:
            completed = run_bounded_command(command, timeout=30, cwd=work)
        except subprocess.TimeoutExpired:
            return {
                **result,
                "status": "UNKNOWN_COMPILER_TIMEOUT",
                "compiler_version": version_text,
            }
        if completed.returncode != 0:
            return {
                **result,
                "status": "COMPILER_REPORTED_FAILURE",
                "compiler_version": version_text,
                "diagnostics": (completed.stdout + completed.stderr)[:4000],
            }
        produced = tuple(
            (
                item.relative_to(classes).as_posix(),
                hashlib.sha256(item.read_bytes()).hexdigest(),
            )
            for item in sorted(classes.rglob("*.class"))
        )
        if not produced:
            return {
                **result,
                "status": "UNKNOWN_NO_CLASS_ARTIFACT",
                "compiler_version": version_text,
            }
        return {
            **result,
            "status": "JAVA_SOURCE_SET_TYPECHECKED",
            "compiler_version": version_text,
            "classes": produced,
            "binding_proof": "UNKNOWN",
        }
