"""使用强指纹复用同输入的 Audit 机器事实，或启动独立扫描。"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import pickle
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from itertools import islice
from pathlib import Path
from typing import Any

from . import cli
from .analysis_snapshot import directory_inputs
from .bootstrap_settings import analysis_provider_overrides, node_parser_environment
from .config import (
    GuardConfig,
    get_graph_cli_executable,
    graph_available,
    graph_runtime_identity,
    is_tool_generated_path,
    private_cache_directory,
    runtime_cache_root,
)
from .cpp_build_contract import compilation_database_candidates
from .evidence_lookup import graph_session, native_model_catalog_present, query_graph
from .git_utils import run_readonly_git_bytes
from .model import ScanReport
from .native_audit import AnalysisIncomplete
from .process_lifecycle import process_alive, process_identity, terminate_process_tree
from .release_identity_rules import git_release_tags, release_identity_policy_codes
from .report_schema import REPORT_FILENAME
from .ruff_runner import RuffRunner
from .scan_result_cache import read_scan_result, scan_cache_slot, write_scan_result
from .source_inputs import (
    audit_project_config,
    gitlink_source_inputs,
    native_project_config,
    script_project_config,
    source_language,
    unsupported_source_language,
)
from .worktree_content import WorktreeReader, WorktreeStat, git_worktree_paths

_RELEVANT_EXACT = {
    "README.md",
    "README_zh.md",
    "pyproject.toml",
}


def _git_commit(root: Path, revision: str) -> str:
    """解析 commit-ish 为不可变提交 ID。"""
    result = run_readonly_git_bytes(
        root, ("rev-parse", "--verify", f"{revision}^{{commit}}")
    )
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"无效 Git 基线 {revision!r}: {detail or '无法解析为提交'}")
    return result.stdout.decode("ascii").strip()


def _relevant_worktree_paths(root: Path, paths: tuple[str, ...]) -> tuple[str, ...]:
    """Include Git paths and private Profile test trees observed by source rules."""
    relevant = {path for path in paths if not is_tool_generated_path(path)}
    # QG241–245 consume private Profile test trees. Those trees are intentionally
    # Git-ignored, but their files and directory topology affect real Findings.
    # Include their complete non-generated shape so additions, edits, renames and
    # removals cannot reuse a report produced from an earlier private overlay.
    profiles_root = root / "profiles"
    ignored_test_outputs = {
        "__pycache__",
        ".ruff_cache",
        ".pytest_cache",
        ".mypy_cache",
        ".cache",
        ".qg-work",
    }
    if profiles_root.is_dir():
        for profile_root in sorted(profiles_root.iterdir(), key=lambda path: path.name):
            tests_root = profile_root / "tests"
            if not tests_root.is_dir():
                continue
            for current_root, directories, filenames in os.walk(
                tests_root, followlinks=False
            ):
                directories[:] = sorted(
                    name for name in directories if name not in ignored_test_outputs
                )
                current = Path(current_root)
                relevant.add(current.relative_to(root).as_posix())
                relevant.update(
                    (current / filename).relative_to(root).as_posix()
                    for filename in filenames
                )
                relevant.update(
                    (current / name).relative_to(root).as_posix()
                    for name in directories
                )
    return tuple(sorted(relevant))


def _content_for_fingerprint(
    relative: str, status: WorktreeStat, config: GuardConfig, auxiliary_text: bool
) -> bool:
    """Select audit source, configuration and policy text for content identity."""
    return bool(
        (auxiliary_text and status.target.st_size <= 2 * 1024 * 1024)
        or source_language(relative, config)
        or native_project_config(relative, config)
        or script_project_config(relative, config)
        or audit_project_config(relative)
        or unsupported_source_language(relative, config) in {"java", "rust"}
        or relative in _RELEVANT_EXACT
        or Path(relative).name in {"pyproject.toml", "ruff.toml", ".ruff.toml"}
        or Path(relative).name.lower() == "agents.md"
    )


def _profile_fingerprint_inputs(
    hasher: Any, config: GuardConfig, profile_directory: str | None
) -> None:
    """Bind cache identity to the effective policy and external Profile assets.

    A Profile can live outside the target Git repository. Its declaration,
    extension code, and auxiliary files can alter Findings without changing
    the target HEAD or any target worktree file. Include their exact contents,
    not just the Profile's name, and reject unreadable sources rather than
    returning a stale cached report.

    Args:
        hasher: Active SHA-256 digest for the scan's input contract.
        config: Effective, already validated Profile and scanner settings.
        profile_directory: Selected authoring directory, not its selection-source label.

    Returns:
        None; adds deterministic policy and source bytes to the digest.
    """
    hasher.update(b"EFFECTIVE-CONFIG\0")
    hasher.update(
        json.dumps(asdict(config), sort_keys=True, ensure_ascii=False).encode("utf-8")
    )
    hasher.update(b"\0")
    if not profile_directory:
        return
    directory = Path(profile_directory).resolve()
    if not directory.is_dir():
        raise FileNotFoundError(f"Profile source directory disappeared: {directory}")
    for path in sorted(directory.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(directory).as_posix()
        if any(
            part in {".git", "__pycache__"}
            for part in path.relative_to(directory).parts
        ):
            continue
        hasher.update(b"PROFILE-FILE\0")
        hasher.update(relative.encode("utf-8", errors="surrogateescape"))
        hasher.update(b"\0")
        with path.open("rb") as source:
            while block := source.read(128 * 1024):
                hasher.update(block)
        hasher.update(b"\0")


def _native_model_fingerprint(root: Path) -> str:
    """从实时 Graph 复核模型上下文，失败时不读取旧审计缓存。

    精确 Task 所需 runtime environments 由原生 packs owner 从 packs.json
    激活；默认 catalog 也可能提供 GenericModel 静态事实。原生元数据已确认
    catalog 不存在时直接采用空模型身份。此函数不读取审计缓存、
    不自行遍历 catalog，不把制品路径或 mtime 当成模型身份。
    """
    try:
        if not native_model_catalog_present(root):
            # 使用既有空 publication 身份；每次指纹边界重新读取原生输入。
            return "no-active-semantic-models"
        with graph_session(root, timeout_seconds=30):
            result = query_graph(root, "declarations", language="python")
    except (OSError, RuntimeError, ValueError) as error:
        raise RuntimeError(
            f"无法重新验证原生模型上下文，拒绝复用审计缓存：{error}"
        ) from error
    if result.query_failed:
        raise RuntimeError(
            "原生模型上下文查询失败，拒绝复用审计缓存："
            f"status={result.status}, "
            f"termination={result.provider_run.get('termination')}, "
            f"query_termination={result.coverage.get('query_termination')}"
        )
    # query_graph 已校验字段传输格式；值由原生 active-set/runtime publication
    # 计算。合法 GenericModel 或无模型的答复不能借此取得 Task 证明。
    return (
        result.provider_run.get("semantic_model_sha256") or "no-active-semantic-models"
    )


def _tool_digest(executable: str) -> str:
    """Reuse a verified SHA-256 without storing a second copy of a tool.

    Args:
        executable: Resolved executable name or path selected by this process.
    Returns:
        Content identity. On untrusted mounts the reader streams all bytes.
    """
    selected = shutil.which(executable)
    if selected is None:
        raise FileNotFoundError(executable)
    path = Path(selected).resolve(strict=True)
    try:
        with WorktreeReader(path.parent, shared_reads=True) as reader:
            status = reader.inspect(path.name)
            if not status or not status.regular:
                raise FileNotFoundError(path)
            return reader.read(path.name, status, retain_body=False)[0]
    except sqlite3.Error:
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()


def _parser_digest(digest: Any) -> None:
    """Bind installed parser assets outside the target to a directory scan.

    Args:
        digest: Mutable request digest to extend with actual parser inputs.
    Returns:
        None. Missing or mutable external dependencies prevent reuse.
    """
    from tree_sitter_language_pack import cache_dir

    modules = node_parser_environment()["RQG_NODE_MODULES"]
    for base in (Path(modules), Path(cache_dir())):
        root = base.resolve(strict=True)
        with WorktreeReader(root, shared_reads=True) as reader:
            for path in sorted(root.rglob("*")):
                if path.is_symlink():
                    raise ValueError("Unverified parser link")
                if not path.is_file():
                    continue
                name = path.relative_to(root).as_posix()
                status = reader.inspect(name)
                if status is None or not status.regular:
                    raise FileNotFoundError(path)
                value, _ = reader.read(name, status, retain_body=False)
                digest.update(os.fsencode(name) + b"\0" + value.encode("ascii"))


def _current_input_digest(root: Path, config: GuardConfig) -> str | None:
    """Bind the inputs that a Git index alone cannot describe for CURRENT.

    Args:
        root: Full repository root with no focus filter.
        config: Effective generic directory policy.
    Returns:
        Digest of the actual directory inventory, provider inputs and file bytes.
        A missing dependency proof leaves the audit on its independent scan path.
    """
    # The native loader also sees ignored build/ directories. A compiler or
    # external header dependency is not certified by a source inventory.
    if compilation_database_candidates(root):
        return None
    boundaries, candidates = directory_inputs(root, config)
    files = {
        path.relative_to(root).as_posix()
        for path in candidates
        if path.is_file() and path != root / REPORT_FILENAME
    }
    ruff = RuffRunner(
        root, runtime_cache_root(), os.environ, config.exclude
    ).directory_inputs()
    if ruff is None:
        return None
    # Git-owned release text, private tests and directory-only sources can differ.
    owned, _ = git_worktree_paths(root)
    tracked = tuple(sorted(set(owned).union(_relevant_worktree_paths(root, ()))))
    digest = hashlib.sha256(
        json.dumps(
            (
                sorted((name, item.role) for name, item in boundaries.items()),
                sorted(files),
                tracked,
                ruff,
            )
        ).encode()
    )
    _parser_digest(digest)
    selected = set(ruff[1]).union(ruff[2])
    with WorktreeReader(root, shared_reads=True) as reader:
        for name in sorted(files.union(tracked, selected)):
            status = reader.inspect(name)
            if status is None:
                digest.update(b"missing")
            elif status.directory:
                digest.update(b"directory")
            elif not status.regular or status.fallback == "symlink":
                return None
            elif name in selected or _content_for_fingerprint(
                name, status, config, True
            ):
                content, _ = reader.read(name, status, retain_body=False)
                digest.update(content.encode("ascii"))
            else:
                digest.update(b"not-read")
            digest.update(b"\0")
    return digest.hexdigest()


def _stable_tools() -> tuple[tuple[Path, tuple[str, tuple[int, ...]]], ...] | None:
    """Capture trusted executable identities before overlapping a cold scan with hashing.

    Returns:
        Both resolved paths and live file identities, or None when the filesystem
        cannot certify a stable observation. No identity here is a cache key.
    """
    tools = []
    try:
        for name in (get_graph_cli_executable(), "node"):
            executable = shutil.which(name)
            if not executable:
                return None
            path = Path(executable).resolve(strict=True)
            status = WorktreeReader(path.parent).stable_file_identity(path.name)
            if status is None:
                return None
            tools.append((path, status))
    except (OSError, RuntimeError):
        return None
    return tuple(tools)


def _bind_tools(inputs: str, graph: str, node: str) -> str:
    """Bind the full directory proof and both actual executable content hashes.

    Args:
        inputs: Snapshot digest including release, tool configuration and sources.
        graph: Verified SHA-256 of the native provider.
        node: Verified SHA-256 of the JavaScript runtime.

    Returns:
        Final cache key, built only from the three complete digests.
    """
    return hashlib.sha256((inputs + graph + node).encode("ascii")).hexdigest()


def _worktree_fingerprint(
    root: Path,
    profile: str,
    base_revision: str | None,
    staged: bool,
    focus_paths: tuple[str, ...],
    release_seal: str,
    config: GuardConfig,
    profile_directory: str | None = None,
    reuse: bool = True,
    *,
    directory_only: bool = False,
) -> str | None:
    """计算 release、Git、Profile 和工作树输入的强 SHA-256。"""
    hasher = hashlib.sha256()
    # Provider configuration can change independently of source and the executable.
    provider_environment = sorted(
        (name, value)
        for name, value in os.environ.items()
        if name.startswith(("RQG_", "BIFROST_", "NODE_", "CMAKE_"))
        or name
        in {
            "PATH",
            "HOME",
            "JAVA_HOME",
            "PYTHONPATH",
            "CC",
            "CXX",
            "CPATH",
            "C_INCLUDE_PATH",
            "CPLUS_INCLUDE_PATH",
        }
    )
    hasher.update(
        json.dumps(provider_environment).encode("utf-8", errors="surrogateescape")
    )
    hasher.update(b"\0")
    provider_identity = "CURRENT:tools-bound-separately"
    if base_revision is not None:
        provider_identity = (
            _tool_digest(get_graph_cli_executable())
            if reuse
            else graph_runtime_identity()
        )
    metadata = (
        str(root.resolve()),
        _git_commit(root, "HEAD") if base_revision else "DIRECTORY",
        _git_commit(root, base_revision) if base_revision else "CURRENT:ignore-diff",
        profile,
        "staged" if staged else "worktree",
        release_seal,
        sys.version,
        provider_identity,
        _native_model_fingerprint(root),
        *focus_paths,
    )
    for value in metadata:
        hasher.update(value.encode("utf-8"))
        hasher.update(b"\0")
    _profile_fingerprint_inputs(hasher, config, profile_directory)
    # QG205 reads matching Git tags as external semantic input. Tag refs can
    # change without moving HEAD or editing any tracked/untracked file.
    # Reuse the detector's own canonical tag selection, not a parallel parser.
    if "QG205" in release_identity_policy_codes(config):
        for tag in git_release_tags(root):
            hasher.update(b"GIT-TAG\0")
            hasher.update(tag.encode("utf-8", errors="surrogateescape"))
            hasher.update(b"\0")
    if base_revision is None:
        current = _current_input_digest(root, config)
        if current is None:
            return None
        hasher.update(current.encode("ascii"))
        if directory_only:
            return hasher.hexdigest()
        return _bind_tools(
            hasher.hexdigest(),
            _tool_digest(get_graph_cli_executable()),
            _tool_digest("node"),
        )
    paths, records = git_worktree_paths(root)
    if staged:
        hasher.update(records)
    else:
        for path, item in sorted(
            gitlink_source_inputs(root, config, records=records).items()
        ):
            hasher.update(b"GITLINK\0")
            hasher.update(path.encode("utf-8", errors="surrogateescape"))
            hasher.update(b"\0")
            hasher.update(item.git_object.encode("ascii"))
            hasher.update(b"\0")
    # Staged audits may also consume Profile/test assets from the live tree.
    # Continue binding these and other previously covered paths to the report.
    auxiliary_text = bool(
        config.project_name or "QG205" in release_identity_policy_codes(config)
    )
    with WorktreeReader(root, shared_reads=True) as reader:
        for relative in _relevant_worktree_paths(root, paths):
            hasher.update(relative.encode("utf-8", errors="surrogateescape"))
            hasher.update(b"\0")
            status = reader.inspect(relative)
            if status is None or not status.regular:
                hasher.update(
                    b"<DIRECTORY>\0"
                    if status is not None and status.directory
                    else b"<MISSING>\0"
                )
                continue
            hasher.update(str(status.target.st_size).encode("ascii"))
            hasher.update(b"\0")
            if _content_for_fingerprint(relative, status, config, auxiliary_text):
                digest, _ = reader.read(relative, status)
                hasher.update(digest.encode("ascii"))
            else:
                hasher.update(b"<CONTENT-NOT-SCANNED>")
            hasher.update(b"\0")
    return hasher.hexdigest()


def _cleanup_stale_worker_dirs(worker_dir: Path) -> None:
    """仅回收所属请求进程已退出的 IPC 目录，保留尚未被父进程读取的结果。"""
    now = time.time()
    identity = process_identity(os.getpid())
    namespace = (
        hashlib.sha256(identity[0].encode("ascii")).hexdigest()
        if identity is not None
        else "unknown"
    )
    for candidate in worker_dir.glob("scan-*"):
        if not candidate.is_dir():
            continue
        owner = candidate.name.split("-", 4)
        if len(owner) == 5 and owner[2].isdigit() and owner[3].isdigit():
            # 同一个共享缓存可被多个 PID namespace 使用；无法观察的 owner
            # 不能被当前 namespace 中恰好同号的进程替代。
            if owner[1] != namespace:
                continue
            if identity is None:
                continue
            pid = int(owner[2])
            if process_alive(pid):
                current = process_identity(pid)
                if (
                    current is None
                    or current[0] != identity[0]
                    or current[1] == int(owner[3])
                ):
                    continue
        else:
            # 旧目录没有请求 owner。已有状态不能证明父进程已经读完；仅回收
            # 超过启动宽限期且从未发布状态的遗留目录。
            if (candidate / "status.json").is_file():
                continue
            try:
                age_seconds = max(0.0, now - candidate.stat().st_mtime)
            except FileNotFoundError:
                continue
            if age_seconds < 60.0:
                continue
        try:
            shutil.rmtree(candidate)
        except FileNotFoundError:
            sys.stderr.write("[QG] stale scan worker 目录已被并发清理。\n")
            sys.stderr.flush()


def _run_worker(args: Any, target: cli.AuditTarget) -> tuple[ScanReport, str]:
    """在短生命周期子进程执行原始 scan_target，并返回完整报告与实际 revision。"""
    worker_dir = private_cache_directory("scan-worker")
    _cleanup_stale_worker_dirs(worker_dir)
    identity = process_identity(os.getpid())
    namespace = (
        hashlib.sha256(identity[0].encode("ascii")).hexdigest()
        if identity is not None
        else "unknown"
    )
    started = identity[1] if identity is not None else 0
    # 目录创建时即携带 owner，避免 owner 文件尚未写入的发布窗口。
    # TemporaryDirectory 仍由父请求持有，直到结果读取和 worker 清理全部结束。
    prefix = f"scan-{namespace}-{os.getpid()}-{started}-"
    with tempfile.TemporaryDirectory(prefix=prefix, dir=worker_dir) as temporary:
        return _run_worker_in_dir(args, target, Path(temporary))


def _worker_status(path: Path) -> dict[str, Any]:
    """Read one atomic worker envelope; an absent initial status is STARTING."""
    if not path.is_file():
        return {
            "state": "STARTING",
            "phase": "starting",
            "message": "尚未写入状态",
            "pid": 0,
            "heartbeat_monotonic": time.monotonic(),
        }
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise RuntimeError(f"扫描 worker 状态文件损坏: {path}") from error
    required = {"state", "phase", "message", "pid", "heartbeat_monotonic"}
    if type(payload) is not dict or not required.issubset(payload):
        raise RuntimeError(f"扫描 worker 状态协议非法: {path}")
    if type(payload["pid"]) is not int or type(payload["heartbeat_monotonic"]) not in {
        int,
        float,
    }:
        raise RuntimeError(f"扫描 worker 状态字段类型非法: {path}")
    return payload


def _worker_command(
    args: Any, target: cli.AuditTarget, output: Path, status_path: Path
) -> list[str]:
    """Carry the resolved focus, baseline and Profile into the isolated scanner.

    Args:
        args: Parsed audit options.
        target: Resolved target and focus scope.
        output: Private result path.
        status_path: Private worker status path.

    Returns:
        Complete command for the short-lived worker.
    """
    # Preserve the user's focus scope across the worker boundary.  Passing only
    # ``target.root`` widens positional single-file and Git-subdirectory audits
    # back to the whole repository/directory inside the worker.
    worker_path = target.focus_roots[0] if len(target.focus_roots) == 1 else target.root
    worker_files = args.files
    if not worker_files and target.focus_files:
        worker_files = ",".join(str(path) for path in sorted(target.focus_files))
    command = [
        sys.executable,
        "-m",
        "runtime.src.scan_worker",
        "--path",
        str(worker_path),
        "--output",
        str(output),
        "--status",
        str(status_path),
        "--parent-pid",
        str(os.getpid()),
    ]
    selection = cli.resolve_profile_reference(target.root, args.profile)
    command.extend(["--resolved-profile-source", selection.source])
    command.extend(["--resolved-profile-name", selection.name])
    if selection.reference:
        reference = Path(selection.reference).expanduser()
        # The worker executes from the sealed Skill root, not the caller's
        # working directory. Freeze an explicit relative directory before spawn.
        authoritative = (
            str(reference.resolve()) if reference.is_dir() else selection.reference
        )
        command.extend(["--resolved-profile-reference", authoritative])
    if args.diff_base:
        command.extend(["--diff-base", args.diff_base])
    if args.staged:
        command.append("--staged")
    if args.mode != "normal":
        command.extend(["--mode", args.mode])
    if worker_files:
        command.extend(["--files", worker_files])
    return command


def _wait_for_worker(
    process: subprocess.Popen[bytes],
    status_path: Path,
    started: float,
    timeout: float,
) -> None:
    """Monitor worker startup, diagnostic timeout, and heartbeat freshness.

    Args:
        process: Active isolated scan worker.
        status_path: Atomic worker status envelope path.
        started: Monotonic worker start time.
        timeout: Maximum worker wall time.

    Returns:
        None after the worker exits normally.
    """
    last_progress = started
    while process.poll() is None:
        now = time.monotonic()
        if not status_path.is_file() and now - started >= 20:
            raise RuntimeError(
                "扫描 worker 启动超过 20 秒仍未发布状态；正在终止子进程树。"
            )
        if now - started >= timeout:
            status = _worker_status(status_path)
            raise AnalysisIncomplete(
                f"扫描超时 {timeout:g}s，phase={status['phase']}；"
                "审计未完成，不得当作通过。"
            )
        if now - last_progress >= 15:
            status = _worker_status(status_path)
            # The worker and parent share the system monotonic clock.
            # A wall-clock adjustment must neither mask nor invent a stall.
            heartbeat_age = time.monotonic() - float(status["heartbeat_monotonic"])
            if not math.isfinite(heartbeat_age) or heartbeat_age < 0:
                raise RuntimeError("扫描 worker 心跳时间无效。")
            if heartbeat_age > 20:
                raise RuntimeError(
                    f"扫描 worker 心跳失联 {heartbeat_age:.1f}s，"
                    f"phase={status['phase']}；正在终止子进程树。"
                )
            sys.stderr.write(
                f"[QG] scan heartbeat pid={process.pid} "
                f"phase={status['phase']} elapsed={now - started:.1f}s\n"
            )
            sys.stderr.flush()
            last_progress = now
        time.sleep(0.2)


def _run_worker_in_dir(
    args: Any, target: cli.AuditTarget, temporary: Path
) -> tuple[ScanReport, str]:
    """Run and monitor one scan worker with a private, disposable IPC directory."""
    output = temporary / "result.pkl"
    status_path = temporary / "status.json"
    log_path = temporary / "worker.log"
    command = _worker_command(args, target, output, status_path)
    environment = os.environ.copy()
    skill_root = str(Path(__file__).resolve().parents[2])
    # worker 只需要 Guard 自身源码；覆盖继承的 PYTHONPATH，避免外部模块污染扫描运行时。
    environment["PYTHONPATH"] = skill_root
    timeout = float(os.getenv("RQG_SCAN_TIMEOUT_SECONDS", "300"))
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("RQG_SCAN_TIMEOUT_SECONDS 必须为有限正数。")
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    started = time.monotonic()
    with log_path.open("wb") as log:
        process = subprocess.Popen(
            command,
            cwd=skill_root,
            env=environment,
            stdout=log,
            stderr=log,
            start_new_session=os.name != "nt",
            creationflags=flags,
        )
        sys.stderr.write(f"[QG] scan worker started pid={process.pid}\n")
        sys.stderr.flush()
        previous_handler = None
        if threading.current_thread() is threading.main_thread():
            previous_handler = signal.getsignal(signal.SIGTERM)
            signal.signal(signal.SIGTERM, signal.default_int_handler)
        try:
            _wait_for_worker(process, status_path, started, timeout)
            status = _worker_status(status_path)
            if (
                process.returncode != 0
                or status["state"] != "SUCCEEDED"
                or not output.is_file()
            ):
                tail = log_path.read_text(encoding="utf-8", errors="replace")[-4000:]
                error_type = (
                    AnalysisIncomplete
                    if status.get("error_type") == AnalysisIncomplete.__name__
                    else RuntimeError
                )
                raise error_type(
                    f"完整扫描 worker 失败，退出码 {process.returncode}，"
                    f"phase={status['phase']}，"
                    f"error={status['message']}。\n{tail}"
                )
            with output.open("rb") as stream:
                report, revision = pickle.load(stream)
            with log_path.open(encoding="utf-8", errors="replace") as diagnostics:
                warnings = (
                    line for line in diagnostics if line.startswith("[QG] WARNING ")
                )
                sys.stderr.writelines(islice(warnings, 8))
                if next(warnings, None) is not None:
                    sys.stderr.write("[QG] 另有扫描警告，已限制本轮输出。\n")
            sys.stderr.write(
                f"[QG] scan worker completed pid={process.pid} elapsed={time.monotonic() - started:.1f}s "
                f"phases={json.dumps(status['phase_seconds'], ensure_ascii=False)}\n"
            )
            sys.stderr.flush()
        except KeyboardInterrupt as error:
            raise AnalysisIncomplete("审计被中断；扫描子进程树已清理。") from error
        finally:
            if previous_handler is not None:
                signal.signal(signal.SIGTERM, previous_handler)
            terminate_process_tree(process)
    if report.interface_diff is None:
        raise RuntimeError("完整扫描 worker 缺少 interface diff，拒绝使用不完整扫描。")
    return report, revision


def scan_target_cached(
    args: Any, *, reuse: bool = True
) -> tuple[cli.AuditTarget, ScanReport, cli.InterfaceDiffReport, str, str]:
    """
    读取同输入的机器事实，或执行独立扫描并复核输入。

    Args:
        args: 已由保留扫描内核 parser 解析的参数命名空间。
        reuse: Audit 允许复用机器扫描，Verify 保持重新扫描。

    Returns:
        审计目标、完整 ScanReport、InterfaceDiffReport、实际 baseline revision 和本轮执行状态。
    """
    target = cli.resolve_target(args)

    def independent():
        """使用当前请求和已解析的目标启动一次独立扫描。

        Returns:
            审计目标、扫描结果、接口差异、基线版本和 BYPASS 状态。

        Raises:
            RuntimeError: 扫描失败或未能提供完整的接口差异。
        """
        report, revision = _run_worker(args, target)
        return target, report, report.interface_diff, revision, "BYPASS"

    # 原生不可用时保留源码规则及 UNKNOWN 覆盖，但缺少模型身份不能复用完整快照。
    compiler_entry, node_options = analysis_provider_overrides()
    current = (
        reuse
        and args.mode == "ignore-diff"
        and not args.staged
        and not args.diff_base
        and not target.focus_files
        and not target.focus_roots
        and not args.profile
        and not node_options
        and not compiler_entry
    )
    if (
        not target.git_enabled
        or (args.mode != "normal" and not current)
        or not graph_available()
    ):
        return independent()

    scan_args = copy.copy(args)
    if current:
        if (
            not (target.root / ".git").exists()
            or (target.root / "CMakeLists.txt").is_file()
        ):
            return independent()
        scan_args.diff_base = None
    elif not scan_args.diff_base:
        comparison = cli.git_comparison_plan(target, scan_args)
        scan_args.diff_base = comparison.base_revision
        if not scan_args.diff_base:
            return independent()

    selection = cli.resolve_profile_reference(target.root, scan_args.profile)
    profile = selection.reference or selection.source
    focus_paths = tuple(
        sorted(
            str(path.resolve()) for path in (*target.focus_files, *target.focus_roots)
        )
    )
    release_seal = os.environ["REPO_QUALITY_GUARD_RELEASE_SEAL"]
    source_config, selected_profile = cli.api_catalog_context(target, scan_args.profile)
    if current:
        provider = Path(get_graph_cli_executable())
        if selected_profile is not None or not provider.is_absolute():
            return independent()
        # An interpreter wrapper can select a different provider without a
        # change to the wrapper bytes. It cannot certify a native result.
        try:
            with provider.open("rb") as stream:
                if stream.read(2) == b"#!":
                    return independent()
        except OSError:
            return independent()
    fingerprint_inputs = (
        target.root,
        profile,
        scan_args.diff_base,
        scan_args.staged,
        focus_paths,
        release_seal,
        source_config,
        selected_profile.source if selected_profile is not None else None,
        reuse,
    )

    def fingerprint_now(*, directory_only: bool = False):
        """在当前校验边界重新读取文件、策略和分析工具的身份。

        Args:
            directory_only: 冷扫描单独并行读取工具摘要时，只返回目录侧的证明。

        Returns:
            能验证全部输入时返回快照摘要。目录模式缺少必要证据时返回
            None，由调用方放弃复用，或拒绝发布扫描期间已发生变化的结果。

        Raises:
            RuntimeError: 差分模式下无法确认所需的基线或分析工具身份。
        """
        try:
            return _worktree_fingerprint(
                *fingerprint_inputs, directory_only=directory_only
            )
        except (
            OSError,
            RuntimeError,
            ValueError,
            ImportError,
            sqlite3.Error,
            subprocess.TimeoutExpired,
        ):
            if not current:
                raise
            return None

    slot = (
        scan_cache_slot(
            target.root,
            (
                profile,
                scan_args.diff_base,
                scan_args.staged,
                focus_paths,
                selection.source,
            ),
        )
        if reuse
        else None
    )
    if current and slot is None:
        return independent()
    # With an empty slot we must scan. On a trusted filesystem only, bind
    # the tool paths before starting either reader and recheck both afterwards.
    # The partial directory digest is never used for a cache read or write.
    tools = (
        _stable_tools() if current and slot is not None and not slot.exists() else None
    )
    if tools:
        with ThreadPoolExecutor(max_workers=2) as executor:
            graph, node = (
                executor.submit(_tool_digest, str(path)) for path, _ in tools
            )
            inputs = fingerprint_now(directory_only=True)
            if inputs is None:
                return independent()
            report, revision = _run_worker(scan_args, target)
            fingerprint = _bind_tools(inputs, graph.result(), node.result())
        if _stable_tools() != tools:
            raise RuntimeError("扫描期间分析工具发生变化，拒绝发布过期结果。")
    else:
        fingerprint = fingerprint_now()
        if fingerprint is None:
            return independent()
        if slot is not None:
            cached = read_scan_result(slot, fingerprint, target.root)
            if cached is not None:
                confirmed = fingerprint_now()
                if confirmed == fingerprint:
                    report, revision = cached
                    return (
                        target,
                        report,
                        report.interface_diff,
                        revision,
                        f"HIT:{fingerprint[:12]}",
                    )
                if confirmed is None:
                    return independent()
                fingerprint = confirmed

        if not current and fingerprint_now() != fingerprint:
            raise RuntimeError("扫描开始前源码快照变化，请重新执行审计。")
        report, revision = _run_worker(scan_args, target)
    if fingerprint_now() != fingerprint:
        raise RuntimeError("扫描期间源码快照变化，拒绝发布过期结果，请重新执行审计。")
    if report.interface_diff is None:
        raise RuntimeError("完整扫描缺少 interface diff。")
    if slot is not None:
        write_scan_result(slot, fingerprint, report, revision)
    return target, report, report.interface_diff, revision, f"MISS:{fingerprint[:12]}"
