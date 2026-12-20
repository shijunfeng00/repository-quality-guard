"""Native declarations remain correct across incremental source edits."""

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from rqgtest import CaseConfig, TestCase


class DeclarationProjectionCase(TestCase):
    """Compare complete warm documents to independent cold queries after edits."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        with tempfile.TemporaryDirectory(prefix="rqg-declarations-") as directory:
            base = Path(directory)
            repo = base / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            changing = repo / "changing.py"
            stable = repo / "stable.py"
            other = repo / "other.py"
            original = (
                "from stable import shared\n\ndef anchor(value):\n"
                "    return shared(value)\n\ndef retire(value):\n"
                "    return value - 1\n"
            )
            other_source = "def duplicate():\n    return 2\n"
            changing.write_text(original)
            stable.write_text(
                "def shared(value):\n    return value + 1\n\n"
                "def duplicate():\n    return 1\n"
            )
            other.write_text(other_source)
            subprocess.run(
                ["git", "-C", str(repo), "add", "changing.py", "stable.py", "other.py"],
                check=True,
            )
            executable = os.environ.get("RQG_GRAPH_CLI", "rqg-graph")
            command = [
                executable,
                "declarations",
                "--repo",
                str(repo),
                "--format",
                "json",
            ]
            for phase in range(7):
                if phase == 1:
                    changing.write_text(original + "# revised comment\n")
                elif phase == 2:
                    changing.write_text(
                        "from stable import shared\n\ndef anchor(value):\n"
                        "    return added(shared(value))\n\ndef added(value):\n"
                        "    return value * 2\n"
                    )
                elif phase == 3:
                    stable.write_text(
                        "def renamed(value):\n    return value + 1\n\n"
                        "def duplicate():\n    return 1\n"
                    )
                elif phase == 4:
                    other.unlink()
                elif phase == 5:
                    before = stable.stat()
                    stable.write_text(stable.read_text().replace("renamed", "changed"))
                    os.utime(stable, ns=(before.st_atime_ns, before.st_mtime_ns))
                elif phase == 6:
                    other.write_text(other_source)
                for kind in ("warm", "cold"):
                    cache = base / kind
                    if kind == "cold":
                        shutil.rmtree(cache, ignore_errors=True)
                    env = dict(
                        os.environ,
                        BIFROST_CACHE_ROOT=str(cache / "bifrost"),
                        XDG_CACHE_HOME=str(cache / "xdg"),
                        REPO_QUALITY_GUARD_CACHE_DIR=str(cache / "rqg"),
                    )
                    yield (
                        (command,),
                        {"env": env, "capture_output": True, "text": True},
                    )

    def get_output_data(self):
        for phase in range(7):
            yield phase, "warm"
            yield phase, "cold"

    def equals(self, expected, actual):
        phase, kind = expected
        if actual.returncode != 0:
            return False
        document = json.loads(actual.stdout)
        names = {
            (row["source_path"], row["qualified_name"])
            for row in document["declarations"]
        }
        if document["status"] != "complete":
            return False
        if ("changing.py", "changing.anchor") not in names:
            return False
        if (("changing.py", "changing.retire") in names) != (phase < 2):
            return False
        if (("changing.py", "changing.added") in names) != (phase >= 2):
            return False
        if (("stable.py", "stable.shared") in names) != (phase < 3):
            return False
        if (("stable.py", "stable.renamed") in names) != (3 <= phase < 5):
            return False
        if (("stable.py", "stable.changed") in names) != (phase >= 5):
            return False
        if ("stable.py", "stable.duplicate") not in names:
            return False
        if (("other.py", "other.duplicate") in names) != (phase < 4 or phase == 6):
            return False
        if kind == "warm":
            (Path(actual.args[3]).parent / "warm.json").write_text(actual.stdout)
            return True
        return (
            json.loads((Path(actual.args[3]).parent / "warm.json").read_text())
            == document
        )
