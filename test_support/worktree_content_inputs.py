"""Actual Git worktree read counts and public audit path-removal contracts."""

import ast
import hashlib
import json
import os
import sys
import time
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

from runtime.src import cli, git_utils
from runtime.src.analysis_snapshot import worktree_analysis_snapshot
from runtime.src.config import GuardConfig
from runtime.src.relation_graph import RepositoryRelationGraph
from runtime.src.scan_snapshot import scan_target_cached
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


def _observe(root):
    """Count actual source opens, AST parses and Git commands during a snapshot."""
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
            commands.append(
                {
                    "command": list(frame.f_locals["command"]),
                    "stdout_bytes": len(value.stdout),
                }
            )

    before = sys.getprofile()
    start = time.perf_counter()
    with patch.object(os, "open", side_effect=observe_open):
        sys.setprofile(observe_calls)
        try:
            snapshot = worktree_analysis_snapshot(root, GuardConfig())
        finally:
            sys.setprofile(before)
    return snapshot, {
        "source_opens": len(opened),
        "metadata_paths": snapshot.worktree_reads.metadata_paths,
        "source_bytes": snapshot.worktree_reads.content_bytes,
        "cached_body_reads": snapshot.worktree_reads.cached_content_files,
        "cached_body_bytes": snapshot.worktree_reads.cached_content_bytes,
        "fallback_files": dict(snapshot.worktree_reads.fallback_files),
        "ast_parses": len(parsed),
        "removed_or_modified": {
            "deleted": snapshot.worktree_changes.deleted,
            "modified": snapshot.worktree_changes.modified,
        },
        "opened": opened if len(opened) < 10 else [],
        "parsed": parsed if len(parsed) < 10 else [],
        "git": commands,
        "elapsed_seconds": time.perf_counter() - start,
    }


def _observed_truth(snapshot):
    return {
        relative: (unit.source, ast.dump(unit.tree, include_attributes=True))
        for relative, unit in snapshot.units.items()
    }


def _scan(root, base, *, staged=False):
    argv = [str(root), "--diff-base", base]
    if staged:
        argv.append("--staged")
    _, report, _, _, _ = scan_target_cached(cli.build_parser().parse_args(argv))
    return report.to_dict()


def _worktree_metrics(workspace):
    root = workspace / "project"
    (root / "units").mkdir(parents=True)
    expected = {}
    for index in range(_COUNT):
        relative = f"units/f{index:05}.py"
        source = f'IDENTIFIER = "old-{index:05}"\n'
        (root / relative).write_text(source, encoding="utf-8")
        expected[relative] = source
    _init_git(root)

    _, first = _observe(root)
    _, unchanged = _observe(root)
    identity_checks = {}
    for relative in _CHANGED:
        path = root / relative
        before = path.stat()
        expected[relative] = expected[relative].replace("old-", "new-")
        path.write_text(expected[relative], encoding="utf-8")
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        after = path.stat()
        identity_checks[relative] = {
            "dev": before.st_dev,
            "inode_before": before.st_ino,
            "inode_after": after.st_ino,
            "mtime_before": before.st_mtime_ns,
            "mtime_after": after.st_mtime_ns,
            "ctime_before": before.st_ctime_ns,
            "ctime_after": after.st_ctime_ns,
            "size_before": before.st_size,
            "size_after": after.st_size,
        }
    time.sleep(0.06)
    updated, changed = _observe(root)
    observed = _observed_truth(updated)
    truth = {
        path: (source, ast.dump(ast.parse(source), include_attributes=True))
        for path, source in expected.items()
    }
    for path, source in expected.items():
        manifest = updated.inputs[path]
        if manifest.sha256 != hashlib.sha256(source.encode()).hexdigest():
            raise AssertionError(f"unexpected source manifest identity: {path}")

    with patch.dict(
        os.environ, {"REPO_QUALITY_GUARD_CACHE_DIR": str(workspace / "cold-cache")}
    ):
        independent, cold = _observe(root)
    return {
        "cold_start": first,
        "unchanged": unchanged,
        "two_changes": changed,
        "cold_final": cold,
        "same_files_and_ast": _observed_truth(independent) == observed == truth,
        "identity_checks": identity_checks,
    }


