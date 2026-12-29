"""Create a small, sealed source bundle for public installer acceptance."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys

from runtime.src.integrity import seal_release_tree


def prepare_installation_fixture(source: Path, root: Path) -> dict[str, str]:
    """Copy real runtime sources and independent native asset identities.

    The tiny binary payload tests installation, identity checks and rollback;
    it deliberately does not stand in for a Graph semantic acceptance run.
    """
    environment = {
        key: value for key, value in os.environ.items() if not key.startswith("GIT_")
    }
    bundle = root / "bundle"
    subprocess.run(
        ["git", "clone", "--shared", "--single-branch", str(source), str(bundle)],
        env=environment,
        check=True,
        capture_output=True,
    )
    # The clone starts at HEAD; reflect directories removed in the working tree.
    for entry in bundle.iterdir():
        if entry.name != ".git" and entry.is_dir() and not (source / entry.name).exists():
            shutil.rmtree(entry)
    for relative in ("runtime", "scripts", "references", "templates", "metadata"):
        shutil.copytree(
            source / relative,
            bundle / relative,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "bin"),
            dirs_exist_ok=True,
        )
    for relative in (
        "SKILL.md",
        "requirements.txt",
        ".gitattributes",
        "runtime/rqggraph/Cargo.lock",
        "maintainer/development/BIFROST-OVERLAY.json",
    ):
        destination = bundle / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / relative, destination)
    for relative in (
        "runtime/rqggraph/crates/input.rs",
        "tests/cases/qg/input.py",
        "tests/utils/input.py",
        "bootstrap/install.cjs",
        ".bifrost/cache/input.db",
    ):
        destination = bundle / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text("source-only fixture\n", encoding="utf-8")
    seal_release_tree(bundle, "skill")
    identity = subprocess.run(
        [
            "git",
            "-C",
            str(source),
            "rev-parse",
            "HEAD",
            "HEAD^{tree}",
            "HEAD:runtime/rqggraph/crates",
            "HEAD:runtime/rqggraph",
        ],
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()
    lock = dict(
        line.split("=", 1)
        for line in (bundle / "metadata/RELEASE.lock").read_text().splitlines()
    )
    overlay_bytes = (
        bundle / "maintainer/development/BIFROST-OVERLAY.json"
    ).read_bytes()
    triples = {
        ("Linux", "x86_64"): "x86_64-unknown-linux-gnu",
        ("Linux", "aarch64"): "aarch64-unknown-linux-gnu",
        ("Darwin", "x86_64"): "x86_64-apple-darwin",
        ("Darwin", "arm64"): "aarch64-apple-darwin",
        ("Windows", "AMD64"): "x86_64-pc-windows-msvc",
    }
    binary = root / "graph-asset"
    binary.write_bytes(b"native installation payload\n")
    record = {
        "schema": "rqg.local-codex-build-record.v1",
        "release_version": lock["version"],
        "source_head": identity[0],
        "source_tree": identity[1],
        "bifrost_gitlink": identity[2],
        "graph_subtree_tree": identity[3],
        "cargo_lock_sha256": hashlib.sha256(
            (bundle / "runtime/rqggraph/Cargo.lock").read_bytes()
        ).hexdigest(),
        "bifrost_overlay_manifest_sha256": hashlib.sha256(overlay_bytes).hexdigest(),
        "bifrost_overlay_files": json.loads(overlay_bytes)["files"],
        "host_and_target_triple": triples[platform.system(), platform.machine()],
        "features": ["flow"],
        "binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
        "glibc_max_symbol_version": "2.17",
    }
    manifest = root / "build.json"
    manifest.write_text(json.dumps(record), encoding="utf-8")
    destination = root / "host/.agents/skills/repository-quality-guard"
    destination.mkdir(parents=True)
    (destination / "old-installation.txt").write_text("previous installation\n")
    host_agents = root / "host/AGENTS.md"
    host_agents.write_text("existing host instructions\n")
    return {
        "bundle": str(bundle),
        "destination": str(destination),
        "asset": str(binary),
        "manifest": str(manifest),
    }


if __name__ == "__main__":
    print(
        json.dumps(prepare_installation_fixture(Path(sys.argv[1]), Path(sys.argv[2])))
    )
