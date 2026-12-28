"""Machine facts may be reused by Audit while Verify scans current inputs."""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, StatefulTestCase


class AuditScanCacheCase(StatefulTestCase):
    """Observe cold, hit, byte edit, hit and independent Verify on a real repo."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """Use the subprocess runner to invoke the installed CLI contract."""
        return subprocess.run

    def get_input_data(self):
        """Prepare revisions and issue commands with a private cache."""
        launcher = Path(__file__).resolve().parents[1] / "scripts" / "quality_guard.py"
        with TemporaryDirectory(prefix="rqg-audit-scan-") as directory:
            scratch = Path(directory)
            target = scratch / "target"
            target.mkdir()
            source = target / "module.py"
            source.write_text("def entry():\n    return 1\n")
            for args in (
                ("init", "--quiet"),
                ("add", "module.py"),
                (
                    "-c",
                    "user.name=Fixture",
                    "-c",
                    "user.email=fixture@example.invalid",
                    "-c",
                    "commit.gpgsign=false",
                    "commit",
                    "--quiet",
                    "-m",
                    "input",
                ),
            ):
                subprocess.run(
                    ("git", *args), cwd=target, check=True, capture_output=True
                )
            environment = {
                **os.environ,
                "REPO_QUALITY_GUARD_CACHE_DIR": str(scratch / "cache"),
                "BIFROST_CACHE_ROOT": str(scratch / "native"),
            }
            commands = ("audit", "audit", "audit", "audit", "verify")
            for index, action in enumerate(commands):
                if index == 2:
                    before = source.stat()
                    source.write_text("def entry():\n    return 2\n")
                    os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns))
                command = [
                    sys.executable,
                    str(launcher),
                    action,
                    str(target),
                    "--diff-base",
                    "HEAD",
                    "--report-output",
                    str(scratch / "audit.md"),
                ]
                if action == "audit":
                    command.extend(
                        ("--json-output", str(scratch / f"scan-{index}.json"))
                    )
                yield (
                    None,
                    (command,),
                    {
                        "env": environment,
                        "capture_output": True,
                        "text": True,
                        "timeout": 90,
                    },
                )

    def get_output_data(self):
        """Specify the machine scan semantics independently of runtime timing."""
        yield from ("MISS", "HIT", "MISS", "HIT", "VERIFY")

    def equals(self, expected, actual):
        """Check public receipts, preserved machine facts and Verify execution."""
        if actual.returncode not in {0, 1, 3, 5}:
            return False
        log = actual.stdout + actual.stderr
        if expected == "VERIFY":
            return "scan worker started" in log and "scan-snapshot HIT:" not in log
        path = Path(actual.args[-1])
        if f"scan-snapshot {expected}:" not in log or not path.is_file():
            return False
        if expected == "MISS":
            return "scan worker started" in log
        previous = Path(path.parent / f"scan-{int(path.stem.split('-')[-1]) - 1}.json")
        return (
            "scan worker started" not in log
            and json.loads(previous.read_bytes())["scan"]
            == json.loads(path.read_bytes())["scan"]
        )
