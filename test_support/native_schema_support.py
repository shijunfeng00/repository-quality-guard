"""Independent required/optional Schema source fixtures for public Audit."""

import os
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

_REQUIRED_SCHEMA = (
    "from typing import TypedDict, NotRequired\n"
    "class Payload(TypedDict):\n    identifier: int\n    note: NotRequired[str]\n"
)
_OPTIONAL_SCHEMA = _REQUIRED_SCHEMA.replace(
    "identifier: int", "identifier: NotRequired[int]"
)


@contextmanager
def audit_workspace():
    """Keep the public report accessible during the runner's comparison."""
    with tempfile.TemporaryDirectory(prefix="rqg-native-schema-case-") as directory:
        root = Path(directory)
        name = "REPO_QUALITY_GUARD_CACHE_DIR"
        previous = os.environ.get(name)
        os.environ[name] = str(root / "cache")
        try:
            yield root
        finally:
            if previous is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = previous


def audit_workspace_root():
    return Path(os.environ["REPO_QUALITY_GUARD_CACHE_DIR"]).parent


def prepare_git(project, *arguments):
    """准备 Git 输入，不运行被测 Audit。"""
    completed = subprocess.run(
        ["git", "-C", str(project), *arguments],
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()
