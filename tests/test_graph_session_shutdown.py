"""Check normal EOF cleanup independently of per-request timeouts."""

import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase


class GraphSessionShutdownCase(TestCase):
    """A slow clean exit is valid, but an unsuccessful exit must still fail."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """Invoke the public session context in a fresh interpreter."""
        return subprocess.run

    def get_input_data(self):
        """Simulate bounded cleanup after EOF using an independent child."""
        script = (
            "from pathlib import Path\n"
            "from runtime.src.evidence_lookup import graph_session\n"
            "with graph_session(Path.cwd()): pass\n"
        )
        with TemporaryDirectory() as directory:
            executable = Path(directory) / "session"
            for delay, code in [(2.5, 0), (0, 7)]:
                executable.write_text(
                    f"#!{sys.executable}\nimport sys,time\nsys.stdin.read()\n"
                    f"time.sleep({delay})\nsys.exit({code})\n"
                )
                executable.chmod(0o755)
                yield (
                    ([sys.executable, "-c", script],),
                    {
                        "env": dict(os.environ, RQG_GRAPH_CLI=str(executable)),
                        "capture_output": True,
                        "timeout": 20,
                    },
                )

    def get_output_data(self):
        """Require successful cleanup and propagation of a real error."""
        yield 0
        yield 7

    def equals(self, expected, actual):
        """Reject unrelated interpreter errors."""
        if expected == 0:
            return actual.returncode == 0
        return (
            actual.returncode != 0
            and "Graph Session 退出码异常: 7:" in actual.stderr.decode()
        )
