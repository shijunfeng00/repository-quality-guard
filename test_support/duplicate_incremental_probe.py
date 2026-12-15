"""Independent full-rule replay of the duplicate-body index after each edit."""

import os
from unittest.mock import patch

from runtime.src.config import GuardConfig
from runtime.src.definition_rule_objects import DuplicateBodyRule
from test_support.local_scanner_incremental_inputs import _run
from test_support.native_schema_support import audit_workspace
from test_support.worktree_content_inputs import _init_git


def duplicate_observations():
    """Capture visits and the actual QG021 evaluation set, including removals."""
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
        results = []

        def check(label):
            calls = []
            owner = DuplicateBodyRule.evaluate

            def observe(self, context):
                calls.append(sorted(str(d.path) for d in context.definitions))
                return owner(self, context)

            with patch.object(DuplicateBodyRule, "evaluate", observe):
                current, visits, _, _ = _run(project, config)
            with (
                patch.dict(
                    os.environ, REPO_QUALITY_GUARD_CACHE_DIR=str(workspace / label)
                ),
                patch(
                    "runtime.src.rules.duplicate_findings",
                    lambda context, root: DuplicateBodyRule().evaluate(context),
                ),
            ):
                cold, _, _, _ = _run(project, config)
            if current != cold:
                raise AssertionError(label)
            paths = [
                item["path"] for item in current["findings"] if item["code"] == "QG021"
            ]
            results.append((label, visits, calls, sorted(paths)))

        check("first")
        check("warm")
        write("a", 3)
        write("c", 5)
        check("edits")
        (project / "a.py").rename(project / "z.py")
        check("renamed")
        (project / "d.py").unlink()
        check("removed")
        return results