def _removal_metrics(workspace):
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
    context = {
        "REPO_QUALITY_GUARD_HOME": str(Path(__file__).resolve().parents[1]),
        "REPO_QUALITY_GUARD_RELEASE_SEAL": os.environ.get(
            "REPO_QUALITY_GUARD_RELEASE_SEAL", "worktree-content-case"
        ),
    }
    with patch.dict(os.environ, context):
        original = _scan(root, base)
        _, _ = _observe(root)
        (root / "disappears.py").unlink()
        (root / "old.py").rename(root / "new.py")
        (root / "exported.py").write_text(
            sources["exported.py"].replace("from old", "from new"),
            encoding="utf-8",
        )
        time.sleep(0.06)
        updated, observations = _observe(root)
        graph = RepositoryRelationGraph(updated)
        normal = _scan(root, base)
        warm_normal = _scan(root, base)
        prepare_git(root, "add", "-A")
        (root / "new.py").write_text("live = 100\n", encoding="utf-8")
        staged = _scan(root, base, staged=True)
        with patch.dict(
            os.environ, {"REPO_QUALITY_GUARD_CACHE_DIR": str(workspace / "cold-cache")}
        ):
            cold_staged = _scan(root, base, staged=True)
            (root / "new.py").write_text(sources["old.py"], encoding="utf-8")
    # Git path enumeration differs after staging a deletion, so compare the
    # cold WORKTREE on the original index, as used by normal.
    prepare_git(root, "reset", "-q", base, "--", ".")
    with patch.dict(
        os.environ,
        {**context, "REPO_QUALITY_GUARD_CACHE_DIR": str(workspace / "same-tree-cold")},
    ):
        cold_normal = _scan(root, base)
    return {
        "initial_deleted_file_findings": sum(
            row["path"] == "disappears.py" for row in original["findings"]
        ),
        "present_after": updated.paths,
        "recorded_changes": asdict(updated.worktree_changes),
        "worktree_reads": observations,
        "exported_imports": graph.outgoing("module:exported.py", "IMPORTS"),
        "client_imports": graph.outgoing("module:client.py", "IMPORTS"),
        "new_module_sources": sorted(
            node.path for node in graph.nodes.values() if node.name == "selected"
        ),
        "normal_removed_findings": [
            row["path"]
            for row in normal["findings"]
            if row["path"] in {"disappears.py", "old.py"}
        ],
        "staged_removed_findings": [
            row["path"]
            for row in staged["findings"]
            if row["path"] in {"disappears.py", "old.py"}
        ],
        "new_source_identity": staged["source_manifest"]["files"]["new.py"]["sha256"],
        "expected_new_source_identity": hashlib.sha256(
            sources["old.py"].encode()
        ).hexdigest(),
        "normal_cold_full_equal": normal == cold_normal == warm_normal,
        "staged_cold_full_equal": staged == cold_staged,
    }


def _fallback_metrics(workspace):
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
    _, first = _observe(root)
    (root / "nested" / "item.py").unlink()
    (root / "nested").rmdir()
    (root / "nested").symlink_to("different", target_is_directory=True)
    updated, changed = _observe(root)
    return {
        "first": first,
        "changed": changed,
        "nested_source": updated.units["nested/item.py"].source,
        "link_source": updated.units["link.py"].source,
    }


def worktree_observation(kind):
    with audit_workspace() as workspace:
        result = {
            "read-counts": _worktree_metrics,
            "removal": _removal_metrics,
            "fallback": _fallback_metrics,
        }[kind](workspace)
    print(json.dumps(result, ensure_ascii=False))
    return result
