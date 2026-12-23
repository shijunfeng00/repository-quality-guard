"""Atomically install a sealed Repository Quality Guard runtime into `.agents`."""

from __future__ import annotations

import argparse
import hashlib
import importlib
import importlib.util
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any

if __name__ == "__main__" and not sys.flags.dont_write_bytecode:
    os.execv(
        sys.executable,
        [sys.executable, "-B", str(Path(__file__).resolve()), *sys.argv[1:]],
    )


def _load_module(path: Path, stem: str) -> tuple[str, object]:
    """Load one release utility module from an exact path."""
    if not path.is_file():
        raise RuntimeError(f"release file missing: {path}")
    name = f"_{stem}_{uuid.uuid4().hex}"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load release module: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return name, module


def _release_identity(bundle: Path) -> str:
    """Verify the source Skill and return its manifest seal."""
    module_name, integrity = _load_module(
        bundle / "runtime" / "src" / "integrity.py", "rqg_integrity"
    )
    try:
        manifest = bundle / "metadata" / "MANIFEST.sha256"
        if not manifest.is_file():
            raise RuntimeError("source Skill is missing metadata/MANIFEST.sha256")
        digest = hashlib.sha256()
        with manifest.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        seal = digest.hexdigest()
        result = integrity.verify_release_integrity(
            {
                integrity.RELEASE_HOME_ENV: str(bundle),
                integrity.RELEASE_SEAL_ENV: seal,
            }
        )
        if not result.passed:
            raise RuntimeError(
                "source Skill integrity failed: " + "; ".join(result.issues)
            )
        return str(seal)
    finally:
        del sys.modules[module_name]


def _remove_tree(path: Path) -> None:
    """Remove an existing staging or retired installation directory."""
    if path.exists():
        shutil.rmtree(path)


def _repo_for_destination(destination: Path) -> Path:
    """Validate the fixed `.agents/skills/repository-quality-guard` layout."""
    if destination.name != "repository-quality-guard":
        raise RuntimeError("destination must end with repository-quality-guard")
    if (
        destination.parent.name != "skills"
        or destination.parent.parent.name != ".agents"
    ):
        raise RuntimeError(
            "destination must be <repo>/.agents/skills/repository-quality-guard"
        )
    return destination.parent.parent.parent


def _profile_selection(
    bundle: Path, repo: Path, explicit: str
) -> tuple[Any, Any | None]:
    """Resolve install-time Profile using the verified bundle's Portable precedence."""
    bundle_text = str(bundle)
    inserted = bundle_text not in sys.path
    if inserted:
        sys.path.insert(0, bundle_text)
    try:
        profiles = importlib.import_module("runtime.src.project_profiles")
    finally:
        if inserted:
            sys.path.remove(bundle_text)
    selection = profiles.resolve_profile_reference(
        repo,
        explicit or None,
        release_root=bundle,
    )
    if selection.source == "explicit-cli":
        sys.stdout.write(
            f"[QG] Install profile selected: '{selection.name}' (source=explicit-cli).\n"
        )
    elif selection.source == "auto-directory-name":
        sys.stdout.write(
            f"[QG] Auto-selected install profile '{selection.name}' because repository "
            "directory name matches an available profile. (source=auto-directory-name)\n"
        )
    else:
        sys.stdout.write(
            "[QG] No install profile selected; freezing generic policy. (source=generic)\n"
        )
    profile = profiles.get_project_profile(selection.reference)
    return selection, profile


