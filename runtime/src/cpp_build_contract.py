"""Authoritative C++ translation-unit build contracts from compilation databases."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import shlex
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from .analysis_snapshot import RepositoryAnalysisSnapshot


class CompilerFamily(StrEnum):
    """Compiler family declared by an authored translation-unit command.

    Values preserve the native build-tool identity used by one translation unit; they
    never select or imply a semantic-analysis frontend.
    """

    GCC = "gcc"
    CLANG = "clang"
    MSVC = "msvc"
    UNKNOWN = "unknown"

    @classmethod
    def from_executable(cls, executable: str) -> "CompilerFamily":
        """Classify one authored compiler executable without changing build semantics.

        Args:
            executable: Compiler executable token from the authored build command.

        Returns:
            The recognized native compiler family, or ``UNKNOWN`` when the executable
            does not identify a supported family.
        """
        name = Path(executable).name.lower()
        if name in {"cl", "cl.exe"}:
            return cls.MSVC
        if "clang" in name:
            return cls.CLANG
        if name in {"c++", "g++", "gcc"} or name.startswith(("g++-", "gcc-")):
            return cls.GCC
        return cls.UNKNOWN


class NativeSyntaxState(StrEnum):
    """Outcome of a no-output check executed by the authored native compiler.

    ``UNAVAILABLE`` means the authored compiler cannot be executed in the current
    environment; it is deliberately distinct from a native syntax failure.
    """

    PASS = "pass"
    FAIL = "fail"
    UNAVAILABLE = "unavailable"


@dataclass(slots=True, frozen=True)
class NativeSyntaxResult:
    """Native compiler validation evidence kept separate from semantic-provider facts.

    The result records the exact no-output command and native compiler outcome without
    making any claim about Clang or another optional semantic provider.
    """

    state: NativeSyntaxState
    command: tuple[str, ...]
    returncode: int | None = None
    stderr: str = ""


_WRAPPERS = {"ccache", "sccache"}
_GNU_DEPENDENCY_FLAGS = {"-M", "-MM", "-MD", "-MMD", "-MP"}
_GNU_VALUE_FLAGS = {"-o", "-MF", "-MT", "-MQ", "-MJ"}


@dataclass(slots=True, frozen=True)
class TranslationUnitBuildSpec:
    """One authored translation-unit compile command.

    The command is build truth, not a semantic-provider command. Consumers may derive
    no-output validation commands, but must not change the compiler family or invent
    semantic flags.
    """

    path: str
    directory: Path
    compiler: str
    arguments: tuple[str, ...]
    family: CompilerFamily
    database: Path
    repository_root: Path

    @property
    def compiler_name(self) -> str:
        """Return the invoked compiler basename without path components."""
        return Path(self.compiler).name.lower()

    def native_syntax_command(self, source: Path | None = None) -> tuple[str, ...]:
        """Return a no-output syntax validation command for the native compiler.

        Args:
            source: Optional replacement source path used for an immutable materialized TU.

        Returns:
            Native compiler arguments with output/dependency generation disabled. Unknown
            compiler families return an empty tuple rather than being translated.
        """
        if self.family in {CompilerFamily.GCC, CompilerFamily.CLANG}:
            return _gnu_syntax_command(self, source)
        if self.family is CompilerFamily.MSVC:
            return _msvc_syntax_command(self, source)
        return ()


def _compiler_index(arguments: tuple[str, ...]) -> int | None:
    """Locate the real compiler token behind common cache wrappers."""
    if not arguments:
        return None
    index = 0
    while index < len(arguments) and Path(arguments[index]).name.lower() in _WRAPPERS:
        index += 1
    return index if index < len(arguments) else None


def repository_path(root: Path, directory: Path, value: str) -> str | None:
    """Map an authored compile-command path into repository-relative identity.

    Args:
        root: Repository root owning the compilation database.
        directory: Authored working directory for the translation-unit command.
        value: Source or path-bearing argument from the authored command.

    Returns:
        Repository-relative POSIX path when the argument belongs to the repository;
        otherwise ``None``.
    """
    candidate = Path(value)
    if not candidate.is_absolute():
        candidate = directory / candidate
    try:
        return candidate.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return None


def compilation_database_candidates(root: Path) -> tuple[Path, ...]:
    """Return stable repository-owned compilation databases.

    A root database represents the whole repository and takes precedence. Otherwise
    independent subprojects may each own one database. Vendored/tool-managed trees are
    excluded; conflicting commands for the same TU are handled by the loader rather
    than resolved by path-order guessing.

    Args:
        root: Root of the live project, including ignored build directories.
    Returns:
        All databases visible to the native provider, in resolution order.
    """
    primary = root / "compile_commands.json"
    if primary.is_file():
        return (primary,)
    excluded_parts = {
        ".git",
        ".agents",
        ".venv",
        "venv",
        "node_modules",
        "3rd_party",
        "third_party",
        "vendor",
    }
    candidates = []
    for path in root.rglob("compile_commands.json"):
        if not path.is_file():
            continue
        relative = path.relative_to(root)
        if any(part in excluded_parts for part in relative.parts[:-1]):
            continue
        candidates.append(path)
    return tuple(sorted(candidates))


def _translation_unit_spec(
    snapshot: RepositoryAnalysisSnapshot, database: Path, entry: dict[str, object]
) -> TranslationUnitBuildSpec | None:
    """Adapt one external compilation-database entry to the fixed internal contract."""
    if "directory" not in entry or "file" not in entry:
        return None
    raw_directory = entry["directory"]
    raw_file = entry["file"]
    if not isinstance(raw_directory, str) or not isinstance(raw_file, str):
        return None

    if "arguments" in entry:
        raw_arguments = entry["arguments"]
        if not isinstance(raw_arguments, list) or not all(
            isinstance(item, str) for item in raw_arguments
        ):
            return None
        arguments = tuple(raw_arguments)
    else:
        if "command" not in entry:
            return None
        command = entry["command"]
        if not isinstance(command, str):
            return None
        arguments = tuple(shlex.split(command, posix=True))

    compiler_index = _compiler_index(arguments)
    if compiler_index is None:
        return None
    compiler = arguments[compiler_index]
    family = CompilerFamily.from_executable(compiler)
    directory = Path(raw_directory).resolve()
    path = repository_path(snapshot.root, directory, raw_file)
    if path is None or path not in snapshot.language_units:
        return None
    return TranslationUnitBuildSpec(
        path=path,
        directory=directory,
        compiler=compiler,
        arguments=arguments,
        family=family,
        database=database,
        repository_root=snapshot.root.resolve(),
    )


def load_compilation_database_variants(
    snapshot: RepositoryAnalysisSnapshot,
) -> dict[str, tuple[TranslationUnitBuildSpec, ...]]:
    """Retain each snapshot-owned compiler command for its translation units.

    Args:
        snapshot: The source snapshot owning both source bytes and build-contract bytes.

    Returns:
        Source paths mapped to distinct authoritative compilation commands. Immutable
        revisions consume only the compilation databases captured in that revision;
        they never fall back to the current worktree's build configuration.
    """
    if snapshot.label in {"WORKTREE", "DIRECTORY"}:
        database_rows = []
        for path in compilation_database_candidates(snapshot.root):
            try:
                source = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            database_rows.append((path, source))
        databases = tuple(database_rows)
    else:
        excluded_parts = {
            ".git",
            ".agents",
            ".venv",
            "venv",
            "node_modules",
            "3rd_party",
            "third_party",
            "vendor",
            "vendored",
        }
        paths = tuple(
            sorted(
                path
                for path in snapshot.native_project_configs
                if Path(path).name == "compile_commands.json"
                and not any(part in excluded_parts for part in Path(path).parts[:-1])
            )
        )
        root_database = "compile_commands.json"
        selected = (root_database,) if root_database in paths else paths
        databases = tuple(
            (snapshot.root / path, snapshot.native_project_configs[path])
            for path in selected
        )
    variants: dict[
        str, dict[tuple[Path, tuple[str, ...]], TranslationUnitBuildSpec]
    ] = {}
    for database, source in databases:
        try:
            payload = json.loads(source)
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
        if type(payload) is not list:
            continue
        for entry in payload:
            if type(entry) is not dict:
                continue
            candidate = _translation_unit_spec(snapshot, database, entry)
            if candidate is None:
                continue
            identity = (candidate.directory, candidate.arguments)
            if candidate.path not in variants:
                variants[candidate.path] = {}
            if identity not in variants[candidate.path]:
                variants[candidate.path][identity] = candidate
    return {
        path: tuple(
            records[key]
            for key in sorted(records, key=lambda row: (str(row[0]), row[1]))
        )
        for path, records in sorted(variants.items())
    }


def compilation_variant_identity(spec: TranslationUnitBuildSpec) -> str:
    """Hash one exact authored translation-unit command and its database provenance.

    Args:
        spec: An unmodified command from the compilation database.

    Returns:
        SHA256 identity for this source, compilation database, working directory,
        and argument vector; distinct target commands never share this identity.
    """
    payload = json.dumps(
        [spec.path, str(spec.database), str(spec.directory), list(spec.arguments)],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def load_compilation_database(
    snapshot: RepositoryAnalysisSnapshot,
) -> dict[str, TranslationUnitBuildSpec]:
    """Load only translation units with one unambiguous authored build command.

    Args:
        snapshot: Repository snapshot owning the source and build contracts.

    Returns:
        A stable single-command mapping for legacy single-target consumers. A TU
        with multiple different authored target commands is excluded rather than
        silently selecting or combining incompatible compilation semantics.
    """
    return {
        path: records[0]
        for path, records in load_compilation_database_variants(snapshot).items()
        if len(records) == 1
    }


def _source_argument(spec: TranslationUnitBuildSpec, argument: str) -> bool:
    """Return whether an argument names the authored translation-unit source."""
    path = repository_path(spec.repository_root, spec.directory, argument)
    return path == spec.path


def _gnu_syntax_command(
    spec: TranslationUnitBuildSpec, source: Path | None
) -> tuple[str, ...]:
    """Build a no-output GCC/Clang command while preserving authored semantic flags."""
    compiler_index = _compiler_index(spec.arguments)
    if compiler_index is None:
        return ()
    output: list[str] = list(spec.arguments[: compiler_index + 1])
    index = compiler_index + 1
    replaced_source = False
    while index < len(spec.arguments):
        argument = spec.arguments[index]
        if argument == "-c" or argument in _GNU_DEPENDENCY_FLAGS:
            index += 1
            continue
        if argument in _GNU_VALUE_FLAGS:
            index += 2
            continue
        if any(
            argument.startswith(prefix) for prefix in ("-o", "-MF", "-MT", "-MQ", "-MJ")
        ):
            index += 1
            continue
        if _source_argument(spec, argument):
            output.append(str(source) if source is not None else argument)
            replaced_source = True
        else:
            output.append(argument)
        index += 1
    if source is not None and not replaced_source:
        output.append(str(source))
    output.append("-fsyntax-only")
    return tuple(output)


def _msvc_syntax_command(
    spec: TranslationUnitBuildSpec, source: Path | None
) -> tuple[str, ...]:
    """Build a no-output MSVC command while preserving authored semantic flags."""
    compiler_index = _compiler_index(spec.arguments)
    if compiler_index is None:
        return ()
    output: list[str] = list(spec.arguments[: compiler_index + 1])
    replaced_source = False
    for argument in spec.arguments[compiler_index + 1 :]:
        lower = argument.lower()
        if lower == "/c" or lower.startswith(("/fo", "/fd", "/fe")):
            continue
        if _source_argument(spec, argument):
            output.append(str(source) if source is not None else argument)
            replaced_source = True
        else:
            output.append(argument)
    if source is not None and not replaced_source:
        output.append(str(source))
    output.append("/Zs")
    return tuple(output)


def check_native_syntax(
    spec: TranslationUnitBuildSpec,
    timeout: float = 30.0,
) -> NativeSyntaxResult:
    """Execute the authored compiler in no-output syntax mode.

    Args:
        spec: Authoritative translation-unit build contract from the compilation database.
        timeout: Maximum native compiler execution time in seconds.

    Returns:
        Native syntax evidence. Missing compilers and timeouts remain ``UNAVAILABLE``;
        semantic providers do not reinterpret this result.
    """
    command = spec.native_syntax_command()
    if not command:
        return NativeSyntaxResult(NativeSyntaxState.UNAVAILABLE, ())
    executable = command[0]
    resolved = (
        shutil.which(executable) if not Path(executable).is_absolute() else executable
    )
    if resolved is None or not Path(resolved).exists():
        return NativeSyntaxResult(NativeSyntaxState.UNAVAILABLE, command)
    try:
        completed = subprocess.run(
            command,
            cwd=spec.directory,
            text=True,
            encoding="utf-8",
            errors="surrogateescape",
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return NativeSyntaxResult(
            NativeSyntaxState.UNAVAILABLE, command, stderr=str(error)
        )
    return NativeSyntaxResult(
        NativeSyntaxState.PASS if completed.returncode == 0 else NativeSyntaxState.FAIL,
        command,
        completed.returncode,
        completed.stderr.strip(),
    )


# Compilation database remains the sole translation-unit build truth.
_BUILD_MARKERS = {
    "CMakeLists.txt": "cmake",
    "meson.build": "meson",
    "Makefile": "make",
    "makefile": "make",
    "GNUmakefile": "make",
}


def discover_native_build_contracts(
    snapshot: RepositoryAnalysisSnapshot,
    build_specs: dict[str, TranslationUnitBuildSpec] | None = None,
) -> dict[str, object]:
    """Identify authored build systems and actually available compiler commands.

    Only WORKTREE/DIRECTORY can attest toolchain paths and build artifacts.
    A marker without a compilation database is not a compiled translation-unit
    contract. No default C++ standard, include path, or compiler is fabricated.

    Args:
        snapshot: Shared source snapshot for build-marker and source identity checks.
        build_specs: Existing authoritative compilation contracts, when already loaded.

    Returns:
        Read-only build-system origins and toolchain readiness, with UNKNOWN for
        missing or stale native evidence. A ready compiler is not a type proof.
    """
    if snapshot.label not in {"WORKTREE", "DIRECTORY"}:
        return {
            "status": "NOT_MEASURED",
            "build_systems": (),
            "translation_units": (),
            "reason": "immutable source snapshots cannot attest disk build tools",
        }
    root = snapshot.root.resolve()
    marked: set[tuple[str, str]] = set()
    # Search only the owning source directories and their ancestors; do not
    # recursively walk unrelated caches or vendored trees a second time.
    directories: set[Path] = {root}
    for relative in snapshot.language_units:
        source_dir = (root / relative).parent
        while source_dir.is_relative_to(root):
            directories.add(source_dir)
            if source_dir == root:
                break
            source_dir = source_dir.parent
    for directory in sorted(directories):
        for marker, build_system in _BUILD_MARKERS.items():
            if (directory / marker).is_file():
                marked.add((directory.relative_to(root).as_posix(), build_system))
    specs = (
        build_specs if build_specs is not None else load_compilation_database(snapshot)
    )
    observed: list[dict[str, object]] = []
    for relative, spec in specs.items():
        # Do not silently replace a missing author-specified compiler with a
        # different family, version, or compiler from the host PATH.
        compiler = spec.compiler
        resolved = (
            compiler
            if Path(compiler).is_absolute()
            else str(spec.directory / compiler)
            if "/" in compiler or "\\" in compiler
            else shutil.which(compiler)
        )
        first = spec.arguments[0] if spec.arguments else ""
        executable = (
            shutil.which(first) if first and not Path(first).is_absolute() else first
        )
        available = (
            resolved is not None
            and Path(resolved).is_file()
            and bool(executable)
            and Path(executable).is_file()
        )
        source_file = root / relative
        identity_matches = (
            source_file.is_file()
            and source_file.read_bytes()
            == snapshot.language_units[relative].source.encode("utf-8")
        )
        observed.append(
            {
                "source": relative,
                "database": spec.database.relative_to(root).as_posix(),
                "compiler": compiler,
                "family": spec.family.value,
                "compiler_available": available,
                "source_identity_matches": identity_matches,
                "native_syntax_ready": available
                and identity_matches
                and bool(spec.native_syntax_command()),
                "command": spec.native_syntax_command(),
            }
        )
    # An empty database cannot become a positive toolchain claim.
    return {
        "status": "MUST"
        if observed and all(x["native_syntax_ready"] for x in observed)
        else "UNKNOWN",
        "build_systems": tuple(sorted(marked)),
        "translation_units": tuple(observed),
        "reason": "compilation database and authored compiler"
        if observed
        else "no authoritative compilation database",
    }
