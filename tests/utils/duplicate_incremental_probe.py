"""Independent full-rule replay of the duplicate-body index after each edit."""

import os
from unittest.mock import patch

from runtime.src.analysis_snapshot import worktree_analysis_snapshot
from runtime.src.config import GuardConfig
from runtime.src.definition_rule_objects import DuplicateBodyRule
from runtime.src.scanner import RepositoryScanner
from tests.utils.local_scanner_incremental_inputs import scanner_probe
from test_support.native_schema_support import audit_workspace
from test_support.worktree_content_inputs import _init_git


def prepare_duplicate_scans():
    """Yield each incremental scan and its independent cold counterpart."""
    global _duplicate_state
    with audit_workspace() as workspace:
        project = workspace / "project"
        project.mkdir()
        config = GuardConfig(jobs=1)

        def write(name, number):
            (project / (name + ".py")).write_text(
                f"def {name}(x):\n    y = x + {number}\n    z = y * 8\n    a = z + 3\n    b = a * 5\n    return b\n"
            )

        for name, number in zip("abcdef", [1, 1, 2, 3, 4, 4]):
            write(name, number)
        _init_git(project)
        _duplicate_state = {}
        for label in ("first", "warm", "edits", "renamed", "removed"):
            if label == "edits":
                write("a", 3)
                write("c", 5)
            elif label == "renamed":
                (project / "a.py").rename(project / "z.py")
            elif label == "removed":
                (project / "d.py").unlink()

            calls = []
            owner = DuplicateBodyRule.evaluate

            def observe(self, context):
                calls.append(sorted(str(d.path) for d in context.definitions))
                return owner(self, context)

            with (
                scanner_probe() as (visits, _, _),
                patch.object(DuplicateBodyRule, "evaluate", observe),
            ):
                snapshot = worktree_analysis_snapshot(project, config)
                _duplicate_state.update(label=label, visits=visits, calls=calls)
                yield ((RepositoryScanner(project, config, snapshot),), {})

            with (
                patch.dict(
                    os.environ, REPO_QUALITY_GUARD_CACHE_DIR=str(workspace / label)
                ),
                patch(
                    "runtime.src.rules.duplicate_findings",
                    lambda context, root: DuplicateBodyRule().evaluate(context),
                ),
                scanner_probe(),
            ):
                snapshot = worktree_analysis_snapshot(project, config)
                yield ((RepositoryScanner(project, config, snapshot),), {})


def compare_duplicate_scan(expected, report):
    """Check measured incremental work or its complete cold-report parity."""
    mode, label, visits, calls, paths = expected
    observed = report.to_dict()
    if mode == "cold":
        return _duplicate_state["label"] == label and observed == _duplicate_state["report"]
    _duplicate_state["report"] = observed
    found = sorted(
        item["path"] for item in observed["findings"] if item["code"] == "QG021"
    )
    return (
        _duplicate_state["label"] == label
        and sorted(_duplicate_state["visits"]) == visits
        and _duplicate_state["calls"] == calls
        and found == paths
    )
