"""Real Go module/build-tag semantics using go list exports and go/types."""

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

_PROBE = Path(__file__).with_name("GoSemanticProbe.go")


def observe_go_semantics(
    snapshot: RepositoryAnalysisSnapshot,
    trusted_compile: bool = False,
    build_tags: tuple[str, ...] = (),
) -> dict[str, object]:
    """Resolve authored Go packages via offline go list exports and go/types.

    Args:
        snapshot: Sole Go sources and go.mod/go.work metadata owner.
        trusted_compile: Explicit authorization to compile the actual Go modules.
        build_tags: Caller-selected Go build constraint tags.

    Returns:
        Compiler-resolved source declarations, references and explicit inactive
        source conditions. Incomplete module/build evidence is never promoted.

    Raises:
        ValueError: Invalid Snapshot source or build-tag contract.
        RuntimeError: RQG's own Go semantic probe fails.
    """
    units = {
        path: unit
        for path, unit in (
            snapshot.language_units | snapshot.syntax_candidate_units
        ).items()
        if unit.language == "go"
    }
    sources = tuple(
        (path, hashlib.sha256(unit.source.encode("utf-8")).hexdigest())
        for path, unit in sorted(units.items())
    )
    modules = {
        path: source
        for path, source in snapshot.native_project_configs.items()
        if path.rsplit("/", 1)[-1] == "go.mod"
    }
    result: dict[str, object] = {
        "status": "NOT_MEASURED",
        "provider": "go-list-export-go-types",
        "snapshot": snapshot.label,
        "sources": sources,
        "module_digests": tuple(
            (path, hashlib.sha256(source.encode("utf-8")).hexdigest())
            for path, source in sorted(snapshot.native_project_configs.items())
        ),
        "build_tags": build_tags,
        "types": (),
        "functions": (),
        "calls": (),
        "closures": (),
        "inactive_sources": (),
        "binding_proof": "UNKNOWN",
    }
    if not sources:
        return result
    for path in (*units, *snapshot.native_project_configs):
        p = PurePosixPath(path)
        if p.is_absolute() or ".." in p.parts or p.as_posix() != path or "\\" in path:
            raise ValueError(f"Go Snapshot source path is invalid: {path}")
    if any(
        not tag or not all(ch.isalnum() or ch == "_" for ch in tag)
        for tag in build_tags
    ):
        raise ValueError("Invalid Go build tag")
    if not trusted_compile:
        return {**result, "status": "UNKNOWN_NOT_AUTHORIZED"}
    if snapshot.label not in {"WORKTREE", "DIRECTORY", "FIXTURE"}:
        return {**result, "status": "NOT_MEASURED_REVISION"}
    if not modules:
        return {**result, "status": "UNKNOWN_NO_MODULE"}
    go = shutil.which("go")
    if go is None:
        return {**result, "status": "UNKNOWN_COMPILER_UNAVAILABLE"}
    version_result = run_bounded_command((go, "version"), timeout=10)
    if version_result.returncode != 0:
        return {**result, "status": "UNKNOWN_COMPILER_UNAVAILABLE"}
    environment = dict(os.environ)
    environment.update(GOPROXY="off", GOSUMDB="off", GOTOOLCHAIN="local")
    with tempfile.TemporaryDirectory(prefix="rqg-go-semantic-") as temporary:
        root = Path(temporary)
        for path, unit in sorted(units.items()):
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(unit.source, encoding="utf-8")
        for path, source in sorted(snapshot.native_project_configs.items()):
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(source, encoding="utf-8")
        workspace = root / "go.work"
        environment["GOWORK"] = str(workspace) if workspace.is_file() else "off"
        manifests: list[str] = []
        for module in sorted(modules):
            directory = (root / module).parent
            command = [go, "list", "-deps", "-export", "-json"]
            if build_tags:
                command.extend(("-tags", ",".join(build_tags)))
            command.append("./...")
            try:
                listing = run_bounded_command(
                    command, timeout=90, cwd=directory, env=environment
                )
            except subprocess.TimeoutExpired:
                return {**result, "status": "UNKNOWN_COMPILER_TIMEOUT"}
            if listing.returncode != 0:
                return {
                    **result,
                    "status": "GO_BUILD_REPORTED_FAILURE",
                    "diagnostics": listing.stderr[:4000],
                    "returncode": listing.returncode,
                }
            manifests.append(listing.stdout)
        manifest = root / "go-packages.json"
        manifest.write_text("\n".join(manifests), encoding="utf-8")
        probe = root / (
            "go-semantic-probe.exe" if os.name == "nt" else "go-semantic-probe"
        )
        compile_environment = {**environment, "GO111MODULE": "off", "GOWORK": "off"}
        built = run_bounded_command(
            (go, "build", "-o", str(probe), str(_PROBE)),
            timeout=90,
            cwd=root,
            env=compile_environment,
        )
        if built.returncode != 0:
            raise RuntimeError(
                "RQG Go semantic probe failed to compile: " + built.stderr[:4000]
            )
        try:
            observed = run_bounded_command(
                (str(probe), str(root), str(manifest)), timeout=30, cwd=root
            )
        except subprocess.TimeoutExpired:
            return {**result, "status": "UNKNOWN_PROVIDER_TIMEOUT"}
        if observed.returncode != 0:
            raise RuntimeError(
                "RQG Go semantic probe failed: " + observed.stderr[:4000]
            )
        types: list[dict[str, object]] = []
        functions: list[dict[str, object]] = []
        calls: list[dict[str, object]] = []
        closures: list[dict[str, object]] = []
        analyzed: set[str] = set()
        for line in observed.stdout.splitlines():
            parts = line.split("\t")
            if parts[0] not in {"TYPE", "FUNC", "METHOD", "CALL", "CLOSURE", "SOURCE"}:
                raise ValueError("Unexpected Go compiler record")
            fields = [
                base64.b64decode(field, validate=True).decode("utf-8")
                for field in parts[1:]
            ]
            expected_count = (
                2 if parts[0] == "SOURCE" else 5 if parts[0] == "CALL" else 4
            )
            if len(fields) != expected_count or fields[0] not in units:
                raise ValueError(
                    "Malformed Go semantic record or foreign Snapshot source"
                )
            path = fields[0]
            if parts[0] == "SOURCE":
                analyzed.add(path)
            elif path not in analyzed:
                raise ValueError("Go semantic record missing source-owner declaration")
            if parts[0] == "TYPE":
                types.append(
                    {
                        "path": path,
                        "symbol": fields[1],
                        "line": int(fields[2]),
                        "package": fields[3],
                        "binding_proof": "MUST",
                    }
                )
            elif parts[0] in {"FUNC", "METHOD"}:
                functions.append(
                    {
                        "path": path,
                        "symbol": fields[1],
                        "line": int(fields[2]),
                        "package": fields[3],
                        "kind": "method" if parts[0] == "METHOD" else "function",
                        "binding_proof": "MUST",
                    }
                )
            elif parts[0] == "CLOSURE":
                closures.append(
                    {
                        "path": path,
                        "symbol": fields[1],
                        "line": int(fields[2]),
                        "owner": fields[3],
                        "execution_proof": "UNKNOWN",
                    }
                )
            elif parts[0] == "CALL":
                if fields[4] not in {"DIRECT", "MAY_DISPATCH"}:
                    raise ValueError("Unexpected Go dispatch classification")
                calls.append(
                    {
                        "path": path,
                        "caller": fields[1],
                        "callee": fields[2],
                        "line": int(fields[3]),
                        "dispatch": fields[4],
                        "symbol_resolution": "MUST",
                        "execution_proof": "UNKNOWN",
                    }
                )
        return {
            **result,
            "status": "GO_TYPES_VERIFIED",
            "compiler_version": version_result.stdout.strip(),
            "types": tuple(types),
            "functions": tuple(functions),
            "calls": tuple(calls),
            "closures": tuple(closures),
            "inactive_sources": tuple(sorted(set(units) - analyzed)),
            "binding_proof": "MUST",
        }
