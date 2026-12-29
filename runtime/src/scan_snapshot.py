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
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from . import cli
from .config import (
    GuardConfig,
    graph_available,
    graph_runtime_identity,
    is_tool_generated_path,
    private_cache_directory,
)
from .evidence_lookup import graph_session, native_model_catalog_present, query_graph
from .git_utils import run_readonly_git_bytes
from .model import ScanReport
from .native_audit import AnalysisIncomplete
from .process_lifecycle import process_alive, process_identity, terminate_process_tree
from .release_identity_rules import git_release_tags, release_identity_policy_codes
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
        source_language(relative, config)
        or native_project_config(relative, config)
        or script_project_config(relative, config)
        or audit_project_config(relative)
        or unsupported_source_language(relative, config) in {"java", "rust"}
        or relative in _RELEVANT_EXACT
        or Path(relative).name in {"pyproject.toml", "ruff.toml", ".ruff.toml"}
        or Path(relative).name.lower() == "agents.md"
        or (auxiliary_text and status.target.st_size <= 2 * 1024 * 1024)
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


def _worktree_fingerprint(
    root: Path,
    profile: str,
    base_revision: str,
    staged: bool,
    focus_paths: tuple[str, ...],
    release_seal: str,
    config: GuardConfig,
    profile_directory: str | None = None,
) -> str:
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
    metadata = (
        str(root.resolve()),
        _git_commit(root, "HEAD"),
        _git_commit(root, base_revision),
        profile,
        "staged" if staged else "worktree",
        release_seal,
        sys.version,
        graph_runtime_identity(),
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


def _scan_timeout_seconds() -> float:
    """解析单轮扫描的时间预算。"""
    timeout = float(os.getenv("RQG_SCAN_TIMEOUT_SECONDS", "300"))
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("RQG_SCAN_TIMEOUT_SECONDS 必须为有限正数。")
    return timeout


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
            "updated_at": time.time(),
        }
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise RuntimeError(f"扫描 worker 状态文件损坏: {path}") from error
    required = {"state", "phase", "message", "pid", "updated_at"}
    if type(payload) is not dict or not required.issubset(payload):
        raise RuntimeError(f"扫描 worker 状态协议非法: {path}")
    if type(payload["pid"]) is not int or type(payload["updated_at"]) not in {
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
            heartbeat_age = max(0.0, time.time() - float(status["updated_at"]))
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
    timeout = _scan_timeout_seconds()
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
    # 原生不可用时保留源码规则及 UNKNOWN 覆盖，但缺少模型身份不能复用完整快照。
    if not target.git_enabled or args.mode != "normal" or not graph_available():
        report, revision = _run_worker(args, target)
        return target, report, report.interface_diff, revision, "BYPASS"

    # 固定本轮使用的 Git 比较基线。
    scan_args = copy.copy(args)
    if not scan_args.diff_base:
        comparison = cli.git_comparison_plan(target, scan_args)
        scan_args.diff_base = comparison.base_revision
    if not scan_args.diff_base:
        report, revision = _run_worker(args, target)
        return target, report, report.interface_diff, revision, "BYPASS"

    selection = cli.resolve_profile_reference(target.root, scan_args.profile)
    profile = selection.reference or selection.source
    focus_paths = tuple(
        sorted(
            str(path.resolve()) for path in (*target.focus_files, *target.focus_roots)
        )
    )
    release_seal = os.environ["REPO_QUALITY_GUARD_RELEASE_SEAL"]
    source_config, selected_profile = cli.api_catalog_context(target, scan_args.profile)
    fingerprint_inputs = (
        target.root,
        profile,
        scan_args.diff_base,
        scan_args.staged,
        focus_paths,
        release_seal,
        source_config,
        selected_profile.source if selected_profile is not None else None,
    )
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
    fingerprint = _worktree_fingerprint(*fingerprint_inputs)
    if slot is not None:
        cached = read_scan_result(slot, fingerprint, target.root)
        if cached is not None:
            current = _worktree_fingerprint(*fingerprint_inputs)
            if current == fingerprint:
                report, revision = cached
                return (
                    target,
                    report,
                    report.interface_diff,
                    revision,
                    f"HIT:{fingerprint[:12]}",
                )
            fingerprint = current

    if _worktree_fingerprint(*fingerprint_inputs) != fingerprint:
        raise RuntimeError("扫描开始前源码快照变化，请重新执行审计。")
    report, revision = _run_worker(scan_args, target)
    if _worktree_fingerprint(*fingerprint_inputs) != fingerprint:
        raise RuntimeError("扫描期间源码快照变化，拒绝发布过期结果，请重新执行审计。")
    if report.interface_diff is None:
        raise RuntimeError("完整扫描缺少 interface diff。")
    if slot is not None:
        write_scan_result(slot, fingerprint, report, revision)
    return target, report, report.interface_diff, revision, f"MISS:{fingerprint[:12]}"
