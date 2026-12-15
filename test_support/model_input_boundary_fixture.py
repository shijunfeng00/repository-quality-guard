"""独立协议对端在审计指纹边界改变模型输入状态。"""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


_PEER_SOURCE = r"""
import hashlib
import json
from pathlib import Path
import sys

state_path = Path(__file__).with_suffix(".json")
state = json.loads(state_path.read_text())
root = Path(sys.argv[sys.argv.index("--repo") + 1]).resolve()
if sys.argv[1] == "model-inputs":
    step = state["sequence"][state["reads"]]
    state["reads"] += 1
    state_path.write_text(json.dumps(state))
    if step == "error":
        print("invalid schema_version in independent model-inputs peer", file=sys.stderr)
        raise SystemExit(2)
    print(json.dumps({
        "schema": "rqg.graph.model-inputs.v1", "repository": str(root),
        "catalog_root": str(root / "models"), "catalog_present": step == "present",
    }))
    raise SystemExit(0)

state["sessions"] += 1
state_path.write_text(json.dumps(state))
digest = hashlib.sha256((root / "sample.py").read_bytes()).hexdigest()
for line in sys.stdin:
    request = json.loads(line)
    document = {
        "schema": "rqg.graph.declarations.v1", "status": "complete",
        "source_snapshot": {"sha256": digest, "files": 1},
        "provider_run": {"sha256": "8" * 64, "query_scope": "declarations:language:python",
                         "semantic_model_sha256": "7" * 64, "termination": {"status": "complete"}},
        "declarations": [], "omissions": [], "diagnostics": [],
        "workspace": {"files_total": 1, "files_queried": 1},
        "files": [{"path": "sample.py", "language": "python", "status": "complete"}],
    }
    print(json.dumps({"schema": "rqg.graph.session.v1", "id": request["id"], "result": document}), flush=True)
"""


def model_input_boundary_arguments():
    """准备状态序列；TestUnit 负责真正执行公开 Audit。"""
    sequences = (
        ("absent", "absent", "absent"),
        ("absent", "present"),
        ("absent", "absent", "present"),
        ("present", "absent"),
        ("present", "present", "absent"),
        ("error",),
        ("absent", "error"),
        ("absent", "absent", "error"),
    )
    launcher = Path(__file__).resolve().parents[1] / "scripts/quality_guard.py"
    for sequence in sequences:
        with TemporaryDirectory(prefix="rqg-model-boundary-") as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            (project / "sample.py").write_text("value = 1\n", encoding="utf-8")
            for arguments in (
                ("init", "-q"),
                ("add", "sample.py"),
                (
                    "-c",
                    "user.name=RQG Fixture",
                    "-c",
                    "user.email=rqg@example.invalid",
                    "-c",
                    "commit.gpgsign=false",
                    "commit",
                    "-qm",
                    "模型输入边界",
                ),
            ):
                subprocess.run(
                    ("git", *arguments), cwd=project, capture_output=True, check=True
                )
            peer = root / "model-peer.py"
            peer.write_text(f"#!{sys.executable}\n{_PEER_SOURCE}", encoding="utf-8")
            peer.chmod(0o755)
            peer.with_suffix(".json").write_text(
                json.dumps({"sequence": sequence, "reads": 0, "sessions": 0}),
                encoding="utf-8",
            )
            yield (
                (
                    [
                        sys.executable,
                        str(launcher),
                        "audit",
                        str(project),
                        "--diff-base",
                        "HEAD",
                        "--json-output",
                        str(root / "audit.json"),
                        "--report-output",
                        str(root / "audit.md"),
                    ],
                ),
                {
                    "capture_output": True,
                    "text": True,
                    "check": False,
                    "env": {
                        **os.environ,
                        "RQG_GRAPH_CLI": str(peer),
                        "REPO_QUALITY_GUARD_CACHE_DIR": str(root / "cache"),
                    },
                },
            )