def _copy_agents_tree(bundle: Path, target: Path) -> None:
    """Copy first-party runtime while rejecting retired source-tree directories."""
    forbidden_source_dirs = (
        bundle / "tools",
        bundle / "tests_support",
        bundle / "scripts" / "ci",
    )
    existing_source_dirs = [path for path in forbidden_source_dirs if path.exists()]
    if existing_source_dirs:
        relative = existing_source_dirs[0].relative_to(bundle).as_posix()
        raise RuntimeError(f"source tree contains forbidden directory: {relative}")
    ignored_names = shutil.ignore_patterns(
        ".git",
        ".hg",
        ".svn",
        "*.whl",
        "*.pyc",
        "*.pyo",
        "__pycache__",
        ".ruff_cache",
        ".pytest_cache",
        "tests",
        "README.md",
        "README_zh.md",
        "README_en.md",
        "AGENTS.md",
        "templates",
        "profiles",
        "installed",
        "offline",
        "node_modules",
        "vendor",
        "wheels",
        "packages",
        "maintainer",
    )

    def _ignore_distribution_assets(directory: str, names: list[str]) -> set[str]:
        """Exclude the source-only CI tree only at the repository scripts root."""
        ignored = set(ignored_names(directory, names))
        if Path(directory).resolve() == bundle.resolve():
            ignored.update(
                {
                    "test_support",
                    "bootstrap",
                    "package.json",
                    "HANDOFF.md",
                    ".bifrost",
                }
            )
        if Path(directory).resolve() == (bundle / "runtime").resolve():
            ignored.update({"rqggraph", "rqgtest"})
        if Path(directory).resolve() == (bundle / "scripts").resolve():
            ignored.update(
                {
                    "build_release.py",
                    "verify_release.py",
                    "install_dev_hooks.py",
                    "source_pre_push.py",
                }
            )
        return ignored

    shutil.copytree(bundle, target, ignore=_ignore_distribution_assets)
    forbidden = [
        target / "offline",
        target / "packages",
        target / "profiles",
        target / "tests",
        target / "tests_support",
        target / "tools",
        target / "maintainer",
        *(
            target / "scripts" / name
            for name in (
                "build_release.py",
                "verify_release.py",
                "install_dev_hooks.py",
                "source_pre_push.py",
            )
        ),
        target / "README.md",
        target / "README_zh.md",
        target / "README_en.md",
        target / "AGENTS.md",
        target / "runtime" / "releases",
        target / "runtime" / "CURRENT",
        target / "runtime" / "src" / "repo_quality_guard",
    ]
    existing = [path for path in forbidden if path.exists()]
    if existing:
        raise RuntimeError(
            f"installed tree contains distribution-only path: {existing[0]}"
        )
    if any(target.rglob("*.whl")) or any(target.rglob("*.pyc")):
        raise RuntimeError("installed tree must not contain wheels or Python bytecode")
    if any(path.name == "node_modules" for path in target.rglob("*")):
        raise RuntimeError("installed tree must not contain node_modules")
    required = (
        "SKILL.md",
        "scripts/quality_guard.py",
        "runtime/src/evidence_graph.py",
        "scripts/git_hook_install.py",
        "runtime/install_dependencies.py",
        "runtime/dependencies.lock.json",
        "runtime/src/workflow.py",
        "runtime/src/evidence_lookup.py",
        "runtime/src/evidence_graph.py",
        "runtime/src/profile_api.py",
        "runtime/src/integrity.py",
    )
    missing = [relative for relative in required if not (target / relative).is_file()]
    if missing:
        raise RuntimeError(f"installed tree is missing required runtime: {missing[0]}")


def _profile_source_dir(bundle: Path, reference: str) -> Path:
    """Resolve an explicit Profile directory or a bundled Profile name."""
    candidate = Path(reference).expanduser()
    if candidate.is_dir():
        return candidate.resolve()
    return (bundle / "profiles" / reference).resolve()


def _write_installed_policy(
    bundle: Path,
    staging: Path,
    selection: Any,
    profile: Any | None,
) -> Path:
    """Copy only the selected Profile and write immutable Installed Policy metadata."""
    installed = staging / "installed"
    installed.mkdir(parents=True, exist_ok=True)
    if profile is not None:
        if not selection.reference:
            raise RuntimeError("profile selection lost its source reference")
        source_dir = _profile_source_dir(bundle, str(selection.reference))
        if not (source_dir / "profile.json").is_file():
            raise RuntimeError(f"selected profile payload missing: {source_dir}")
        shutil.copytree(
            source_dir,
            installed / "profile",
            ignore=shutil.ignore_patterns(
                "__pycache__",
                "*.pyc",
                "*.pyo",
                "AGENTS.md",
                "README.md",
                "README_zh.md",
                "README_en.md",
                "tests",
                "docs",
                "examples",
            ),
        )
    payload = {
        "schema": "repository-quality-guard/installed-policy-v1",
        "profile_name": profile.name if profile is not None else "",
        "profile_version": profile.version if profile is not None else "",
        "profile_source": selection.source,
        "disabled_rules": list(profile.disabled_rules) if profile is not None else [],
        "capabilities": list(profile.capabilities) if profile is not None else [],
    }
    policy = installed / "POLICY.json"
    policy.write_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    return policy


def _agents_source(bundle: Path, selection: Any, profile: Any | None) -> Path:
    """Return the complete Profile AGENTS.md or the generic bootstrap resource."""
    if profile is not None and profile.agents_file:
        if not selection.reference:
            raise RuntimeError("profile AGENTS.md has no source reference")
        source = (
            _profile_source_dir(bundle, str(selection.reference)) / profile.agents_file
        )
        if not source.is_file():
            raise RuntimeError(f"selected Profile AGENTS.md missing: {source}")
        return source
    source = bundle / "templates" / "AGENTS.template.md"
    if not source.is_file():
        raise RuntimeError(
            "source Skill is missing generic templates/AGENTS.template.md"
        )
    return source


