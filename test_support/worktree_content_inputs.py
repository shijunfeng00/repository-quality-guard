"""Actual Git worktree read counts and public audit path-removal contracts."""

import ast
import hashlib
import os
import sys
import time
from dataclasses import asdict
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from unittest.mock import patch

from runtime.src import cli, git_utils
from runtime.src.config import GuardConfig
from runtime.src.relation_graph import RepositoryRelationGraph
from test_support.native_schema_support import audit_workspace, prepare_git

_COUNT = 10_000
_CHANGED = ("units/f00017.py", "units/f08462.py")


def _init_git(root):
    prepare_git(root, "init", "-q")
    prepare_git(root, "config", "user.email", "worktree@example.invalid")
    prepare_git(root, "config", "user.name", "Worktree Fixture")
    prepare_git(root, "config", "core.fsmonitor", "false")
    prepare_git(root, "add", ".")
    prepare_git(root, "commit", "-qm", "worktree fixture")
    return prepare_git(root, "rev-parse", "HEAD")


def _observed_truth(snapshot):
    return {
        relative: (unit.source, ast.dump(unit.tree, include_attributes=True))
        for relative, unit in snapshot.units.items()
    }


def _removal_fixture(workspace):
    """Create the common Git baseline for each independent path-removal proof."""
    root = workspace / "project"
    root.mkdir()
    sources = {
        "disappears.py": "def broken() -> int:\n    return UNDEFINED_INPUT\n",
        "old.py": (
            'def selected() -> int:\n    """Return a fixture value."""\n    return 9\n'
        ),
        "exported.py": 'from old import selected\n\n__all__ = ["selected"]\n',
        "client.py": (
            "from exported import selected\n\ndef invoke() -> int:\n"
            '    """Return the reexported result."""\n    return selected()\n'
        ),
    }
    for relative, content in sources.items():
        (root / relative).write_text(content, encoding="utf-8")
    base = _init_git(root)
    return root, base, sources


def _edit_removed_paths(root, sources):
    """Remove and rename the original paths without changing the renamed bytes."""
    (root / "disappears.py").unlink()
    (root / "old.py").rename(root / "new.py")
    (root / "exported.py").write_text(
        sources["exported.py"].replace("from old", "from new"),
        encoding="utf-8",
    )
    time.sleep(0.06)


_REMOVAL_AUDITS = ContextVar("removal_audits")


def _removal_scan_args(root, base, *, staged=False):
    argv = [str(root), "--diff-base", base]
    if staged:
        argv.append("--staged")
    return (cli.build_parser().parse_args(argv),), {}


def removal_audit_inputs():
    """Yield the six real Audit calls over warm and independent cold namespaces."""
    with audit_workspace() as workspace:
        root, base, sources = _removal_fixture(workspace)
        state = {
            "source_sha256": hashlib.sha256(sources["old.py"].encode()).hexdigest()
        }
        token = _REMOVAL_AUDITS.set(state)
        try:
            yield _removal_scan_args(root, base)
            _edit_removed_paths(root, sources)
            yield _removal_scan_args(root, base)
            yield _removal_scan_args(root, base)
            prepare_git(root, "add", "-A")
            (root / "new.py").write_text("live = 100\n", encoding="utf-8")
            yield _removal_scan_args(root, base, staged=True)
            with patch.dict(
                os.environ,
                {"REPO_QUALITY_GUARD_CACHE_DIR": str(workspace / "cold-cache")},
            ):
                yield _removal_scan_args(root, base, staged=True)
            (root / "new.py").write_text(sources["old.py"], encoding="utf-8")
            # Compare the cold WORKTREE with the original index used by normal.
            prepare_git(root, "reset", "-q", base, "--", ".")
            with patch.dict(
                os.environ,
                {"REPO_QUALITY_GUARD_CACHE_DIR": str(workspace / "same-tree-cold")},
            ):
                yield _removal_scan_args(root, base)
        finally:
            _REMOVAL_AUDITS.reset(token)


