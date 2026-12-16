"""Project-external storage for read-only native trace documents."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import tempfile

from .config import graph_cache_key, private_cache_directory, runtime_cache_root
from .worktree_content import git_worktree_paths

_CAPACITY = 256 * 1024 * 1024
_MAX_FILES = 512


def trace_identity(root: Path, snapshot: str, configuration: str) -> str:
    """Bind native source, runtime and auxiliary resolver inputs to one generation."""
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
    """Keep only fully published native responses. A miss always uses the provider."""

    def __init__(self, root: Path, identity: str):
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
        key = json.dumps([self.identity, selector], sort_keys=True).encode()
        return self.directory / (hashlib.sha256(key).hexdigest() + ".json")

    def load(self, selector):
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
        """Hold responses until the session verifies the final source identity."""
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
        if not self.pending:
            return
        for path, payload in self.pending:
            self._write(path, payload)
        try:
            self.prune()
        except OSError:
            pass

    def _write(self, path, payload):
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
        """Bound total retained bytes and file count; concurrent eviction means a miss."""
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
