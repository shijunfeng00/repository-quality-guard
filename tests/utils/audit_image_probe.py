"""Git fixtures and lifecycle checks for real audit image requests."""

from contextvars import ContextVar
from pathlib import Path
import os
import subprocess
import tempfile

from runtime.src.analysis_snapshot import (
    index_analysis_snapshot,
    revision_analysis_snapshot,
    worktree_analysis_snapshot,
)
from runtime.src.config import GuardConfig
from runtime.src.evidence_lookup import graph_session
from runtime.src.native_audit import CURRENT_IMAGE, native_audit, native_query_root
from runtime.src.scanner import RepositoryScanner

_SCAN_IMAGES = ContextVar("audit_image_test_scanner_images", default=None)


def _git(folder, *args):
    """Run Git against the isolated fixture repository."""
    subprocess.run(
        [
            "git",
            "-C",
            folder,
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.org",
            *args,
        ],
        check=True,
    )


def _write_import(caller, name):
    """Write one distinct import and call into the test repository."""
    caller.write_text(f"from {name} import {name}\n{name}()\n")


def image_query_inputs():
    """Keep each frozen Git view and its session open across measured operations."""
    for mode in ("base", "index", "worktree"):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            _git(folder, "init", "-q")
            for name in ("a", "b", "c"):
                (root / f"{name}.py").write_text(f"def {name}(): return 1\n")
            caller = root / "caller.py"
            _write_import(caller, "a")
            _git(folder, "add", ".")
            _git(folder, "commit", "-qm", "base")
            _write_import(caller, "b")
            _git(folder, "add", ".")
            _write_import(caller, "c")
            config = GuardConfig()
            if mode == "base":
                snapshot = revision_analysis_snapshot(root, "HEAD", config)
            elif mode == "index":
                snapshot = index_analysis_snapshot(root, config)
            else:
                snapshot = worktree_analysis_snapshot(root, config)
            _write_import(caller, "d")
            yield from _frozen_queries(snapshot, caller, root)


def _frozen_queries(snapshot, caller, root):
    """Schedule cached and uncached native queries before releasing each audit."""
    options = {"file": "caller.py", "language": "python"}
    for attempt in range(2):
        with native_audit(root) as images:
            assert not images, "provider must be lazy"
            with native_query_root(snapshot) as view, graph_session(view, 30):
                image = CURRENT_IMAGE.get()
                pid = image.session[1].pid
                yield (view, ("imports",), options)
                assert image.origin == root, "Graph store lost its original repository"
            with native_query_root(snapshot) as again, graph_session(again, 30):
                yield (again, ("imports",), options)
                yield (again, ("declarations",), {"language": "python"})
                assert pid == image.session[1].pid, "Graph child was replaced"
                if attempt:
                    path = view / "caller.py"
                    before = path.stat()
                    path.chmod(0o600)
                    path.write_bytes(caller.read_bytes())
                    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
                    path.chmod(0o400)
                    for file in ("caller.py", "a.py"):
                        yield (view, ("imports",), {**options, "file": file})
        assert not view.exists(), "native audit image leaked"
        assert image.session[1].poll() is not None, "native Graph process leaked"


def image_lifetime_inputs():
    """Check resource release after each measured query, including cancellation."""
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        subprocess.run(["git", "init", "-q", folder], check=True)
        (root / "x.py").write_text("value = 1\n")
        snapshot = worktree_analysis_snapshot(root, GuardConfig())
        with native_audit() as images:
            assert not images, "unexpected eager session"
        for failure in (RuntimeError, KeyboardInterrupt):
            try:
                with (
                    native_audit(),
                    native_query_root(snapshot) as view,
                    graph_session(view, 30),
                ):
                    process = CURRENT_IMAGE.get().session[1]
                    yield ((view, "declarations"), {})
                    raise failure("cancel")
            except failure as error:
                if str(error) != "cancel":
                    raise
            assert process.poll() is not None, "cancelled Graph process leaked"
            assert not view.exists(), "cancelled audit image leaked"


def scanner_session_inputs():
    """Schedule independent reference scans, then the two scans in one audit."""
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        subprocess.run(["git", "init", "-q", folder], check=True)
        config = GuardConfig(jobs=1)
        for mode in ("none", "prod", "both"):
            (root / "logic.py").write_text(
                "x = 0\n"
                if mode == "none"
                else "def read(flag):\n    alias = flag\n    return bool(alias)\n"
            )
            if mode == "both":
                (root / "tests").mkdir()
                (root / "tests/test_logic.py").write_text(
                    "def example(value):\n    data = value\n    return bool(data)\n"
                )
            snapshot = worktree_analysis_snapshot(root, config)
            configs = [
                config.with_overrides(include_tests=flag) for flag in (False, True)
            ]
            for option in configs:
                yield ((RepositoryScanner(root, option, snapshot),), {})
            with native_audit(root) as images:
                token = _SCAN_IMAGES.set(images)
                try:
                    for option in configs:
                        yield ((RepositoryScanner(root, option, snapshot),), {})
                finally:
                    _SCAN_IMAGES.reset(token)


def scanner_image_metrics():
    """Read process, request, and hit counts from the active scanner audit."""
    images = _SCAN_IMAGES.get()
    assert images is not None, "scanner audit is not active"
    return [(image.starts, image.requests, image.hits) for _, image in images.values()]
