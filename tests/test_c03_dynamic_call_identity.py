"""Public Audit checks proven dynamic execution identity and open calls."""

import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase


class DynamicCallIdentityCase(TestCase):
    """Only native-proven inert local calls may lose the legacy finding."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        with TemporaryDirectory(prefix="rqg-c03-dynamic-") as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            (project / "inert.py").write_text(
                "def eval():\n    return (1,)\n\ndef fake_direct():\n    return eval()\n",
                encoding="utf-8",
            )
            (project / "unknown.py").write_text(
                "def unknown(exec):\n    return exec('value')\n\n"
                "def rebound(exec):\n    exec = exec\n    return exec('value')\n",
                encoding="utf-8",
            )
            (project / "real.py").write_text(
                "import builtins as b\n\n"
                "def direct():\n    return eval('1')\n\n"
                "def alias():\n    target = eval\n    return target('1')\n\n"
                "def explicit():\n    return b.eval('1')\n\n"
                "def explicit_exec():\n    return b.exec('pass')\n",
                encoding="utf-8",
            )
            command = [
                sys.executable,
                str(Path(__file__).resolve().parents[1] / "scripts/quality_guard.py"),
                "audit",
                str(project),
                "--json-output",
                str(root / "audit.json"),
                "--report-output",
                str(root / "audit.md"),
            ]
            yield ((command,), {"capture_output": True, "text": True, "check": False})

    def get_output_data(self):
        yield {
            ("real.py", "direct"),
            ("real.py", "alias"),
            ("real.py", "explicit"),
            ("real.py", "explicit_exec"),
            ("unknown.py", "unknown"),
            ("unknown.py", "rebound"),
        }

    def equals(self, expected, actual):
        if actual.returncode not in {0, 3}:
            return False
        report = Path(actual.args[actual.args.index("--json-output") + 1])
        rows = json.loads(report.read_text(encoding="utf-8"))["scan"]["findings"]
        actual_rows = [(r["path"], r["symbol"]) for r in rows if r["code"] == "QG056"]
        return len(actual_rows) == len(expected) and set(actual_rows) == expected


class DynamicCallUnavailableCase(TestCase):
    """A valid unavailable native response leaves the legacy QG056 gate active."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        with TemporaryDirectory(prefix="rqg-c03-unavailable-") as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            (project / "sample.py").write_text(
                "def eval():\n    return (1,)\n\ndef run():\n    return eval()\n",
                encoding="utf-8",
            )
            real_graph = shutil.which(os.environ.get("RQG_GRAPH_CLI", "rqg-graph"))
            if not (real_graph is not None):
                raise AssertionError(
                    "Fixture precondition failed: real_graph is not None"
                )
            wrapper = root / "graph-unavailable"
            wrapper.write_text(
                "#!/usr/bin/env python3\n"
                "import json, os, subprocess, sys\n"
                "from pathlib import Path\n"
                f"real = {real_graph!r}\n"
                "def inject(document):\n"
                "    mode = os.environ['RQG_FAULT_MODE']\n"
                "    Path(os.environ['RQG_FAULT_MARKER']).write_text(mode)\n"
                "    if mode == 'unavailable':\n"
                "        document['native_semantics'] = {'outcome': 'unavailable'}\n"
                "    else:\n"
                "        for proc in document['native_semantics']['procedures']:\n"
                "            for call in proc['calls']:\n"
                "                call['dispatch'] = {'outcome': 'error', 'diagnostic': 'injected OPEN'}\n"
                "    return document\n"
                "if len(sys.argv) > 1 and sys.argv[1] == 'session':\n"
                "    with subprocess.Popen([real, *sys.argv[1:]], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1) as child:\n"
                "        for line in sys.stdin:\n"
                "            request = json.loads(line)\n"
                "            child.stdin.write(line); child.stdin.flush()\n"
                "            response = json.loads(child.stdout.readline())\n"
                "            if request['argv'][0] == 'flow-state':\n"
                "                response['result'] = inject(response['result'])\n"
                "            print(json.dumps(response), flush=True)\n"
                "        child.stdin.close()\n"
                "        sys.exit(child.wait(timeout=5))\n"
                "if len(sys.argv) < 2 or sys.argv[1] != 'flow-state':\n"
                "    os.execv(real, [real, *sys.argv[1:]])\n"
                "result = subprocess.run([real, *sys.argv[1:]], capture_output=True, text=True)\n"
                "if result.returncode:\n"
                "    sys.stderr.write(result.stderr); sys.exit(result.returncode)\n"
                "print(json.dumps(inject(json.loads(result.stdout))))\n",
                encoding="utf-8",
            )
            wrapper.chmod(0o755)
            command = [
                sys.executable,
                str(Path(__file__).resolve().parents[1] / "scripts/quality_guard.py"),
                "audit",
                str(project),
                "--json-output",
                str(root / "audit.json"),
                "--report-output",
                str(root / "audit.md"),
            ]
            environment = dict(os.environ)
            environment["RQG_GRAPH_CLI"] = str(wrapper)
            environment["RQG_FAULT_MARKER"] = str(root / "fault-marker")
            for mode in ("unavailable", "dispatch_error"):
                environment["RQG_FAULT_MODE"] = mode
                yield (
                    (command,),
                    {
                        "capture_output": True,
                        "text": True,
                        "check": False,
                        "env": environment.copy(),
                    },
                )

    def get_output_data(self):
        yield ["run"]
        yield ["run"]

    def equals(self, expected, actual):
        if actual.returncode not in {0, 3}:
            return False
        report = Path(actual.args[actual.args.index("--json-output") + 1])
        if not (report.parent / "fault-marker").is_file():
            return False
        rows = json.loads(report.read_text(encoding="utf-8"))["scan"]["findings"]
        return [r["symbol"] for r in rows if r["code"] == "QG056"] == expected
