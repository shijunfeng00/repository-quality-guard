"""Validate the installed policy before treating a repository as generic."""

import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase


class InstalledAuthorSelectionCase(TestCase):
    """Distinguish an explicitly generic project from a broken installation."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """Run the pre-push author check without pushing anything."""
        return subprocess.run

    def get_input_data(self):
        """Use the installed policy path and the normal generic encoding."""
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / ".agents/skills/repository-quality-guard/installed"
            root.mkdir(parents=True)
            for policy in (
                {"profile_name": ""},
                {},
                {"profile_name": None},
                {"profile_name": False},
                [],
            ):
                (root / "POLICY.json").write_text(json.dumps(policy))
                yield (
                    (
                        [
                            sys.executable,
                            "scripts/commit_author_guard.py",
                            tmp,
                            "HEAD",
                            "HEAD",
                        ],
                    ),
                    {"capture_output": True},
                )

    def get_output_data(self):
        """An absent field must fail with a configuration error."""
        yield from (0, 2, 2, 2, 2)

    def equals(self, expected, actual):
        """Reject unintended crashes as well as silent success."""
        return actual.returncode == expected and (
            not expected or b"invalid installed Profile" in actual.stderr
        )