def _seal_agents_tree(target: Path) -> str:
    """Seal and immediately verify the dependency-media-free installed tree."""
    module_name, integrity = _load_module(
        target / "runtime" / "src" / "integrity.py", "rqg_installed_integrity"
    )
    try:
        seal = str(integrity.seal_release_tree(target, "agents"))
        result = integrity.verify_release_integrity(
            {
                integrity.RELEASE_HOME_ENV: str(target),
                integrity.RELEASE_SEAL_ENV: seal,
            }
        )
        if not result.passed:
            raise RuntimeError(
                "installed integrity failed: " + "; ".join(result.issues)
            )
        return seal
    finally:
        del sys.modules[module_name]
        shutil.rmtree(target / "runtime" / "src" / "__pycache__", ignore_errors=True)


def _git_persistence_preflight(repo: Path, destination: Path) -> None:
    """Reject ignore rules that would prevent runtime/AGENTS persistence."""
    probe = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--is-inside-work-tree"],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="surrogateescape",
    )
    if probe.returncode != 0 or probe.stdout.strip() != "true":
        return
    relative = destination.relative_to(repo)
    required = [
        relative / "SKILL.md",
        relative / "scripts" / "quality_guard.py",
        relative / "runtime" / "src" / "evidence_graph.py",
        relative / "scripts" / "git_hook_install.py",
        relative / "runtime" / "install_dependencies.py",
        relative / "runtime" / "src" / "workflow.py",
        relative / "runtime" / "src" / "integrity.py",
        relative / "installed" / "POLICY.json",
    ]
    ignored = subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "check-ignore",
            "--no-index",
            "--",
            *(path.as_posix() for path in required),
        ],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="surrogateescape",
    )
    if ignored.returncode not in {0, 1}:
        raise RuntimeError(
            "cannot validate Git persistence ignore state: "
            + (ignored.stderr.strip() or ignored.stdout.strip())
        )
    if ignored.returncode == 0:
        raise RuntimeError(
            "Git ignore/exclude would prevent Repository Quality Guard persistence: "
            + ignored.stdout.strip()
        )


def _create_host_agents_if_missing(repo: Path, source: Path) -> bool:
    """Create root AGENTS.md only when absent; never overwrite shared host instructions."""
    target = repo / "AGENTS.md"
    if target.exists():
        return False
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    descriptor = os.open(target, flags, 0o644)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(source.read_bytes())
            stream.flush()
            os.fsync(stream.fileno())
    except (OSError, ValueError):
        target.unlink(missing_ok=True)
        raise
    return True


def _activate_release(
    staging: Path, destination: Path, repo: Path, agents_source: Path
) -> None:
    """Atomically activate `.agents`; root AGENTS.md is host-owned/create-if-missing only."""
    old = destination.with_name(f".{destination.name}.old-{uuid.uuid4().hex}")
    moved_old = destination.exists()
    installed_new = False
    created_agents = False
    success = False
    host_agents_preexisted = (repo / "AGENTS.md").exists()
    try:
        if moved_old:
            os.replace(destination, old)
        os.replace(staging, destination)
        installed_new = True
        if not host_agents_preexisted:
            # O_EXCL closes the race: another actor creating AGENTS.md aborts install
            # rather than letting QG overwrite or silently claim ownership.
            created_agents = _create_host_agents_if_missing(repo, agents_source)
        success = True
    finally:
        _remove_tree(staging)
        if success:
            _remove_tree(old)
        else:
            if installed_new:
                _remove_tree(destination)
            if moved_old and old.exists():
                os.replace(old, destination)
            if created_agents:
                (repo / "AGENTS.md").unlink(missing_ok=True)


