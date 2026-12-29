"""Inputs for the gate explanation CLI contract."""

import os
from pathlib import Path
import sys

from tests.utils.quality_claim_inputs import quality_claim_command

_RUNTIME = Path(__file__).resolve().parents[2]


def _cpp_command(root):
    """Prepare a Gitless C++ audit with no authored build contract."""
    project = root / "project"
    project.mkdir()
    (project / "sample.cpp").write_text("int answer() { return 42; }\n", encoding="utf-8")
    environment = os.environ.copy()
    environment["REPO_QUALITY_GUARD_CACHE_DIR"] = str(root / "cache")
    return (
        (
            [
                sys.executable,
                str(_RUNTIME / "scripts/quality_guard.py"),
                "audit",
                str(project),
                "--report-output",
                str(root / "cpp.md"),
                "--json-output",
                str(root / "cpp.json"),
            ],
        ),
        {"cwd": str(_RUNTIME), "env": environment, "capture_output": True, "text": True},
    )


def _verify_command(root, name):
    """Read the existing audit report and write the current Verify result."""
    (arguments,), keywords = quality_claim_command(root, "verify", "audit")
    arguments.extend(["--json-output", str(root / f"{name}.json")])
    return (arguments,), keywords