def removal_audit_matches(phase, report):
    """Check original audit results and full cached-vs-cold report parity."""
    state = _REMOVAL_AUDITS.get()
    if phase == "initial":
        return any(row.path == "disappears.py" for row in report.findings)
    if phase in ("normal", "staged"):
        state[phase] = report.to_dict()
        if any(row.path in {"disappears.py", "old.py"} for row in report.findings):
            return False
        if phase == "staged":
            return (
                report.source_manifest["files"]["new.py"]["sha256"]
                == state["source_sha256"]
            )
        return True
    label = "staged" if phase == "cold_staged" else "normal"
    return report.to_dict() == state[label]


def removal_snapshot_inputs():
    """Measure the original worktree readset before and after the same edits."""
    with audit_workspace() as workspace:
        root, _, sources = _removal_fixture(workspace)
        yield ((root, GuardConfig()),)
        _edit_removed_paths(root, sources)
        with measure_readset(root, {}):
            yield ((root, GuardConfig()),)


def removal_snapshot_matches(snapshot):
    """Retain removal, import resolution and the exact reparsed-file count."""
    _, _, parsed, _ = _READSET_CONTEXT.get()
    graph = RepositoryRelationGraph(snapshot)
    return (
        snapshot.paths == ("client.py", "exported.py", "new.py")
        and asdict(snapshot.worktree_changes)
        == {
            "added": ("new.py",),
            "modified": ("exported.py",),
            "deleted": ("disappears.py", "old.py"),
        }
        and parsed == ["exported.py"]
        and sorted(
            node.path for node in graph.nodes.values() if node.name == "selected"
        )
        == ["new.py"]
        and graph.outgoing("module:exported.py", "IMPORTS") == ("module:new.py",)
        and graph.outgoing("module:client.py", "IMPORTS") == ("module:exported.py",)
    )


_FALLBACK_MEASUREMENT = ContextVar("fallback_measurement")


@contextmanager
def measure_fallback(root):
    opened, parsed = [], []
    real_open = os.open

    def observe_open(path, *args, **kwargs):
        if (
            isinstance(path, Path)
            and path.is_relative_to(root)
            and path.suffix == ".py"
        ):
            opened.append(path.relative_to(root).as_posix())
        return real_open(path, *args, **kwargs)

    def observe_calls(frame, event, value):
        if event == "call" and frame.f_code.co_filename == ast.__file__:
            if frame.f_code.co_name == "parse":
                parsed.append(frame.f_locals["filename"])

    token = _FALLBACK_MEASUREMENT.set((opened, parsed))
    before = sys.getprofile()
    with patch.object(os, "open", side_effect=observe_open):
        sys.setprofile(observe_calls)
        try:
            yield
        finally:
            sys.setprofile(before)
            _FALLBACK_MEASUREMENT.reset(token)


def fallback_measurement():
    opened, parsed = _FALLBACK_MEASUREMENT.get()
    return opened, parsed


def fallback_inputs():
    with audit_workspace() as workspace:
        root = workspace / "project"
        root.mkdir()
        (root / "nested").mkdir()
        (root / "different").mkdir()
        (root / "target.py").write_text("value = 1\n")
        (root / "link.py").symlink_to("target.py")
        (root / "nested" / "item.py").write_text("value = 1\n")
        (root / "different" / "item.py").write_text("value = 2\n")
        _init_git(root)
        time.sleep(0.06)
        with measure_fallback(root):
            yield ((root, GuardConfig()),)
        (root / "nested" / "item.py").unlink()
        (root / "nested").rmdir()
        (root / "nested").symlink_to("different", target_is_directory=True)
        with measure_fallback(root):
            yield ((root, GuardConfig()),)


_READSET_CONTEXT = ContextVar("readset_context")


