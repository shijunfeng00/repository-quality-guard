"""Prepare CMake-authored compilation databases for one immutable source snapshot."""

from __future__ import annotations

import hashlib
import io
import os
import shutil
import subprocess
import tarfile
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

from .analysis_snapshot import RepositoryAnalysisSnapshot
from .cpp_build_contract import load_compilation_database_variants
from .git_utils import run_readonly_git_bytes

_EXCLUDED = frozenset(
    {
        ".git",
        ".agents",
        ".venv",
        "venv",
        "node_modules",
        "build",
        "dist",
        "target",
        ".cache",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
    }
)


def _materialize_source(
    snapshot: RepositoryAnalysisSnapshot, destination: Path
) -> None:
    """Materialize the exact source owner needed by CMake configuration."""
    root = snapshot.root.resolve()
    destination.mkdir(parents=True)
    if snapshot.label == "INDEX":
        prefix = f"{destination}{os.sep}"
        result = subprocess.run(
            ("git", "checkout-index", "--all", f"--prefix={prefix}"),
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or "无法物化 Git index")
        return

    if snapshot.label == "WORKTREE":
        listed = run_readonly_git_bytes(
            root, ("ls-files", "--cached", "--others", "--exclude-standard", "-z")
        )
        if listed.returncode:
            detail = listed.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(detail or "无法列出工作树源码文件")
        for raw_path in listed.stdout.split(b"\0"):
            if not raw_path:
                continue
            relative = Path(raw_path.decode("utf-8", errors="surrogateescape"))
            if relative.is_absolute() or ".." in relative.parts:
                raise RuntimeError(f"工作树包含无效路径: {relative}")
            source = root / relative
            if not source.is_file() and not source.is_symlink():
                continue
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            if source.is_symlink():
                target.symlink_to(
                    os.readlink(source), target_is_directory=source.is_dir()
                )
            else:
                shutil.copy2(source, target)
        return

    if snapshot.label != "DIRECTORY" and (root / ".git").exists():
        archive = run_readonly_git_bytes(
            root, ("archive", "--format=tar", snapshot.label)
        )
        if archive.returncode:
            detail = archive.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(detail or f"无法物化 Git revision: {snapshot.label}")
        with tarfile.open(fileobj=io.BytesIO(archive.stdout), mode="r:") as stream:
            for member in stream.getmembers():
                path = Path(member.name)
                if path.is_absolute() or ".." in path.parts:
                    raise RuntimeError(f"Git revision 含无效路径: {member.name}")
            stream.extractall(destination, filter="data")
        return

    shutil.copytree(
        root,
        destination,
        dirs_exist_ok=True,
        symlinks=True,
        ignore=shutil.ignore_patterns(*_EXCLUDED),
    )


def _verify_snapshot_inputs(
    snapshot: RepositoryAnalysisSnapshot, source_root: Path
) -> None:
    """Require copied compiler sources and CMake inputs to match the parsed snapshot."""
    expected = {
        **{
            path: unit.source
            for path, unit in snapshot.language_units.items()
            if unit.language in {"c", "cpp"}
        },
        **{
            path: source
            for path, source in snapshot.native_project_configs.items()
            if Path(path).name != "compile_commands.json"
        },
    }
    for relative, source in expected.items():
        path = source_root / relative
        if (
            not path.is_file()
            or path.read_text(encoding="utf-8", errors="surrogateescape") != source
        ):
            raise RuntimeError(f"构建输入与源码快照不一致: {relative}")


def _configured_generator(build_root: Path) -> str:
    """Read the generator CMake actually selected for this build directory."""
    cache = build_root / "CMakeCache.txt"
    for line in cache.read_text(encoding="utf-8").splitlines():
        if line.startswith("CMAKE_GENERATOR:INTERNAL="):
            return line.partition("=")[2]
    return "UNKNOWN"


