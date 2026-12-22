#!/usr/bin/env python3
"""Build the RQG Graph CLI with pinned inputs and a protected Cargo cache.

A fresh checkout may resolve locked dependencies and build Store.
Use --require-store-cache to protect a restored release cache. Neither mode cleans caches,
changes Cargo.lock, or changes Bifrost sources. --dry-run never starts a build.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

EXPECTED_RUSTC = "rustc 1.99.1 (58cf8f9c3 2026-10-13)"
EXPECTED_CARGO = "cargo 1.99.1 (5f94df478 2026-08-27)"
EXPECTED_LOCK_SHA256 = "1efc05af6d57de550d66a174ce6f11605443622c164ea9e11f48ad17cfb91a5a"
EXPECTED_BIFROST_GITLINK = "01277c6b61357f2196e1dfd4a7e36c8c4c14fbf1"
BIFROST_OVERLAY_PATHS = frozenset({
    "bifrost-analysis/src/analyzer/languages.rs",
    "bifrost-analysis/src/analyzer/semantic/icfg.rs",
    "bifrost-analysis/src/analyzer/semantic/oracle/dispatch.rs",
    "bifrost-analysis/src/analyzer/semantic/workspace_oracle/dispatch.rs",
    "bifrost-analysis/src/analyzer/semantic/workspace_oracle/value_flow.rs",
    "bifrost-analysis/src/analyzer/tree_sitter_analyzer.rs",
    "bifrost-analysis/src/analyzer/usages/call_relations.rs",
    "bifrost-analysis/src/analyzer/usages/get_definition/mod.rs",
    "bifrost-core/src/analyzer/project.rs",
    "bifrost-cpp/src/declarations.rs",
    "bifrost-flow/src/flow_state.rs",
    "bifrost-flow/src/flow_state/completion.rs",
    "bifrost-flow/src/flow_state/deferred_tasks.rs",
    "bifrost-flow/src/semantic_summary.rs",
    "bifrost-js-ts-analysis/src/analyzer/js_ts/mod.rs",
    "bifrost-js-ts-analysis/src/analyzer/js_ts/semantic/control.rs",
    "bifrost-js-ts-analysis/src/analyzer/js_ts/semantic/mod.rs",
    "bifrost-js-ts/src/tsconfig.rs",
    "bifrost-js-ts/src/workspace_packages.rs",
    "bifrost-python-analysis/src/analyzer/python/default_arguments.rs",
    "bifrost-python-analysis/src/analyzer/python/default_arguments/escapes.rs",
    "bifrost-python-analysis/src/analyzer/python/external.rs",
    "bifrost-python-analysis/src/analyzer/python/external_authority.rs",
    "bifrost-python-analysis/src/analyzer/python/external_authority/native/stdlib.rs",
    "bifrost-python-analysis/src/analyzer/python/mod.rs",
    "bifrost-python-analysis/src/analyzer/python/native_request/definition_lookup.rs",
    "bifrost-python-analysis/src/analyzer/python/runtime_artifact.rs",
    "bifrost-python-analysis/src/analyzer/python/runtime_environment.rs",
    "bifrost-python-analysis/src/analyzer/python/selected_reverse.rs",
    "bifrost-python-analysis/src/analyzer/python/selected_reverse/written_calls.rs",
    "bifrost-python-analysis/src/analyzer/python/semantic.rs",
    "bifrost-python-analysis/src/analyzer/usages/get_definition/python.rs",
    "bifrost-python/src/regex.rs",
    "bifrost-rust-analysis/src/analyzer/rust/semantic.rs",
    "bifrost-semantic/src/analyzer/semantic/icfg.rs",
    "bifrost-semantic/src/analyzer/semantic/oracle/call.rs",
    "bifrost-semantic/src/analyzer/semantic/partial_flow/fixpoint.rs",
    "bifrost-store/src/analyzer/store/mod.rs",
    "bifrost-semantic/src/analyzer/semantic_model/catalog/mod.rs",
    "bifrost-store/src/analyzer/store/active_models.rs",
    "bifrost-store/src/analyzer/store/resolution.rs",
    "bifrost-store/src/analyzer/store/resolution_operation.rs",
    "bifrost-store/src/analyzer/store/resolution_operation/demand.rs",
    "bifrost-store/src/analyzer/store/resolution_operation/python_demand.rs",
    "bifrost-store/src/analyzer/store/resolution_operation/python_demand/lexical.rs",
    "bifrost-store/src/analyzer/store/resolution_operation/python_demand/module_registry.rs",
    "bifrost-store/src/analyzer/store/resolution_operation/python_models.rs",
    "bifrost-store/src/analyzer/store/resolution_operation/python_reverse.rs",
    "bifrost-store/src/analyzer/store/resolution_operation/services.rs",
})
DEFAULT_TARGET_DIR = str(Path.home() / ".cache" / "rqg" / "graph" / "target")
RELEASE_ENV = {
    "CARGO_PROFILE_RELEASE_OPT_LEVEL": "3",
    "CARGO_PROFILE_RELEASE_LTO": "fat",
    "CARGO_PROFILE_RELEASE_CODEGEN_UNITS": "1",
    "CARGO_TERM_COLOR": "never",
}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def fail(message: str, code: int = 2) -> int:
    print(f"BUILD-GUARD: {message}", file=sys.stderr, flush=True)
    return code


def git_output(root: Path, *arguments: str) -> str:
    environment = {
        key: value for key, value in os.environ.items() if not key.startswith("GIT_")
    }
    environment.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0")
    result = subprocess.run(
        ["git", "-C", str(root), *arguments],
        env=environment, text=True, capture_output=True, check=True,
    )
    return result.stdout.strip()


def verify_bifrost_tree(root: Path) -> dict[str, str]:
    """校验当前仓库中固定的 Bifrost 源树和逐文件来源清单。"""
    relative = "runtime/rqggraph/crates"
    inventory = root / "maintainer/development/BIFROST-OVERLAY.json"
    info = json.loads(inventory.read_text(encoding="utf-8"))
    if (info["base_commit"] != EXPECTED_BIFROST_GITLINK
            or info["source_tree"] != git_output(root, "rev-parse", "HEAD:" + relative)
            or set(info["files"]) != BIFROST_OVERLAY_PATHS):
        raise ValueError("Bifrost provenance does not match the pinned source tree")
    if (git_output(root, "diff", "--name-only", "HEAD", "--", relative)
            or git_output(root, "diff", "--cached", "--name-only", "HEAD", "--", relative)
            or git_output(root, "ls-files", "--others", "-z", "--", relative)):
        raise ValueError("Bifrost source tree has uncommitted changes")
    for name, digest in info["recipe"].items():
        source = root / relative / name
        if source.is_symlink() or sha256(source) != digest:
            raise ValueError(f"Bifrost source mismatch: {name}")
    return info["files"]


def verify_bifrost_overlay(bifrost: Path, manifest: Path | None) -> dict[str, str]:
    """只接受已审阅路径且与实际工作树差异完全一致的源码摘要。"""
    tracked = git_output(bifrost, "diff", "--name-only", "-z", "HEAD", "--")
    untracked = git_output(bifrost, "ls-files", "--others", "--exclude-standard", "-z")
    changed = {path for path in (tracked + untracked).split("\0") if path}
    if manifest is None:
        if changed:
            raise ValueError("Bifrost has changes; supply its verified overlay manifest.")
        return {}
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    if (
        not isinstance(payload, dict)
        or not {"schema", "base_commit", "files"} <= payload.keys()
        or set(payload) - {"schema", "base_commit", "files", "validation_status"}
        or payload["schema"] != "rqg-bifrost-overlay-v1"
        or payload["base_commit"] != EXPECTED_BIFROST_GITLINK
        or not isinstance(payload["files"], dict)
        or not payload["files"]
        or not payload["files"].keys() <= BIFROST_OVERLAY_PATHS
        or ("validation_status" in payload and payload["validation_status"] not in ("BUILT", "SOURCE_UNBUILT"))
    ):
        raise ValueError("Bifrost overlay must name the pinned base and only reviewed paths.")
    if changed != payload["files"].keys():
        raise ValueError(f"Bifrost changes do not match the overlay inventory: {sorted(changed)}")
    for relative, expected in payload["files"].items():
        path = bifrost / relative
        if (
            not isinstance(expected, str)
            or re.fullmatch(r"[0-9a-f]{64}", expected) is None
            or not path.is_file()
            or path.is_symlink()
            or not path.resolve().is_relative_to(bifrost.resolve())
            or sha256(path) != expected
        ):
            raise ValueError(f"Bifrost overlay SHA256 mismatch or invalid file: {relative}")
    return payload["files"]


def stop_build(process: subprocess.Popen[str]) -> None:
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--target-dir", default=os.environ.get("CARGO_TARGET_DIR", DEFAULT_TARGET_DIR),
        help="Cargo target directory, outside the checkout by default",
    )
    parser.add_argument(
        "--jobs", type=int,
        help="maximum concurrent Cargo jobs; otherwise honor CARGO_BUILD_JOBS (safe default: 1)",
    )
    parser.add_argument("--cargo", default="cargo")
    parser.add_argument("--rustc", default="rustc")
    parser.add_argument("--sdk", help="deprecated compatibility option; V4 SDK is no longer required or used")
    parser.add_argument(
        "--bifrost-overlay-manifest", type=Path,
        help="verified SHA256 manifest matching the reviewed Bifrost worktree changes",
    )
    store=parser.add_mutually_exclusive_group()
    store.add_argument("--require-store-cache",action="store_false",dest="allow_store_rebuild",help="require a warm Store and stop if it becomes dirty")
    parser.add_argument("--offline",action="store_true",help="use an existing Cargo registry cache only")
    store.add_argument(
        "--allow-store-rebuild", action="store_true",
        help="permit a missing cache and Store compilation; preserve all existing target contents",
    )
    parser.add_argument("--dry-run", action="store_true", help="validate inputs and print the build plan without compiling")
    parser.set_defaults(allow_store_rebuild=True)
    args = parser.parse_args()
    if args.jobs is not None and args.jobs < 1:
        parser.error("--jobs must be a positive integer")

    root = Path(__file__).resolve().parents[1]
    graph = root / "runtime" / "rqggraph"
    target_dir = Path(args.target_dir).expanduser().resolve()
    lock = graph / "Cargo.lock"
    if not lock.is_file() or sha256(lock) != EXPECTED_LOCK_SHA256:
        return fail("Cargo.lock differs from the pinned N07 lock; --allow-store-rebuild does not relax input checks.")
    if target_dir.exists() and not target_dir.is_dir():
        return fail(f"Cargo target path is not a directory: {target_dir}")
    if not target_dir.is_dir() and not args.allow_store_rebuild:
        return fail(
            f"validated Release target cache is unavailable: {target_dir}. "
            "Use the existing build-host cache, or pass --allow-store-rebuild for an authorized local rebuild."
        )

    executables: dict[str, str] = {}
    for name, requested, expected in (
        ("rustc", args.rustc, EXPECTED_RUSTC),
        ("cargo", args.cargo, EXPECTED_CARGO),
    ):
        executable = shutil.which(requested)
        if executable is None:
            return fail(f"{name} executable is unavailable: {requested}")
        # Keep rustup shim names intact; resolving symlinks would turn them into rustup.
        executables[name] = os.path.abspath(executable)
        version = subprocess.run(
            [executables[name], "--version"], cwd=graph, text=True, capture_output=True,
        )
        if version.returncode or version.stdout.strip() != expected:
            return fail(f"wrong {name}; expected '{expected}', got '{version.stdout.strip()}'")

    try:
        overlay = verify_bifrost_tree(root)
        if args.bifrost_overlay_manifest is not None:
            inventory = root / "maintainer/development/BIFROST-OVERLAY.json"
            if sha256(args.bifrost_overlay_manifest) != sha256(inventory):
                return fail("Bifrost source inventory differs from the committed manifest.")
        rqg_head = git_output(root, "rev-parse", "HEAD")
        rqg_tree = git_output(root, "rev-parse", "HEAD^{tree}")
        rqg_dirty = bool(git_output(root, "status", "--porcelain=v1", "--untracked-files=no"))
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        return fail(f"cannot verify Git source identity: {error}")

    release_dir = target_dir / "release"
    if os.environ.get("CARGO_BUILD_TARGET"):
        release_dir = target_dir / os.environ["CARGO_BUILD_TARGET"] / "release"
    has_store_cache = (
        any((release_dir / "deps").glob("libbrokk_bifrost_store-*.rlib"))
        and any((release_dir / ".fingerprint").glob("brokk-bifrost-store-*"))
    )
    if not has_store_cache and not args.allow_store_rebuild:
        return fail(
            f"Release Store artifacts and fingerprints are missing under {release_dir}. "
            "An existing empty directory is not a restored cache; an authorized rebuild requires --allow-store-rebuild."
        )

    environment = os.environ.copy()
    environment.update(RELEASE_ENV)
    environment.setdefault("CARGO_BUILD_JOBS", "1")
    environment["RUSTC"] = executables["rustc"]
    environment["CARGO_TARGET_DIR"] = str(target_dir)
    command = [
        executables["cargo"], "build",
        "--manifest-path", str(graph / "Cargo.toml"),
        "--release", "--features", "flow", "--locked",
        "--bin", "rqg-graph",
        "--target-dir", str(target_dir),
        "--timings", "-vv",
    ]
    if args.offline:
        command.append("--offline")
    if args.jobs is not None:
        command.extend(["--jobs", str(args.jobs)])
    recorded_keys = set(RELEASE_ENV) | {
        "CARGO_BUILD_JOBS",
        "RUSTC", "CARGO_TARGET_DIR", "CARGO_BUILD_TARGET", "CARGO_INCREMENTAL",
        "RUSTFLAGS", "CARGO_ENCODED_RUSTFLAGS", "RUSTC_WRAPPER", "RUSTC_WORKSPACE_WRAPPER",
        "CC", "CXX", "CFLAGS", "CXXFLAGS", "LDFLAGS",
    }
    print("RQG-SOURCE:", rqg_head, "tree", rqg_tree, "tracked-dirty", rqg_dirty, flush=True)
    print("BIFROST-RECIPE:", git_output(root, "rev-parse", "HEAD:runtime/rqggraph/crates"), "HEAD/index match", flush=True)
    print("BIFROST-OVERLAY:", json.dumps(overlay, sort_keys=True), flush=True)
    if args.bifrost_overlay_manifest is not None:
        print("BIFROST-OVERLAY-MANIFEST-SHA256:", sha256(args.bifrost_overlay_manifest), flush=True)
    print("CARGO-LOCK-SHA256:", EXPECTED_LOCK_SHA256, flush=True)
    print("TOOLCHAIN:", EXPECTED_RUSTC, ";", EXPECTED_CARGO, flush=True)
    print("BUILD-COMMAND:", json.dumps(command), flush=True)
    print("BUILD-ENV:", json.dumps({key: environment[key] for key in sorted(recorded_keys) if key in environment}), flush=True)
    print("BUILD-CACHE:", target_dir, "Store artifacts present:", has_store_cache, flush=True)
    if args.sdk:
        print("SDK-COMPAT: --sdk is ignored; identity comes from the pinned Git checkout and lockfile.", flush=True)
    print(
        "POLICY:",
        "authorized Store rebuild; preserve existing cache" if args.allow_store_rebuild
        else "stop Cargo if brokk-bifrost-store compiles; preserve existing cache",
        flush=True,
    )
    if args.dry_run:
        print("PREFLIGHT: PASS; no build started and no target directory created", flush=True)
        return 0

    with tempfile.TemporaryDirectory(prefix="rqg-build-") as directory:
        stage = Path(directory) / "graph"
        prepare = [sys.executable, str(graph / "crates/restore.py"), str(stage)]
        if args.offline:
            local = os.environ.get("RQG_BIFROST_GIT")
            if not local:
                return fail("--offline requires RQG_BIFROST_GIT pointing to a local Git repository with the pinned commit.")
            prepare.append(local)
        subprocess.run(prepare, check=True)
        command[command.index("--manifest-path") + 1] = str(stage / "Cargo.toml")
        print("STAGED-BUILD:", json.dumps(command), flush=True)
        return run_build(command, stage, environment, args, release_dir)


def run_build(command, graph, environment, args, release_dir):
    """运行已验证的临时工程并保留外部 Cargo 目标目录。"""
    process = subprocess.Popen(
        command, cwd=graph, env=environment, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, bufsize=1, start_new_session=True,
    )
    assert process.stdout is not None
    store_compile = re.compile(r"^\s*Compiling brokk-bifrost-store(?:\s|$)")
    store_fresh = re.compile(r"^\s*Fresh brokk-bifrost-store(?:\s|$)")
    store_result = "not reported"
    try:
        for line in process.stdout:
            sys.stdout.write(line)
            sys.stdout.flush()
            if store_fresh.search(line):
                store_result = "Fresh"
            if store_compile.search(line):
                store_result = "Compiling"
                if args.allow_store_rebuild:
                    continue
                print(
                    "BUILD-GUARD: Cargo marked Bifrost Store dirty. "
                    "Stopping its process group; preserve the cache and investigate fingerprints. "
                    "Store may already have started when Cargo emitted this message.",
                    file=sys.stderr, flush=True,
                )
                stop_build(process)
                return 42
        return_code = process.wait()
    except KeyboardInterrupt:
        stop_build(process)
        return 130

    if return_code:
        return fail(f"Cargo exited with {return_code}; no cache was cleaned.", return_code)
    binary = release_dir / "rqg-graph"
    if not binary.is_file():
        return fail(f"Cargo succeeded but expected binary is missing: {binary}", 43)
    print("BUILD-RESULT: PASS", flush=True)
    print("STORE-RESULT:", store_result, flush=True)
    print("BINARY:", binary, flush=True)
    print("BINARY-SHA256:", sha256(binary), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
