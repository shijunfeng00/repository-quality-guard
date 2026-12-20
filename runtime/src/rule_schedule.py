"""Bound CPU work to one isolated scan. Graph sessions stay with their owner."""

from __future__ import annotations

import multiprocessing
import os
import sys
from concurrent.futures import ProcessPoolExecutor
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar

from .process_lifecycle import install_parent_death_guard


class _ScanWorkers:
    """Share a lazily started pool between production and test modules."""

    def __init__(self, resources: ExitStack):
        """Attach newly requested workers to their owning scan.

        Args:
            resources: Exit stack closed when this scan completes.
        Returns:
            None. The executor is created lazily on the first eligible batch.
        """
        self.resources = resources
        self.pool = None

    def acquire(self, width: int) -> ProcessPoolExecutor:
        """Start interpreters without inheriting Graph pipes or reader locks.

        Args:
            width: CPU budget available for this scan.
        Returns:
            A shared executor joined by the scan owner.
        """
        if self.pool is None:
            self.pool = self.resources.enter_context(
                ProcessPoolExecutor(
                    max_workers=width,
                    mp_context=multiprocessing.get_context("spawn"),
                    initializer=install_parent_death_guard,
                )
            )
        return self.pool


_ACTIVE: ContextVar[_ScanWorkers | None] = ContextVar("scan_workers", default=None)


@contextmanager
def scan_workers():
    """Join workers on success or failure before publishing the report.

    Yields:
        Control to one scan while its process pool is available.
    """
    with ExitStack() as resources:
        token = _ACTIVE.set(_ScanWorkers(resources))
        try:
            yield
        finally:
            _ACTIVE.reset(token)


def module_pool(config, snapshot, files) -> ProcessPoolExecutor | None:
    """Select a bounded CPU budget only for substantial immutable Python batches.

    Args:
        config: Audit policy with an optional worker limit.
        snapshot: Immutable units used for the current scan.
        files: Selected relative paths.
    Returns:
        Scan-owned pool, or None for small, direct or single-worker scans.
    """
    owner = _ACTIVE.get()
    if owner is None or snapshot is None or len(files) < 16:
        return None
    if sys.version_info >= (3, 13):
        cpus = os.process_cpu_count()
    elif sys.platform == "linux":
        cpus = len(os.sched_getaffinity(0))
    else:
        cpus = os.cpu_count()
    width = min(cpus or 1, config.jobs or 32, len(files), 32)
    if (
        width < 2
        or sum(
            len(snapshot.units[path].source) for path in files if path in snapshot.units
        )
        < 262144
    ):
        return None
    return owner.acquire(width)
