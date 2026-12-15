"""Ruff benchmark that inspects real subprocess arguments and cold diagnostics."""

import json
import os
import subprocess
import time
from pathlib import Path
from unittest.mock import patch

from runtime.src import ruff_runner
from runtime.src.analysis_snapshot import worktree_analysis_snapshot
from runtime.src.config import GuardConfig, runtime_cache_root
from test_support.native_schema_support import audit_workspace, prepare_git
from test_support.worktree_content_inputs import _init_git, _scan


def _write(root, relative, text):
    (root / relative).write_text(text, encoding="utf-8")


def _findings(items):
    return sorted(
        (item.to_dict() for item in items), key=lambda row: row["fingerprint"]
    )


def _measure(project):
    commands = []
    real_command = ruff_runner.run_bounded_command

    def observe_command(command, **kwargs):
        result = real_command(command, **kwargs)
        commands.append({"args": command[1:], "returncode": result.returncode})
        return result

    runner = ruff_runner.RuffRunner(project, runtime_cache_root(), os.environ)
    snapshot = worktree_analysis_snapshot(project, GuardConfig())
    with patch.object(ruff_runner, "run_bounded_command", side_effect=observe_command):
        try:
            findings = _findings(runner.run(check_format=True, worktree=snapshot))
        except RuntimeError as error:
            return {"error": str(error), "commands": commands}
    return {
        "commands": commands,
        "matches_cold": findings == _findings(runner.run(check_format=True)),
        "findings": [(item["path"], item["code"]) for item in findings],
    }


def ruff_incremental_observation():
    """Exercise two isolated edits, structural changes, config invalidation and errors."""
    version = subprocess.run(
        ["ruff", "--version"], check=True, capture_output=True, text=True
    )
    with audit_workspace() as workspace:
        project = workspace / "project"
        project.mkdir()
        files = {
            "a.py": "import math\nnumber=1\n",
            "b.py": "name=UNKNOWN_NAME\n",
            "retained.py": "keep=UNKNOWN_VALUE\n",
            "dropped.py": "import asyncio\n",
            "moved.py": "result=UNKNOWN_TARGET\n",
            "ruff.toml": 'line-length = 88\n[lint]\nselect = ["F"]\n',
        }
        for name, content in files.items():
            _write(project, name, content)
        base = _init_git(project)
        first = _measure(project)
        unchanged = _measure(project)

        _write(project, "a.py", "number = 2\n")
        _write(project, "b.py", "name = OTHER_NAME\n")
        time.sleep(0.06)
        edits = _measure(project)
        (project / "dropped.py").unlink()
        (project / "moved.py").rename(project / "relocated.py")
        time.sleep(0.06)
        topology = _measure(project)
        config = project / "ruff.toml"
        before = config.stat()
        _write(project, "ruff.toml", files["ruff.toml"].replace('"F"', '"E"'))
        os.utime(config, ns=(before.st_atime_ns, before.st_mtime_ns))
        time.sleep(0.06)
        changed_profile = _measure(project)
        after = config.stat()
        _write(project, "ruff.toml", "[lint]\nselect = [broken]\n")
        failure = _measure(project)
        _write(project, "ruff.toml", files["ruff.toml"])
        _write(project, "staged.py", "staged = ONLY_IN_INDEX\n")
        prepare_git(project, "add", "-A")
        _write(project, "staged.py", "staged = 1\n")
        context = {
            "REPO_QUALITY_GUARD_HOME": str(Path(__file__).resolve().parents[1]),
            "REPO_QUALITY_GUARD_RELEASE_SEAL": os.environ.get(
                "REPO_QUALITY_GUARD_RELEASE_SEAL", "ruff-worktree-case"
            ),
        }
        with patch.dict(os.environ, context):
            staged = _scan(project, base, staged=True)
            normal = _scan(project, base)
    observations = {
        "version": version.stdout.strip(),
        "first": first,
        "unchanged": unchanged,
        "edits": edits,
        "topology": topology,
        "changed_profile": changed_profile,
        "config_length_and_mtime": (
            before.st_size == after.st_size
            and before.st_mtime_ns == after.st_mtime_ns
            and before.st_ctime_ns < after.st_ctime_ns
        ),
        "failure": failure,
        "staged": [
            item
            for item in staged["findings"]
            if item["path"] == "staged.py" and item["code"] == "RUF:F821"
        ],
        "normal": [
            item
            for item in normal["findings"]
            if item["path"] == "staged.py" and item["code"] == "RUF:F821"
        ],
    }
    print(json.dumps(observations, ensure_ascii=False))
    return observations