@contextmanager
def measure_readset(root, state):
    opened, parsed, commands = [], [], []
    real_open = os.open

    def observe_open(path, *args, **kwargs):
        if (
            isinstance(path, Path)
            and path.is_relative_to(root)
            and path.suffix == ".py"
        ):
            opened.append(path.relative_to(root).as_posix())
        return real_open(path, *args, **kwargs)

    def observe_calls(frame, event, value):
        if event == "call" and frame.f_code.co_filename == ast.__file__:
            if frame.f_code.co_name == "parse":
                parsed.append(frame.f_locals["filename"])
        if (
            event == "return"
            and frame.f_code.co_filename == git_utils.__file__
            and frame.f_code.co_name == "run_readonly_git_bytes"
            and value is not None
        ):
            commands.append(list(frame.f_locals["command"]))

    token = _READSET_CONTEXT.set((state, opened, parsed, commands))
    before = sys.getprofile()
    with patch.object(os, "open", side_effect=observe_open):
        sys.setprofile(observe_calls)
        try:
            yield
        finally:
            sys.setprofile(before)
            _READSET_CONTEXT.reset(token)


def readset_inputs():
    with audit_workspace() as workspace:
        root = workspace / "project"
        (root / "units").mkdir(parents=True)
        sources = {}
        for index in range(_COUNT):
            relative = f"units/f{index:05}.py"
            source = f'IDENTIFIER = "old-{index:05}"\n'
            (root / relative).write_text(source, encoding="utf-8")
            sources[relative] = source
        _init_git(root)
        state = {"sources": sources}
        for _ in range(2):
            with measure_readset(root, state):
                yield ((root, GuardConfig()),)
        identities = {}
        for relative in _CHANGED:
            path = root / relative
            before = path.stat()
            sources[relative] = sources[relative].replace("old-", "new-")
            path.write_text(sources[relative], encoding="utf-8")
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
            after = path.stat()
            identities[relative] = {
                "inode_before": before.st_ino,
                "inode_after": after.st_ino,
                "mtime_before": before.st_mtime_ns,
                "mtime_after": after.st_mtime_ns,
                "size_before": before.st_size,
                "size_after": after.st_size,
                "ctime_before": before.st_ctime_ns,
                "ctime_after": after.st_ctime_ns,
            }
        state["identities"] = identities
        time.sleep(0.06)
        with measure_readset(root, state):
            yield ((root, GuardConfig()),)
        with patch.dict(
            os.environ, {"REPO_QUALITY_GUARD_CACHE_DIR": str(workspace / "cold-cache")}
        ):
            with measure_readset(root, state):
                yield ((root, GuardConfig()),)


def readset_matches(phase, snapshot):
    state, opened, parsed, commands = _READSET_CONTEXT.get()
    counts = {
        "cold_start": _COUNT,
        "unchanged": 0,
        "two_changes": 2,
        "cold_final": _COUNT,
    }
    count = counts[phase]
    if (
        len(opened) != count
        or len(parsed) != count
        or snapshot.worktree_reads.metadata_paths != _COUNT
        or snapshot.worktree_reads.fallback_files
        or [command[1] for command in commands] != ["--stage", "--others"]
    ):
        return False
    if phase == "two_changes":
        if (
            opened != list(_CHANGED)
            or parsed != list(_CHANGED)
            or snapshot.worktree_changes.deleted != ()
            or snapshot.worktree_changes.modified != _CHANGED
            or not all(
                row["inode_before"] == row["inode_after"]
                and row["mtime_before"] == row["mtime_after"]
                and row["size_before"] == row["size_after"]
                and row["ctime_before"] < row["ctime_after"]
                for row in state["identities"].values()
            )
        ):
            return False
        observed = _observed_truth(snapshot)
        truth = {
            path: (source, ast.dump(ast.parse(source), include_attributes=True))
            for path, source in state["sources"].items()
        }
        if observed != truth:
            return False
        if any(
            snapshot.inputs[path].sha256 != hashlib.sha256(source.encode()).hexdigest()
            for path, source in state["sources"].items()
        ):
            return False
        state["observed"] = observed
    elif phase == "cold_final":
        return _observed_truth(snapshot) == state["observed"]
    return True
