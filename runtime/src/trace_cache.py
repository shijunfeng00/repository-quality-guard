"""Project-external storage for read-only native trace documents."""

from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
import tempfile

from .config import graph_cache_key, private_cache_directory, runtime_cache_root
from .worktree_content import git_worktree_paths

_CAPACITY = 256 * 1024 * 1024
_MAX_FILES = 512


def trace_identity(root: Path, snapshot: str, configuration: str) -> str:
    """Bind native source, runtime and auxiliary resolver inputs to one generation.

    Args:
        root: 源码仓库根目录。
        snapshot: 原生快照的内容摘要。
        configuration: 解析器配置身份。

    Returns:
        绑定快照、工具和辅助文件的缓存键。
    """
    digest = hashlib.sha256()
    options = sorted((k, v) for k, v in os.environ.items() if k.startswith("BIFROST_"))
    digest.update(
        json.dumps(
            [str(root), snapshot, configuration, graph_cache_key(), options]
        ).encode()
    )
    paths = (
        git_worktree_paths(root)[0]
        if (root / ".git").exists()
        else (p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())
    )
    for name in sorted(paths):
        path = root / name
        if path.suffix in {
            ".json",
            ".toml",
            ".xml",
            ".yaml",
            ".yml",
            ".lock",
            ".mod",
            ".gradle",
            ".kts",
        } or path.name in {".gitignore", ".ignore", "go.work", ".gitattributes"}:
            if path.is_file():
                digest.update(
                    os.fsencode(name)
                    + b"\0"
                    + hashlib.sha256(path.read_bytes()).digest()
                )
    return digest.hexdigest()


class TraceCache:
    """为单个查询代次暂存原生响应。
    只有会话结束时源码身份仍一致，才会发布暂存结果。
    """

    def __init__(self, root: Path, identity: str):
        """初始化独立于源码树的缓存目录。

        Args:
            root: 被查询的仓库根目录。
            identity: 绑定本次快照的代次键。

        Returns:
            无返回值。缓存不可用时仍可执行查询。
        """
        self.identity = identity
        self.pending = []
        self.pending_size = 0
        self.directory = None
        if runtime_cache_root().resolve().is_relative_to(root):
            return
        try:
            self.directory = private_cache_directory("graph-trace")
        except (OSError, RuntimeError):
            return

    def path(self, selector):
        """定位当前代次中的查询文件。

        Args:
            selector: 可序列化的请求参数。

        Returns:
            缓存目录中由请求摘要命名的路径。
        """
        key = json.dumps([self.identity, selector], sort_keys=True).encode()
        return self.directory / (hashlib.sha256(key).hexdigest() + ".json")

    def load(self, selector):
        """读取并验证限额内的缓存响应。

        Args:
            selector: 需要匹配的查询参数。

        Returns:
            校验通过的原生文档，未命中或损坏时返回 None。
        """
        if self.directory is None:
            return None
        path = self.path(selector)
        try:
            with path.open("rb") as stream:
                expected = stream.read(32)
                if os.fstat(stream.fileno()).st_size > _CAPACITY:
                    return None
                payload = stream.read()
            if expected == hashlib.sha256(path.name.encode() + payload).digest():
                return json.loads(payload)
        except (OSError, ValueError):
            return None
        return None

    def stage(self, selector, document):
        """Hold responses until the session verifies the final source identity.

        Args:
            selector: 查询参数。
            document: 已验证的原生响应。

        Returns:
            无返回值。仅在容量允许时暂存。
        """
        if self.directory is None:
            return
        path = self.path(selector)
        payload = json.dumps(
            document, ensure_ascii=False, separators=(",", ":")
        ).encode()
        if self.pending_size + len(payload) + 32 <= _CAPACITY:
            self.pending.append((path, payload))
            self.pending_size += len(payload) + 32

    def commit(self):
        """按请求发布暂存结果并回收超限文件。

        Returns:
            无返回值。单个文件写入失败时允许下次重新查询。
        """
        if not self.pending:
            return
        for path, payload in self.pending:
            self._write(path, payload)
        try:
            self.prune()
        except OSError as error:
            logging.getLogger(__name__).warning("Graph 缓存回收失败 %s", error)

    def _write(self, path, payload):
        """先写完整摘要和响应，再以原子替换发布缓存。

        Args:
            path: 最终缓存路径。
            payload: 原生 JSON 文档字节。

        Returns:
            无返回值。
        """
        try:
            pending = tempfile.NamedTemporaryFile(dir=self.directory, delete=False)
            try:
                with pending as stream:
                    stream.write(hashlib.sha256(path.name.encode() + payload).digest())
                    stream.write(payload)
                os.replace(pending.name, path)
            finally:
                Path(pending.name).unlink(missing_ok=True)
        except OSError:
            return

    def prune(self):
        """Bound total retained bytes and file count; concurrent eviction means a miss.

        Returns:
            无返回值。按修改时间优先保留最新文件。
        """
        entries = []
        for path in self.directory.glob("*.json"):
            try:
                info = path.stat()
            except FileNotFoundError:
                continue
            entries.append((info.st_mtime_ns, path, info.st_size))
        total = 0
        for index, (_, path, size) in enumerate(sorted(entries, reverse=True)):
            total += size
            if index >= _MAX_FILES or total > _CAPACITY:
                path.unlink(missing_ok=True)
