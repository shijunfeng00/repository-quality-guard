"""Keep provider inputs and query results scoped to a single Audit snapshot."""

from __future__ import annotations

import hashlib
import json
import tempfile
from collections import OrderedDict
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

from .analysis_snapshot import RepositoryAnalysisSnapshot


class AnalysisIncomplete(RuntimeError):
    """A provider stopped before producing a usable analysis result."""


@dataclass
class AuditImage:
    """One published view. The owning stack closes processes before cleanup.

    The owner keeps the directory and its query process alive until the last consumer returns.
    """

    root: Path
    origin: Path
    stack: ExitStack
    stamps: dict[Path, tuple[int, ...]]
    bytes_written: int
    scope: str
    auxiliary: bool = False
    session: tuple | None = None
    answers: OrderedDict = field(default_factory=OrderedDict)
    requests: int = 0
    hits: int = 0
    starts: int = 0

    def binding(self) -> str:
        """Pass the original cache owner separately from the source root.

        Returns:
            Serialized origin, view, scope and persistence selection for the child process.
        """
        return json.dumps(
            {
                "image": str(self.root),
                "origin": str(self.origin),
                "git": not self.auxiliary and (self.origin / ".git").exists(),
                "scope": self.scope,
            }
        )

    def check_generation(self) -> None:
        """A cached reply cannot hide an edit, deletion or namespace change.

        Returns:
            None on a matching generation. A changed stamp invalidates the whole view.
        """
        if any(_stamp(path) != expected for path, expected in self.stamps.items()):
            raise RuntimeError("source snapshot changed: discard the Graph image")


def _stamp(path: Path) -> tuple[int, ...]:
    """Identify a file or directory without following the final symlink."""
    info = path.lstat()
    return info.st_dev, info.st_ino, info.st_ctime_ns, info.st_size, info.st_mode


_AUDIT: ContextVar[tuple | None] = ContextVar("native_audit", default=None)
CURRENT_IMAGE: ContextVar[AuditImage | None] = ContextVar("native_image", default=None)


@contextmanager
def native_audit(origin: Path | None = None) -> Iterator[dict]:
    """Own lazy images and sessions across the production and test passes.

    Args:
        origin: Original repository owning the Store when analyzing an extracted revision.
    Yields:
        A registry of snapshots actually requested during this audit.
    """
    with ExitStack() as stack:
        images = {}
        token = _AUDIT.set((stack, images, origin))
        try:
            yield images
        finally:
            _AUDIT.reset(token)


def _publish(
    snapshot: RepositoryAnalysisSnapshot, stack: ExitStack, origin: Path
) -> AuditImage:
    """Publish one read-only directory from captured bytes and register cleanup with its owner."""
    directory = stack.enter_context(
        tempfile.TemporaryDirectory(prefix="rqg-native-image-")
    )
    root = Path(directory).resolve()
    sources = {
        **{path: unit.source for path, unit in snapshot.units.items()},
        **{path: unit.source for path, unit in snapshot.language_units.items()},
        **{path: unit.source for path, unit in snapshot.syntax_candidate_units.items()},
        **snapshot.script_project_configs,
        **snapshot.native_project_configs,
        **snapshot.audit_project_configs,
    }
    size = 0
    folders = {root}
    files = []
    for relative, source in sources.items():
        path = Path(relative)
        if path.is_absolute() or ".." in path.parts or ".git" in path.parts:
            raise ValueError(f"Invalid native image path: {relative}")
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        folders.update(root / parent for parent in path.parents)
        size += target.write_bytes(source.encode())
        target.chmod(0o400)
        files.append(target)
    for folder in folders:
        folder.chmod(0o500)
        stack.callback(folder.chmod, 0o700)
    stamps = {path: _stamp(path) for path in [*files, *folders]}
    scope = hashlib.sha256(
        json.dumps(
            [
                snapshot.selection_policy,
                sorted(
                    (name, item.role, item.sha256)
                    for name, item in snapshot.inputs.items()
                ),
            ],
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    return AuditImage(root, origin.resolve(strict=True), stack, stamps, size, scope)


@contextmanager
def auxiliary_image(parent: AuditImage) -> Iterator[None]:
    """Give each worker an independent pipe without sharing a projection lease.

    Args:
        parent: Frozen view whose bytes and stamps remain owned by the audit.
    Yields:
        An isolated worker context with a private session and no persistent lease.
    """
    with ExitStack() as stack:
        image = AuditImage(
            parent.root,
            parent.origin,
            stack,
            parent.stamps,
            0,
            parent.scope,
            auxiliary=True,
        )
        token = CURRENT_IMAGE.set(image)
        try:
            yield
        finally:
            CURRENT_IMAGE.reset(token)


@contextmanager
def native_query_root(snapshot: RepositoryAnalysisSnapshot) -> Iterator[Path]:
    """Expose captured bytes only, including INDEX and historical revisions.

    Args:
        snapshot: Source and configuration units captured in the same revision.
    Yields:
        A read-only directory kept alive through the current audit or the local request.
    """
    owner = _AUDIT.get()
    if owner is None:
        with native_audit(), native_query_root(snapshot) as root:
            yield root
        return
    stack, images, origin = owner
    key = id(snapshot)
    if key not in images:
        # Keep the object alive. A later snapshot cannot reuse its object ID.
        images[key] = (snapshot, _publish(snapshot, stack, origin or snapshot.root))
    image = images[key][1]
    token = CURRENT_IMAGE.set(image)
    try:
        yield image.root
    finally:
        CURRENT_IMAGE.reset(token)