def _validate_graph_source(bundle: Path, record: dict[str, Any]) -> None:
    """Bind the binary's build record to this bundle's exact native source inputs."""
    environment = {
        key: value for key, value in os.environ.items() if not key.startswith("GIT_")
    }
    build_head = record.get("source_head")
    if not isinstance(build_head, str) or not re.fullmatch(r"[0-9a-f]{40}", build_head):
        raise RuntimeError(
            "graph manifest source_head must identify the original build commit"
        )
    overlay_relative = "maintainer/development/BIFROST-OVERLAY.json"
    identity = subprocess.run(
        [
            "git",
            "-C",
            str(bundle),
            "rev-parse",
            f"{build_head}^{{tree}}",
            f"{build_head}:runtime/rqggraph",
            "HEAD:runtime/rqggraph",
            "HEAD:runtime/rqggraph/crates",
            f"{build_head}:{overlay_relative}",
            f"HEAD:{overlay_relative}",
        ],
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    values = identity.stdout.splitlines()
    if identity.returncode or len(values) != 6:
        raise RuntimeError(
            "cannot establish Graph source_head identity from the source bundle"
        )
    build_tree, build_graph, current_graph, recipe_tree, build_overlay, current_overlay = values
    for field, expected in (
        ("source_tree", build_tree),
        ("graph_subtree_tree", build_graph),
        # V1 manifests retain this name for the tracked crates/ recipe tree.
        ("bifrost_gitlink", recipe_tree),
    ):
        if record.get(field) != expected:
            raise RuntimeError(f"graph manifest {field} mismatch")
    if build_graph != current_graph or build_overlay != current_overlay:
        raise RuntimeError("graph asset was built from different Graph source inputs")
    cargo_lock = hashlib.sha256(
        (bundle / "runtime/rqggraph/Cargo.lock").read_bytes()
    ).hexdigest()
    if record.get("cargo_lock_sha256") != cargo_lock:
        raise RuntimeError("graph manifest Cargo.lock SHA256 mismatch")
    if record.get("features") != ["flow"]:
        raise RuntimeError("graph manifest must use the flow feature contract")
    graph_changes = subprocess.run(
        [
            "git",
            "-C",
            str(bundle),
            "diff",
            "--quiet",
            "--ignore-submodules=all",
            "HEAD",
            "--",
            "runtime/rqggraph",
            overlay_relative,
        ],
        env=environment,
        capture_output=True,
        check=False,
    )
    if graph_changes.returncode:
        raise RuntimeError("source bundle Graph files differ from the recorded commit")
    raw_overlay = (bundle / overlay_relative).read_bytes()
    if (
        record.get("bifrost_overlay_manifest_sha256")
        != hashlib.sha256(raw_overlay).hexdigest()
    ):
        raise RuntimeError("graph manifest Bifrost overlay identity mismatch")
    overlay = json.loads(raw_overlay)
    # Older v1 records bind the same restored tree through the inventory digest.
    if record.get("bifrost_source_tree", overlay["restored_tree"]) != overlay["restored_tree"]:
        raise RuntimeError("graph manifest Bifrost restored tree mismatch")
    if record.get("bifrost_overlay_files") != overlay["files"]:
        raise RuntimeError("graph manifest Bifrost overlay files mismatch")


def _install_graph_asset(
    bundle: Path, staging: Path, asset: Path, manifest_path: Path, manifest_sha256: str
) -> None:
    """Install a local binary bound to a caller-verified build record digest."""
    if not re.fullmatch(r"[0-9a-f]{64}", manifest_sha256):
        raise RuntimeError("graph manifest SHA256 must be 64 lowercase hex digits")
    raw = manifest_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != manifest_sha256:
        raise RuntimeError("graph manifest SHA256 mismatch")
    record = json.loads(raw)
    if (
        not isinstance(record, dict)
        or record.get("schema") != "rqg.local-codex-build-record.v1"
    ):
        raise RuntimeError("unsupported graph build manifest schema")
    lock = dict(
        line.split("=", 1)
        for line in (bundle / "metadata" / "RELEASE.lock")
        .read_text(encoding="utf-8")
        .splitlines()
        if "=" in line
    )
    if record.get("release_version") != lock.get("version"):
        raise RuntimeError("graph manifest release version mismatch")
    _validate_graph_source(bundle, record)
    machine, system = platform.machine().lower(), platform.system().lower()
    libc, libc_version = platform.libc_ver()
    triples = {
        ("linux", "x86_64", "glibc"): "x86_64-unknown-linux-gnu",
        ("linux", "aarch64", "glibc"): "aarch64-unknown-linux-gnu",
        ("darwin", "x86_64", ""): "x86_64-apple-darwin",
        ("darwin", "arm64", ""): "aarch64-apple-darwin",
        ("windows", "amd64", ""): "x86_64-pc-windows-msvc",
    }
    triple = triples.get((system, machine, libc if system == "linux" else ""))
    if triple is None or record.get("host_and_target_triple") != triple:
        raise RuntimeError("graph asset platform or libc mismatch")
    if system == "linux":
        minimum = record.get("glibc_max_symbol_version")
        if (
            not isinstance(minimum, str)
            or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", minimum)
            or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", libc_version)
        ):
            raise RuntimeError("graph asset glibc baseline missing or unknown")
        if tuple(map(int, libc_version.split("."))) < tuple(
            map(int, minimum.split("."))
        ):
            raise RuntimeError("graph asset requires a newer glibc")
    expected = record.get("binary_sha256")
    if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise RuntimeError("invalid graph binary SHA256")
    destination = (
        staging
        / "runtime"
        / "bin"
        / ("rqg-graph.exe" if system == "windows" else "rqg-graph")
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    destination.unlink(missing_ok=True)
    with asset.open("rb") as source, destination.open("xb") as target:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
            target.write(chunk)
    if digest.hexdigest() != expected:
        raise RuntimeError("graph asset SHA256 mismatch")
    if system != "windows":
        destination.chmod(0o755)
    (destination.parent / "BUILD-MANIFEST.json").write_bytes(raw)


def deploy(
    bundle: Path,
    destination: Path,
    profile_reference: str = "",
    *,
    graph_asset: Path | None = None,
    graph_manifest: Path | None = None,
    graph_manifest_sha256: str = "",
) -> str:
    """Atomically install QG and freeze exactly one generic/Profile policy.

    Args:
        bundle: Source Skill directory with a verified release manifest.
        destination: Target repository's `.agents/skills/repository-quality-guard` path.
        profile_reference: Explicit Profile name or directory; empty selects by
            repository directory name, then falls back to generic policy.

        graph_asset: Optional local Graph executable to install in the seal.
        graph_manifest: Build record identifying the explicit executable and platform.
        graph_manifest_sha256: Manifest digest from the caller's trusted release record.

    Returns:
        First twenty characters of the installed release seal.

    Raises:
        RuntimeError: Source integrity, installation layout, Profile resources,
            installed payload, or Git persistence validation fails.
        OSError: Filesystem or dependency preparation prevents installation.
    """
    if any((graph_asset, graph_manifest, graph_manifest_sha256)) and not all(
        (graph_asset, graph_manifest, graph_manifest_sha256)
    ):
        raise RuntimeError(
            "graph asset, manifest, and manifest SHA256 must be supplied together"
        )
    bundle = bundle.resolve()
    destination = destination.resolve()
    _release_identity(bundle)
    repo = _repo_for_destination(destination)
    selection, profile = _profile_selection(bundle, repo, profile_reference)
    agents_source = _agents_source(bundle, selection, profile)
    _git_persistence_preflight(repo, destination)

    module_name, installer = _load_module(
        bundle / "runtime" / "install_dependencies.py", "rqg_dependencies"
    )
    try:
        graph_source = installer.graph_source_identity(bundle) if graph_asset is None else None
        installer.prepare_runtime_dependencies(bundle, prune_managed=True)
    finally:
        del sys.modules[module_name]

    destination.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(
        tempfile.mkdtemp(
            prefix=".repository-quality-guard.new-", dir=destination.parent
        )
    )
    _remove_tree(staging)
    try:
        _copy_agents_tree(bundle, staging)
        if graph_asset is not None and graph_manifest is not None:
            _install_graph_asset(
                bundle, staging, graph_asset, graph_manifest, graph_manifest_sha256
            )
        _write_installed_policy(bundle, staging, selection, profile)
        if graph_source is not None:
            (staging / "installed" / "GRAPH-SOURCE.sha256").write_text(graph_source + "\n", encoding="ascii")
        seal = _seal_agents_tree(staging)
        _activate_release(staging, destination, repo, agents_source)
    finally:
        _remove_tree(staging)
    if (destination / "scripts/rqg.py").is_file():
        import runpy

        runpy.run_path(str(destination / "scripts/rqg.py"))["install"](destination)
    return seal[:20]


def main() -> int:
    """Install the command-line bundle and print its installed release seal.

    Returns:
        Zero after a successful deployment; argument and installation failures
        propagate through argparse or the deployment operation.
    """
    parser = argparse.ArgumentParser()
    parser.add_argument("bundle")
    parser.add_argument("destination")
    parser.add_argument(
        "--profile",
        default="",
        metavar="PROFILE",
        help=(
            "install-time Profile name/path; omitted uses exact repository-directory-name "
            "auto-match or generic policy"
        ),
    )
    parser.add_argument(
        "--clean",
        action="store_true",
        help="compatibility no-op; installation is always full staging + atomic replacement",
    )
    parser.add_argument("--graph-asset", type=Path)
    parser.add_argument("--graph-manifest", type=Path)
    parser.add_argument("--graph-manifest-sha256", default="")
    args = parser.parse_args()
    sys.stdout.write(
        f"{deploy(Path(args.bundle), Path(args.destination), args.profile, graph_asset=args.graph_asset, graph_manifest=args.graph_manifest, graph_manifest_sha256=args.graph_manifest_sha256)}\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