@contextmanager
def prepare_cmake_build_contract(
    snapshot: RepositoryAnalysisSnapshot,
) -> Iterator[
    tuple[
        RepositoryAnalysisSnapshot,
        dict[str, object],
        Path | None,
    ]
]:
    """Generate and expose CMake's real compilation database for one snapshot.

    CMake configuration executes the project's own build description. RQG invokes
    CMake with an argument vector in a separate source/build workspace and adds no
    project commands of its own. The project owner is responsible for the behavior
    of their CMake files; the workspace preserves source isolation, not an OS sandbox.

    The workspace remains alive until the caller finishes native compiler and AST
    observations. Existing compilation databases remain authoritative and are not
    replaced. Missing CMake, unsupported generators, configure failures, and source
    mismatches remain explicit UNKNOWN preparation results.

    Args:
        snapshot: The exact WORKTREE, INDEX, DIRECTORY, or Git revision being audited.

    Yields:
        The snapshot with a generated database when available, preparation evidence,
        and the isolated source root when CMake generated the database.
    """
    existing = load_compilation_database_variants(snapshot)
    if existing:
        yield (
            snapshot,
            {
                "status": "EXISTING",
                "reason": "snapshot-owned compilation database",
                "translation_units": len(existing),
            },
            None,
        )
        return

    if not any(
        unit.language in {"c", "cpp"} for unit in snapshot.language_units.values()
    ):
        yield (
            snapshot,
            {"status": "NOT_APPLICABLE", "reason": "no C/C++ translation units"},
            None,
        )
        return

    if "CMakeLists.txt" not in snapshot.native_project_configs:
        yield (
            snapshot,
            {"status": "NOT_AVAILABLE", "reason": "no root CMakeLists.txt"},
            None,
        )
        return

    cmake = shutil.which("cmake")
    if cmake is None:
        yield (
            snapshot,
            {"status": "NOT_AVAILABLE", "reason": "CMake executable unavailable"},
            None,
        )
        return

    requested_generator = os.environ.get("CMAKE_GENERATOR")
    if requested_generator and not (
        requested_generator.startswith("Ninja") or "Makefiles" in requested_generator
    ):
        yield (
            snapshot,
            {
                "status": "NOT_AVAILABLE",
                "reason": f"unsupported compilation-database generator: {requested_generator}",
            },
            None,
        )
        return

    with tempfile.TemporaryDirectory(prefix="rqg-cmake-") as workspace:
        workspace_root = Path(workspace)
        source_root = workspace_root / "source"
        build_root = workspace_root / "build"
        try:
            _materialize_source(snapshot, source_root)
            if not (source_root / "CMakeLists.txt").is_file():
                yield (
                    snapshot,
                    {
                        "status": "NOT_AVAILABLE",
                        "reason": "snapshot has no root CMakeLists.txt",
                    },
                    None,
                )
                return
            _verify_snapshot_inputs(snapshot, source_root)
        except (OSError, RuntimeError, UnicodeDecodeError) as error:
            yield (
                snapshot,
                {"status": "UNKNOWN", "reason": str(error)},
                None,
            )
            return

        command = [
            cmake,
            "-S",
            str(source_root),
            "-B",
            str(build_root),
            "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON",
        ]
        if not requested_generator and os.name == "nt" and shutil.which("ninja"):
            command.extend(("-G", "Ninja"))
        try:
            configured = subprocess.run(
                command,
                cwd=source_root,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            yield (
                snapshot,
                {"status": "FAILED", "reason": f"CMake configure failed: {error}"},
                None,
            )
            return

        if configured.returncode:
            diagnostic = (configured.stdout + "\n" + configured.stderr).strip()
            yield (
                snapshot,
                {
                    "status": "FAILED",
                    "reason": "CMake configure failed",
                    "returncode": configured.returncode,
                    "diagnostic": diagnostic[-4000:],
                },
                None,
            )
            return

        generated_database = build_root / "compile_commands.json"
        if not generated_database.is_file():
            yield (
                snapshot,
                {
                    "status": "UNKNOWN",
                    "reason": "selected CMake generator produced no compilation database",
                    "generator": _configured_generator(build_root),
                },
                None,
            )
            return

        database_text = generated_database.read_text(encoding="utf-8")
        database_copy = source_root / "compile_commands.json"
        shutil.copyfile(generated_database, database_copy)
        prepared = replace(
            snapshot,
            root=source_root,
            native_project_configs={
                **snapshot.native_project_configs,
                "compile_commands.json": database_text,
            },
        )
        variants = load_compilation_database_variants(prepared)
        if not variants:
            yield (
                snapshot,
                {
                    "status": "UNKNOWN",
                    "reason": "generated compilation database contains no snapshot-owned C/C++ translation units",
                    "generator": _configured_generator(build_root),
                    "database_sha256": hashlib.sha256(
                        database_text.encode("utf-8")
                    ).hexdigest(),
                },
                None,
            )
            return

        yield (
            prepared,
            {
                "status": "GENERATED",
                "reason": "CMake generated snapshot-owned compilation database",
                "generator": _configured_generator(build_root),
                "translation_units": len(variants),
                "database_sha256": hashlib.sha256(
                    database_text.encode("utf-8")
                ).hexdigest(),
            },
            source_root,
        )
