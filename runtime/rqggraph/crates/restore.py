"""Reproduce only RQG's vendored subtree in an isolated destination. No build."""

from pathlib import Path
import json
import subprocess
import sys
import os
import shutil
import tempfile
import hashlib

BASE = "6621b548a9f7b3561ac5f9890b118c003fa5fd19"
HERE = Path(__file__).resolve().parent
UPSTREAM = "https://github.com/BrokkAi/bifrost.git"
COMMIT = "75e40e74aae46ba90cc675dd95ee46f57ffab727"
TREE = "8f807b01a5fb3109bec95f07721b45073c18300b"
EXPECTED = "8c54a854e041e594b3015ebe8c1ce05785618a84"


def git(root, *args, data=None):
    return subprocess.check_output(["git", "-C", str(root), *args], input=data)


def project(root, plan):
    records = []
    for line in git(root, "ls-tree", "-rz", COMMIT).split(b"\0"):
        if not line:
            continue
        entry, name = line.split(b"\t", 1)
        original = name.decode()
        if original not in plan:
            continue
        path, cuts = plan[original]
        mode, kind, sha = entry.split()
        if kind != b"blob" or mode not in (b"100644", b"100755"):
            raise ValueError(original)
        if cuts:
            lines = git(root, "cat-file", "blob", sha.decode()).split(b"\n")
            for start, length in reversed(cuts):
                del lines[start - 1 : start - 1 + length]
            sha = git(
                root, "hash-object", "-w", "--stdin", data=b"\n".join(lines)
            ).strip()
        records.append(mode + b" " + sha + b"\t" + path.encode() + b"\0")
    if len(records) != len(plan):
        raise ValueError("missing pinned paths")
    manifests = [
        HERE / "Cargo.toml",
        HERE / "workspace-hack/build.rs",
        *HERE.glob("*/Cargo.toml"),
    ]
    for path in sorted(manifests):
        sha = git(root, "hash-object", "-w", "--stdin", data=path.read_bytes()).strip()
        records.append(
            b"100644 "
            + sha
            + b"\t"
            + path.relative_to(HERE).as_posix().encode()
            + b"\0"
        )
    git(root, "read-tree", "--empty")
    git(root, "update-index", "-z", "--index-info", data=b"".join(records))
    return git(root, "write-tree").decode().strip()


def apply_overlay(root, recipe):
    """Apply edits to upstream files and stage standalone RQG Rust modules."""
    git(root, "apply", "--cached", "--whitespace=nowarn", str(HERE / "rqg.patch"))
    for name in recipe:
        if not name.endswith(".rs") or name == "workspace-hack/build.rs":
            continue
        blob = git(root, "hash-object", "-w", "--stdin", data=(HERE / name).read_bytes())
        git(root, "update-index", "--add", "--cacheinfo", "100644", blob.decode().strip(), name)
    return git(root, "write-tree").decode().strip()


def main():
    """在新目录装配完整 Graph 工程，校验后供 Cargo 使用。"""

    if len(sys.argv) not in (2, 3):
        raise SystemExit("usage: python restore.py NEW_DIRECTORY [LOCAL_GIT]")
    dest = Path(sys.argv[1]).resolve()
    if dest.exists():
        raise FileExistsError(dest)

    for key in list(os.environ):
        if key.startswith("GIT_") and key not in ("GIT_SSL_CAINFO", "GIT_SSL_CAPATH"):
            del os.environ[key]
    os.environ["GIT_TERMINAL_PROMPT"] = "0"
    inventory = HERE.parents[2] / "maintainer/development/BIFROST-OVERLAY.json"
    info = json.loads(inventory.read_bytes())
    if info["restored_tree"] != EXPECTED:
        raise ValueError("unexpected restored Bifrost identity")
    for name, digest in info["recipe"].items():
        path = HERE / name
        if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError(f"invalid Bifrost build input: {name}")
    with tempfile.TemporaryDirectory() as tmp:
        git(tmp, "init", "-q")
        source = UPSTREAM
        fetch = ["--depth=1"]
        if len(sys.argv) == 3:
            source = str(Path(sys.argv[2]).resolve(strict=True))
            fetch = ["--depth=1", "--no-recurse-submodules"]
        print("Bifrost", COMMIT, "from", source, flush=True)
        git(tmp, "fetch", *fetch, "--no-tags", source, COMMIT)
        if git(
            tmp, "rev-parse", "FETCH_HEAD", "FETCH_HEAD^{tree}"
        ).decode().splitlines() != [COMMIT, TREE]:
            raise ValueError("wrong upstream")
        base = project(tmp, json.loads((HERE / "select.json").read_text()))
        if base != BASE:
            raise ValueError("wrong projection")
        tree = apply_overlay(tmp, info["recipe"])
        if tree != EXPECTED:
            raise ValueError("wrong final tree")
        dest.mkdir()
        for name in ("Cargo.toml", "Cargo.lock", "rust-toolchain.toml"):
            shutil.copyfile(HERE.parent / name, dest / name)
        for name in ("src", "tests"):
            shutil.copytree(HERE.parent / name, dest / name)
        crates = dest / "crates"
        crates.mkdir()
        git(
            tmp,
            "-c",
            "core.autocrlf=false",
            "checkout-index",
            "--all",
            "--prefix=" + crates.as_posix() + "/",
        )
        for name, digest in info["files"].items():
            if hashlib.sha256((crates / name).read_bytes()).hexdigest() != digest:
                raise ValueError(f"invalid restored source: {name}")
        print("Bifrost verified", tree, flush=True)


if __name__ == "__main__":
    main()
