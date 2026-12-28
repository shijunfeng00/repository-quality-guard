"""Inputs and instrumentation for the staged Ruff worktree contract."""

import os
import subprocess
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from unittest.mock import patch

from runtime.src import cli, ruff_runner
from runtime.src.analysis_snapshot import worktree_analysis_snapshot
from runtime.src.config import GuardConfig, runtime_cache_root
from test_support.native_schema_support import audit_workspace, prepare_git
from test_support.worktree_content_inputs import _init_git


RUFF_PHASES = ("first", "unchanged", "edits", "topology", "changed_profile")
_RUFF_EVIDENCE = ContextVar("ruff_incremental_stage")
_SOURCES = {
    "a.py": "import math\nnumber=1\n",
    "b.py": "name=UNKNOWN_NAME\n",
    "retained.py": "keep=UNKNOWN_VALUE\n",
    "dropped.py": "import asyncio\n",
    "moved.py": "result=UNKNOWN_TARGET\n",
    "ruff.toml": 'line-length = 88\n[lint]\nselect = ["F"]\n',
}


@dataclass
class RuffStageEvidence:
    """Measured subprocess scope and one independent cold comparison."""

    version: str
    commands: list = field(default_factory=list)
    warm_findings: list = field(default_factory=list)
    unchanged_config_metadata: bool = False


def ruff_stage_evidence() -> RuffStageEvidence:
    """Return the measurement state held by the live fixture generator."""
    return _RUFF_EVIDENCE.get()


def ruff_finding_records(findings: list) -> list:
    """Compare complete finding records by their stable identity."""
    return sorted(
        (item.to_dict() for item in findings), key=lambda row: row["fingerprint"]
    )


def _write(root: Path, relative: str, content: str) -> None:
    """Replace the exact contents for one authored fixture path."""
    (root / relative).write_text(content, encoding="utf-8")


def _new_repository(workspace: Path) -> tuple[Path, str]:
    """Create the original Git-backed Ruff input tree."""
    project = workspace / "project"
    project.mkdir()
    for name, content in _SOURCES.items():
        _write(project, name, content)
    return project, _init_git(project)


def _edit_sources(project: Path) -> None:
    """Resolve one warning and replace an undefined name in another file."""
    _write(project, "a.py", "number = 2\n")
    _write(project, "b.py", "name = OTHER_NAME\n")
    time.sleep(0.06)


def _change_topology(project: Path) -> None:
    """Remove one source and relocate another without changing its contents."""
    (project / "dropped.py").unlink()
    (project / "moved.py").rename(project / "relocated.py")
    time.sleep(0.06)


def _change_configuration(project: Path) -> bool:
    """Change the lint selection while preserving size and modification time."""
    config = project / "ruff.toml"
    before = config.stat()
    _write(project, "ruff.toml", _SOURCES["ruff.toml"].replace('"F"', '"E"'))
    os.utime(config, ns=(before.st_atime_ns, before.st_mtime_ns))
    time.sleep(0.06)
    after = config.stat()
    return (
        before.st_size == after.st_size
        and before.st_mtime_ns == after.st_mtime_ns
        and before.st_ctime_ns < after.st_ctime_ns
    )


def ruff_worktree_stages():
    """Keep one cache through all authored Ruff inputs, including the error.

    Yields:
        Explicit Runner operations for warm, independent cold and invalid input.
    """
    version = subprocess.run(
        ["ruff", "--version"], check=True, capture_output=True, text=True
    ).stdout.strip()
    with audit_workspace() as workspace:
        project, _ = _new_repository(workspace)
        state = RuffStageEvidence(version)
        token = _RUFF_EVIDENCE.set(state)
        original = ruff_runner.run_bounded_command

        def observe_command(command, **kwargs):
            """Run the real process and retain its actual argument scope."""
            result = original(command, **kwargs)
            state.commands.append((command[1:], result.returncode))
            return result

        try:
            for phase in (*RUFF_PHASES, "failure"):
                if phase == "edits":
                    _edit_sources(project)
                if phase == "topology":
                    _change_topology(project)
                if phase == "changed_profile":
                    state.unchanged_config_metadata = _change_configuration(project)
                if phase == "failure":
                    _write(project, "ruff.toml", "[lint]\nselect = [broken]\n")
                state.commands.clear()
                runner = ruff_runner.RuffRunner(
                    project, runtime_cache_root(), os.environ
                )
                snapshot = worktree_analysis_snapshot(project, GuardConfig())
                with patch.object(
                    ruff_runner, "run_bounded_command", side_effect=observe_command
                ):
                    yield runner, (), {"check_format": True, "worktree": snapshot}
                if phase != "failure":
                    yield runner, (), {"check_format": True}
        finally:
            _RUFF_EVIDENCE.reset(token)


def ruff_revision_inputs():
    """Prepare equivalent committed, staged and working-tree states.

    Yields:
        Real audit inputs for the refreshed worktree, then INDEX and WORKTREE.
    """
    with audit_workspace() as workspace:
        project, base = _new_repository(workspace)
        _edit_sources(project)
        _change_topology(project)
        yield (cli.build_parser().parse_args([str(project), "--diff-base", base]),), {}
        _write(project, "staged.py", "staged = ONLY_IN_INDEX\n")
        prepare_git(project, "add", "-A")
        _write(project, "staged.py", "staged = 1\n")
        for extra in (("--staged",), ()):
            yield (
                (
                    cli.build_parser().parse_args(
                        [str(project), "--diff-base", base, *extra]
                    ),
                ),
                {},
            )
