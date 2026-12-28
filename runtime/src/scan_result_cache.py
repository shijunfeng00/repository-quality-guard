"""Bounded, atomic storage for audited machine facts outside the source tree."""

from __future__ import annotations

import hashlib
import io
import json
import pickle
from pathlib import Path, PosixPath, WindowsPath

from . import model
from .analysis_snapshot import store_content_bytes
from .config import private_cache_directory, runtime_cache_root

_LIMIT = 32 * 1024 * 1024
_RECORD_TYPES = {
    (record.__module__, record.__name__): record
    for record in (
        model.ScanReport,
        model.QualityBaseline,
        model.InterfaceDiffReport,
        model.InterfaceChange,
        model.InterfaceSymbol,
        model.InterfaceParameter,
        model.Finding,
        PosixPath,
        WindowsPath,
    )
}


class _ScanRecords(pickle.Unpickler):
    """Decode the same value records as the scan worker, with fixed constructors."""

    def find_class(self, module: str, name: str) -> type:
        """Resolve a decoder record type from the fixed scan schema.

        The accepted types are the immutable names used by the scan records.

        Args:
            module: Module recorded by the decoder.
            name: Class name recorded by the decoder.

        Returns:
            The allowed record type, raising UnpicklingError for unknown names.
        """
        record = _RECORD_TYPES.get((module, name))
        if record is None:
            raise pickle.UnpicklingError(f"Unsupported scan record: {module}.{name}")
        return record


def scan_cache_slot(root: Path, scope: tuple[object, ...]) -> Path | None:
    """Locate the single mutable slot for this repository and audit scope.

    The slot lives in the private runtime cache, outside the target tree.

    Args:
        root: Resolved repository path for this audit.
        scope: Profile, baseline, and requested source selection.

    Returns:
        A cache slot path, or None if a private external slot is unavailable.
    """
    try:
        if runtime_cache_root().resolve().is_relative_to(root):
            return None
        name = hashlib.sha256(json.dumps((str(root), scope)).encode()).hexdigest()
        directory = private_cache_directory("audit-scan-v1")
        if directory.resolve().is_relative_to(root):
            return None
        return directory / f"{name}.bin"
    except (OSError, RuntimeError):
        return None


def read_scan_result(
    slot: Path, fingerprint: str, root: Path
) -> tuple[model.ScanReport, str] | None:
    """Read the current facts for a matching input fingerprint.

    A cache hit requires the expected input identity and an intact value record.

    Args:
        slot: Path to the private cache entry.
        fingerprint: Expected source and provider fingerprint for this scan.
        root: Resolved audit target used to validate the decoded report.

    Returns:
        The validated scan and baseline revision, or None for a cache miss.
    """
    try:
        if slot.is_symlink() or not slot.is_file():
            return None
        with slot.open("rb") as stream:
            if stream.read(64) != fingerprint.encode("ascii"):
                return None
            expected = stream.read(32)
            payload = stream.read(_LIMIT + 1)
        if len(payload) > _LIMIT or hashlib.sha256(payload).digest() != expected:
            return None
        report, revision = _ScanRecords(io.BytesIO(payload)).load()
        if (
            type(report) is model.ScanReport
            and report.root == root
            and type(report.interface_diff) is model.InterfaceDiffReport
            and type(revision) is str
        ):
            return report, revision
    except (
        OSError,
        EOFError,
        ValueError,
        AttributeError,
        TypeError,
        pickle.UnpicklingError,
    ):
        return None
    return None


def write_scan_result(
    slot: Path, fingerprint: str, report: model.ScanReport, revision: str
) -> None:
    """Replace this scope's machine facts after a successful stable scan.

    The bounded payload is published atomically for concurrent readers.

    Args:
        slot: Path to the private cache entry.
        fingerprint: Source and provider fingerprint of the completed scan.
        report: Validated machine scan and interface facts to store.
        revision: Baseline revision represented by the scan.

    Returns:
        None. The caller can continue if the optional cache write fails.
    """
    try:
        payload = pickle.dumps((report, revision), protocol=pickle.HIGHEST_PROTOCOL)
        if len(payload) <= _LIMIT:
            data = (
                fingerprint.encode("ascii") + hashlib.sha256(payload).digest() + payload
            )
            store_content_bytes(slot, data)
    except (OSError, pickle.PicklingError):
        return
