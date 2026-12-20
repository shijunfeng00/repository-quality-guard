"""跨进程审计时，参数来源以当前 Git 源码和原生能力为准。"""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase


class ParameterFlowRevalidationCase(TestCase):
    """验证未修改、损坏、等长改写、原生缺失与恢复五种输入边界。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        with TemporaryDirectory() as directory:
            base = Path(directory)
            project = base / "project"
            subprocess.run(["git", "init", "-q", str(project)], check=True)
            cache = base / "derived"
            env = dict(os.environ, REPO_QUALITY_GUARD_CACHE_DIR=str(cache))
            for name in ("alpha", "bravo"):
                (project / f"{name}.py").write_text(
                    f"def {name}(value):\n    link = value\n    return bool(link)\n"
                )
            source = project / "alpha.py"
            stamp = source.stat()
            cmd = [
                sys.executable,
                str(Path(__file__).resolve().parents[1] / "scripts/quality_guard.py"),
                "audit",
                str(project),
                "--mode=ignore-diff",
                "--report-output",
                str(base / "audit.md"),
                "--json-output",
                str(base / "audit.json"),
            ]
            for step in range(6):
                current = env.copy()
                if step == 2:
                    for entry in (cache / "graph-trace").glob("*.json"):
                        entry.write_bytes(b"truncated")
                if step == 3:
                    source.write_text(source.read_text().replace("= value", "= 'abc'"))
                    os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
                if step == 4:
                    current["RQG_GRAPH_CLI"] = str(base / "unavailable")
                yield ((cmd,), {"capture_output": True, "env": current})

    def get_output_data(self):
        yield ["alpha", "bravo"]
        yield ["alpha", "bravo"]
        yield ["alpha", "bravo"]
        yield ["bravo"]
        yield []
        yield ["bravo"]

    def equals(self, expected, actual):
        if actual.returncode not in {0, 3}:
            return False
        scan = json.loads(Path(actual.args[-1]).read_text())["scan"]
        return [
            row["symbol"] for row in scan["findings"] if row["code"] == "QG033"
        ] == expected
