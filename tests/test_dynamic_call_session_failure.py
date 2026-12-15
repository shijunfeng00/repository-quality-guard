"""通过真实 Graph Session 故障注入验证 QG056 的开放证据边界。"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase


class DynamicCallSessionFailureCase(TestCase):
    """完整 native 证明可消除同名误报；真实 unavailable/error 回执必须保留旧门禁。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        wrapper_source = (
            "#!/usr/bin/env python3\n"
            "import json, os, subprocess, sys\n"
            "from pathlib import Path\n"
            "\n"
            "real = os.environ['RQG_SESSION_TEST_REAL_GRAPH']\n"
            "marker = Path(os.environ['RQG_SESSION_TEST_MARKER'])\n"
            "mode = os.environ['RQG_SESSION_TEST_MODE']\n"
            "\n"
            "def inject(document):\n"
            "    marker.write_text(mode, encoding='utf-8')\n"
            "    if mode == 'unavailable':\n"
            "        document['native_semantics'] = {'outcome': 'unavailable'}\n"
            "    elif mode == 'dispatch_error':\n"
            "        for procedure in document['native_semantics']['procedures']:\n"
            "            for call in procedure['calls']:\n"
            "                call['dispatch'] = {'outcome': 'error', 'diagnostic': 'injected OPEN'}\n"
            "    return document\n"
            "\n"
            "if sys.argv[1] != 'session':\n"
            "    os.execv(real, [real, *sys.argv[1:]])\n"
            "\n"
            "with subprocess.Popen([real, *sys.argv[1:]], stdin=subprocess.PIPE,\n"
            "                      stdout=subprocess.PIPE, text=True, bufsize=1) as child:\n"
            "    for line in sys.stdin:\n"
            "        request = json.loads(line)\n"
            "        child.stdin.write(line)\n"
            "        child.stdin.flush()\n"
            "        response = json.loads(child.stdout.readline())\n"
            "        if request['argv'][0] == 'flow-state':\n"
            "            response['result'] = inject(response['result'])\n"
            "        print(json.dumps(response), flush=True)\n"
            "    child.stdin.close()\n"
            "    sys.exit(child.wait(timeout=5))\n"
        )
        real = shutil.which(os.environ.get("RQG_GRAPH_CLI", "rqg-graph"))
        if not (real is not None):
            raise AssertionError("Fixture precondition failed: real is not None")
        with TemporaryDirectory(prefix="rqg-session-fault-") as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            (project / "sample.py").write_text(
                "def eval():\n    return (1,)\n\ndef run():\n    return eval()\n",
                encoding="utf-8",
            )
            wrapper = root / "graph-session-fault"
            wrapper.write_text(wrapper_source, encoding="utf-8")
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
            for mode in ("passthrough", "unavailable", "dispatch_error"):
                environment = dict(os.environ)
                environment.update(
                    RQG_GRAPH_CLI=str(wrapper),
                    RQG_SESSION_TEST_REAL_GRAPH=real,
                    RQG_SESSION_TEST_MARKER=str(root / "fault-marker"),
                    RQG_SESSION_TEST_MODE=mode,
                )
                yield (
                    (command,),
                    {
                        "capture_output": True,
                        "text": True,
                        "check": False,
                        "env": environment,
                    },
                )

    def get_output_data(self):
        yield "passthrough", []
        yield "unavailable", ["run"]
        yield "dispatch_error", ["run"]

    def equals(self, expected, actual):
        if actual.returncode not in {0, 3}:
            return False
        mode, symbols = expected
        report = Path(actual.args[actual.args.index("--json-output") + 1])
        marker = report.parent / "fault-marker"
        if not marker.is_file() or marker.read_text(encoding="utf-8") != mode:
            return False
        findings = json.loads(report.read_text(encoding="utf-8"))["scan"]["findings"]
        return [row["symbol"] for row in findings if row["code"] == "QG056"] == symbols
