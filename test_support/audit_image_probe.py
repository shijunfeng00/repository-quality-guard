"""Real JSONL process probes on fixed Git revisions, index and worktree."""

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
from runtime.src.evidence_lookup import graph_session, query_graph
from runtime.src.native_audit import CURRENT_IMAGE, native_audit, native_query_root


def image_query_observation(mode):
    """Exercise real import resolution and repeated public session requests."""
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder).resolve()

        def git(*args):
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

        git("init", "-q")
        for name in ("a", "b", "c"):
            (root / f"{name}.py").write_text(f"def {name}(): return 1\n")
        caller = root / "caller.py"

        def write(name):
            caller.write_text(f"from {name} import {name}\n{name}()\n")

        write("a")
        git("add", ".")
        git("commit", "-qm", "base")
        write("b")
        git("add", ".")
        write("c")
        config = GuardConfig()
        if mode == "base":
            snap = revision_analysis_snapshot(root, "HEAD", config)
        elif mode == "index":
            snap = index_analysis_snapshot(root, config)
        else:
            snap = worktree_analysis_snapshot(root, config)
        write("d")
        observations = []
        for attempt in range(2):
            with native_audit(root) as images:
                if images:
                    raise AssertionError("provider must be lazy")
                with native_query_root(snap) as view, graph_session(view, 30):
                    image = CURRENT_IMAGE.get()
                    pid = image.session[1].pid
                    result = query_graph(
                        view, "imports", file="caller.py", language="python"
                    )
                with native_query_root(snap) as again, graph_session(again, 30):
                    duplicate = query_graph(
                        again, "imports", file="caller.py", language="python"
                    )
                    other = query_graph(again, "declarations", language="python")
                    record = result.records[0]
                    observations.append(
                        {
                            "target": record["resolution"]["target_files"],
                            "local": record["local_name"],
                            "digest": record["source_sha256"],
                            "same_query": duplicate == result,
                            "same_source": result.snapshot == other.snapshot,
                            "same_process": pid == image.session[1].pid,
                            "complete": result.snapshot["coverage"]["listing_complete"],
                            "store": result.provider_run["store"]["mode"],
                            "original": result.provider_run["store"]["root"]
                            == str(root),
                            "pids": image.starts,
                            "requests": image.requests,
                            "hits": image.hits,
                            "bytes": image.bytes_written,
                            "identity": result.snapshot["sha256"],
                        }
                    )
                    if attempt:
                        path = view / "caller.py"
                        before = path.stat()
                        path.chmod(0o600)
                        path.write_bytes(caller.read_bytes())
                        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
                        path.chmod(0o400)
                        for file in ("caller.py", "a.py"):
                            try:
                                query_graph(
                                    view, "imports", file=file, language="python"
                                )
                            except RuntimeError as error:
                                if "snapshot changed" not in str(error):
                                    raise
                            else:
                                raise AssertionError("mutated image accepted")
            if view.exists() or image.session[1].poll() is None:
                raise AssertionError("native ownership leaked")
        return observations


def image_failure_observation():
    """A failed or cancelled caller must release its live child and image."""
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        subprocess.run(["git", "init", "-q", folder], check=True)
        (root / "x.py").write_text("value = 1\n")
        snap = worktree_analysis_snapshot(root, GuardConfig())
        with native_audit() as images:
            if images:
                raise AssertionError("unexpected eager session")
        for failure in (RuntimeError, KeyboardInterrupt):
            try:
                with (
                    native_audit(),
                    native_query_root(snap) as view,
                    graph_session(view, 30),
                ):
                    process = CURRENT_IMAGE.get().session[1]
                    query_graph(view, "declarations")
                    raise failure("cancel")
            except failure as error:
                if str(error) != "cancel":
                    raise
            if process.poll() is None or view.exists():
                return False
        return True


def scanner_session_observation():
    """Compare real production/test passes with isolated per-pass sessions."""
    from runtime.src.scanner import RepositoryScanner

    rows = []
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
            reference = [
                RepositoryScanner(root, option, snapshot).scan().to_dict()
                for option in configs
            ]
            with native_audit(root) as images:
                for option, expected in zip(configs, reference):
                    result = RepositoryScanner(root, option, snapshot).scan().to_dict()
                    if result != expected:
                        raise AssertionError(
                            f"independent scanner parity failed for {mode}"
                        )
                    observed = [
                        (im.starts, im.requests, im.hits) for _, im in images.values()
                    ]
                    rows.append((mode, option.include_tests, observed))
    return rows
