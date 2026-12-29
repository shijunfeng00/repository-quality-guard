"""Own live worktree bytes and their reusable filesystem identities."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from .config import private_cache_directory
from .git_utils import run_readonly_git_bytes

# ext4 may stamp updates using the kernel's coarse realtime clock. A previous
# observation made in the same clock tick cannot certify a subsequent read.
_CTIME_SETTLE_NS = 50_000_000


def git_worktree_paths(root: Path) -> tuple[tuple[str, ...], bytes]:
    """Enumerate the Git index and eligible untracked paths without hashing source.

    Args:
        root: Git worktree whose metadata supplies the candidate paths.

    Returns:
        Sorted relative paths plus the original stage records for Gitlink identity.
    """
    staged = run_readonly_git_bytes(root, ("ls-files", "--stage", "-z"))
    others = run_readonly_git_bytes(
        root, ("ls-files", "--others", "--exclude-standard", "-z")
    )
    for listed in (staged, others):
        if listed.returncode != 0:
            detail = listed.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(detail or "无法列出 Git 工作树文件")
    paths = {
        row.split(b"\t", 1)[1].decode("utf-8", errors="surrogateescape")
        for row in staged.stdout.split(b"\0")
        if row
    }
    paths.update(
        row.decode("utf-8", errors="surrogateescape")
        for row in others.stdout.split(b"\0")
        if row
    )
    return tuple(sorted(paths)), staged.stdout


def _identity(status: os.stat_result) -> tuple[int, ...]:
    """Capture the complete file metadata used by the worktree change detector."""
    return (
        status.st_dev,
        status.st_ino,
        status.st_mode,
        status.st_size,
        status.st_mtime_ns,
        status.st_ctime_ns,
    )


def _mounts() -> tuple[str, dict[Path, tuple[str, str]]]:
    """Read Linux mount identities. Other filesystems take the full-read path."""
    if sys.platform != "linux":
        return "", {}
    try:
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        lines = (
            Path("/proc/self/mountinfo")
            .read_text(encoding="utf-8", errors="surrogateescape")
            .splitlines()
        )
    except OSError:
        return "", {}
    mounts = {}
    for line in lines:
        mount, filesystem = line.split(" - ", 1)
        fields = mount.split()
        target = re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), fields[4])
        mounts[Path(target)] = (filesystem.split()[0], fields[0])
    return boot, mounts


@dataclass(frozen=True, slots=True)
class WorktreeStat:
    """Describe the selected path and the file reached when following it.
    The fallback reason records why metadata alone is insufficient for reuse.
    """

    link: os.stat_result
    target: os.stat_result
    fallback: str

    @property
    def regular(self) -> bool:
        """Return whether the resolved input is a regular source file."""
        return stat.S_ISREG(self.target.st_mode)

    @property
    def directory(self) -> bool:
        """Return whether the resolved input is a directory."""
        return stat.S_ISDIR(self.target.st_mode)


@dataclass(slots=True)
class WorktreeReadStats:
    """Record actual worktree reads separately from cache and metadata accesses.
    Fallback counts attribute conservative source reads to their causes.
    """

    metadata_paths: int = 0
    content_files: int = 0
    content_bytes: int = 0
    cached_content_files: int = 0
    cached_content_bytes: int = 0
    reused_digests: int = 0
    fallback_files: Counter[str] = field(default_factory=Counter)


@dataclass(frozen=True, slots=True)
class WorktreeChanges:
    """Describe input changes since the last capture of the same selection.
    Additions, modifications and deletions carry repository-relative paths.
    """

    added: tuple[str, ...]
    modified: tuple[str, ...]
    deleted: tuple[str, ...]


class WorktreeReader:
    """Read changed bytes and reuse verified bytes across processes on Linux ext4.

    The database is derived state. It binds each cached raw digest to a boot,
    mount and complete lstat identity. Git still owns path enumeration and the
    immutable INDEX/commit captures. Neither a clean index nor matching mtime
    can substitute for a live file's identity.
    """

    def __init__(self, root: Path, *, shared_reads: bool = False):
        """初始化工作树读取器及其跨进程共享的内容数据库。

        Args:
            root: 需要读取的 Git 工作树根目录。
            shared_reads: 仅查询独立文件时延迟申请写锁，清单更新保持串行。

        Raises:
            FileNotFoundError: 根目录不存在时抛出。
        """
        self.root = root.resolve(strict=True)
        self._shared_reads = shared_reads
        self.stats = WorktreeReadStats()
        self._boot, self._mounts = _mounts()
        self._directories: dict[Path, tuple[str, str]] = {}
        self._device = self.root.stat().st_dev
        identifier = hashlib.sha256(os.fsencode(self.root)).hexdigest()
        self._database = private_cache_directory("worktree-content-v1") / (
            identifier + ".sqlite3"
        )
        self._connection: sqlite3.Connection

    def __enter__(self) -> WorktreeReader:
        """打开内容库。共享读取逐条校验身份，首次补写缓存时才开启写事务。

        Returns:
            当前读取器，可用于检查路径并读取经身份验证的文件内容。

        Raises:
            sqlite3.Error: 数据库初始化或事务开始失败时抛出。
        """
        connection = sqlite3.connect(
            self._database, timeout=300, isolation_level="IMMEDIATE"
        )
        try:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS blobs (
                    digest TEXT PRIMARY KEY, content BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS paths (
                    path BLOB PRIMARY KEY, identity TEXT NOT NULL,
                    digest TEXT NOT NULL, sampled_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS manifests (
                    scope TEXT PRIMARY KEY, entries TEXT NOT NULL
                );
                """
            )
            if not self._shared_reads:
                connection.execute("BEGIN IMMEDIATE")
        except BaseException:
            connection.close()
            raise
        self._connection = connection
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        """按上下文执行结果提交或回滚，并关闭数据库连接。
        Args:
            exc_type: 上下文中异常的类型；正常退出时为 None。
            exc_value: 上下文中异常实例；正常退出时为 None。
            traceback: 异常回溯对象；正常退出时为 None。
        """
        try:
            if exc_type is None:
                self._connection.commit()
            else:
                self._connection.rollback()
        finally:
            self._connection.close()

    def _directory_trust(self, parent: Path) -> tuple[str, str]:
        """Resolve the parent directory's mount and symlink trust once per capture."""
        if parent in self._directories:
            return self._directories[parent]
        if parent == self.root:
            kind, mount_id = next(
                (
                    self._mounts[p]
                    for p in (parent, *parent.parents)
                    if p in self._mounts
                ),
                ("", ""),
            )
            trust = (
                (f"{self._boot}:{mount_id}", "")
                if self._boot and kind == "ext4"
                else ("", "filesystem_ctime_unverified")
            )
        else:
            trust = self._directory_trust(parent.parent)
            if parent.is_symlink():
                trust = "", "symlink_ancestor"
            elif parent in self._mounts:
                trust = "", "nested_mount"
        self._directories[parent] = trust
        return trust

    def inspect(self, relative: str) -> WorktreeStat | None:
        """Observe the path and its target without reading file contents.

        Args:
            relative: Repository-relative source path to inspect.

        Returns:
            Current path metadata and fallback cause, or None if it disappeared.
        """
        self.stats.metadata_paths += 1
        path = self.root / relative
        try:
            link = path.lstat()
            is_link = stat.S_ISLNK(link.st_mode)
            target = path.stat() if is_link else link
        except (FileNotFoundError, NotADirectoryError):
            return None
        _, reason = self._directory_trust(path.parent)
        if is_link:
            reason = "symlink"
        elif target.st_dev != self._device:
            reason = "different_filesystem"
        elif not target.st_ino or not target.st_ctime_ns:
            reason = "filesystem_identity_unavailable"
        return WorktreeStat(link, target, reason)

    def stable_file_identity(self, relative: str) -> tuple[str, tuple[int, ...]] | None:
        """Capture the trusted identity needed to overlap a read with independent work.

        Args:
            relative: Regular input relative to the reader root.

        Returns:
            Mount, boot and precise file identity. An unsettled or untrusted input
            must be read synchronously before starting dependent work.
        """
        status = self.inspect(relative)
        if (
            status is None
            or not status.regular
            or status.fallback
            or status.target.st_ctime_ns + _CTIME_SETTLE_NS > time.time_ns()
        ):
            return None
        trust, _ = self._directory_trust((self.root / relative).parent)
        return trust, _identity(status.target)

    def read(
        self,
        relative: str,
        status: WorktreeStat,
        *,
        include_body: bool = False,
        retain_body: bool = True,
    ) -> tuple[str, bytes | None]:
        """Read file bytes only when its captured identity cannot be reused.

        Args:
            relative: Repository-relative selected source path.
            status: Current lstat and target stat used to validate the read.
            include_body: Whether the caller needs the source bytes with the digest.
            retain_body: Save reusable file bodies. Set false for digest-only
                inputs such as a native executable, which can exceed SQLite limits.

        Returns:
            The raw SHA-256 and the requested source body.
        """
        path = self.root / relative
        if not status.regular:
            raise ValueError(f"工作树源输入不是常规文件: {path}")
        trust, _ = self._directory_trust(path.parent)
        identity = json.dumps((trust, *_identity(status.link)))
        now = time.time_ns()
        path_key = os.fsencode(relative)
        if not status.fallback:
            row = self._connection.execute(
                "SELECT digest, sampled_at FROM paths WHERE path=? AND identity=?",
                (path_key, identity),
            ).fetchone()
            if row is not None:
                digest, sampled_at = row
                if status.target.st_ctime_ns + _CTIME_SETTLE_NS <= sampled_at <= now:
                    body = self._cached_body(digest) if include_body else None
                    if body is not None or not include_body:
                        self.stats.reused_digests += 1
                        return digest, body
        else:
            self.stats.fallback_files[status.fallback] += 1

        with os.fdopen(
            os.open(path, os.O_RDONLY | (os.O_NONBLOCK if os.name != "nt" else 0)), "rb"
        ) as stream:
            if _identity(os.fstat(stream.fileno())) != _identity(status.target):
                raise RuntimeError(f"读取前工作树输入发生变化: {relative}")
            if retain_body or include_body:
                content = stream.read()
                digest = hashlib.sha256(content).hexdigest()
            else:
                content = None
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            if _identity(os.fstat(stream.fileno())) != _identity(status.target):
                raise RuntimeError(f"读取期间工作树输入发生变化: {relative}")
        if _identity(path.lstat()) != _identity(status.link):
            raise RuntimeError(f"读取期间工作树路径发生变化: {relative}")
        self.stats.content_files += 1
        self.stats.content_bytes += status.target.st_size
        if not status.fallback:
            if retain_body:
                self._connection.execute(
                    "INSERT OR IGNORE INTO blobs(digest, content) VALUES (?, ?)",
                    (digest, content),
                )
            self._connection.execute(
                "INSERT OR REPLACE INTO paths(path, identity, digest, sampled_at) "
                "VALUES (?, ?, ?, ?)",
                (path_key, identity, digest, now),
            )
        return digest, content if include_body else None

    def _cached_body(self, digest: str) -> bytes | None:
        """Read and verify a cached body before supplying it to analysis."""
        row = self._connection.execute(
            "SELECT content FROM blobs WHERE digest=?", (digest,)
        ).fetchone()
        if row is None:
            return None
        content = row[0]
        self.stats.cached_content_files += 1
        self.stats.cached_content_bytes += len(content)
        if hashlib.sha256(content).hexdigest() != digest:
            self._connection.execute("DELETE FROM blobs WHERE digest=?", (digest,))
            return None
        return content

    def update_manifest(self, scope: str, entries: dict[str, str]) -> WorktreeChanges:
        """Commit the current path identities and calculate their actual delta.

        Args:
            scope: Stable selector name for this manifest.
            entries: Current path-to-content identities owned by the selector.

        Returns:
            Added, changed and removed relative paths in deterministic order.
        """
        if self._shared_reads:
            raise RuntimeError("工作树清单更新需要独占捕获事务")
        row = self._connection.execute(
            "SELECT entries FROM manifests WHERE scope=?", (scope,)
        ).fetchone()
        before = {} if row is None else json.loads(row[0])
        after_paths = entries.keys()
        before_paths = before.keys()
        changes = WorktreeChanges(
            added=tuple(sorted(after_paths - before_paths)),
            modified=tuple(
                sorted(
                    path
                    for path in after_paths & before_paths
                    if before[path] != entries[path]
                )
            ),
            deleted=tuple(sorted(before_paths - after_paths)),
        )
        if changes.added or changes.modified or changes.deleted:
            self._connection.execute(
                "INSERT OR REPLACE INTO manifests(scope, entries) VALUES (?, ?)",
                (scope, json.dumps(entries, sort_keys=True)),
            )
        return changes
