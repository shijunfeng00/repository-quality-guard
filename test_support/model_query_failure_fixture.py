"""通过独立 JSONL 对端准备审计缓存的执行失败输入，不模拟原生证明。"""

from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch


_GRAPH_PEER = r"""
import hashlib
import json
from pathlib import Path
import sys

control = Path(__file__).with_suffix(".state")
root = Path(sys.argv[sys.argv.index("--repo") + 1])
if sys.argv[1] == "model-inputs":
    print(json.dumps({
        "schema": "rqg.graph.model-inputs.v1",
        "repository": str(root.resolve()),
        "catalog_root": str(root / ".bifrost" / "catalog"),
        "catalog_present": True,
    }))
    raise SystemExit(0)
source_digest = hashlib.sha256((root / "sample.py").read_bytes()).hexdigest()
for line in sys.stdin:
    request = json.loads(line)
    mode = control.read_text(encoding="utf-8")
    document = {
        "schema": "rqg.graph.declarations.v1",
        "status": "complete" if mode == "complete" else "partial",
        "source_snapshot": {"sha256": source_digest, "files": 1},
        "provider_run": {
            "sha256": "8" * 64,
            "query_scope": "declarations:language:python",
            "semantic_model_sha256": "7" * 64,
            "termination": {"status": "complete"},
        },
        "declarations": [],
        "omissions": [],
        "diagnostics": [],
        "workspace": {"files_total": 1, "files_queried": 1},
        "files": [{"path": "sample.py", "language": "python", "status": "complete"}],
    }
    if mode == "query_stopped":
        document["query_stopped"] = True
    elif mode == "query_budget":
        document["query_termination"] = {"status": "budget_exhausted"}
    elif mode == "provider_cancelled":
        document["provider_run"]["termination"] = {"status": "cancelled"}
    elif mode == "provider_panic":
        document["provider_panics"] = [{"reason": "independent transport failure"}]
    elif mode not in {"complete", "open"}:
        raise RuntimeError("unknown fixture mode")
    print(json.dumps({"schema": "rqg.graph.session.v1", "id": request["id"], "result": document}), flush=True)
"""


def audit_model_query_failure_inputs():
    """准备同一真实审计缓存的成功、停止、取消、panic 与恢复序列。

    Yields:
        公开 Audit 启动器的参数。源文件、CLI 字节和模型身份始终相同，
        只有独立协议对端的执行状态改变；正式扫描、缓存和报告均实际运行。
    """
    with TemporaryDirectory(prefix="rqg-model-query-failure-") as directory:
        temporary = Path(directory)
        root = temporary / "project"
        root.mkdir()
        (root / "sample.py").write_text("value = 1\n", encoding="utf-8")
        (root / ".gitignore").write_text(".bifrost/\n", encoding="utf-8")
        (root / ".bifrost").mkdir()
        (root / ".bifrost" / "packs.json").write_text(
            '{"schema_version": 1, "ecosystems": ["python"]}\n', encoding="utf-8"
        )
        for arguments in (
            ("init", "-q"),
            ("add", "sample.py", ".gitignore"),
            (
                "-c",
                "user.name=RQG Fixture",
                "-c",
                "user.email=rqg-fixture@example.invalid",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "-qm",
                "cache fixture",
            ),
        ):
            subprocess.run(
                ("git", *arguments), cwd=root, check=True, capture_output=True
            )
        peer = temporary / "graph-peer.py"
        peer.write_text(f"#!{sys.executable}\n{_GRAPH_PEER}", encoding="utf-8")
        peer.chmod(0o755)
        state = peer.with_suffix(".state")
        environment = {
            "RQG_GRAPH_CLI": str(peer),
            "REPO_QUALITY_GUARD_CACHE_DIR": str(temporary / "cache"),
        }
        with patch.dict(os.environ, environment):
            for index, mode in enumerate(
                (
                    "complete",
                    "complete",
                    "query_stopped",
                    "complete",
                    "query_budget",
                    "complete",
                    "provider_cancelled",
                    "complete",
                    "provider_panic",
                    "open",
                )
            ):
                state.write_text(mode, encoding="utf-8")
                report = temporary / f"audit-{index}.json"
                log = temporary / f"audit-{index}.log"
                with (
                    patch.dict(
                        os.environ,
                        {
                            "RQG_MODEL_QUERY_REPORT": str(report),
                            "RQG_MODEL_QUERY_LOG": str(log),
                        },
                    ),
                    log.open("w", encoding="utf-8", buffering=1) as stream,
                    redirect_stdout(stream),
                    redirect_stderr(stream),
                ):
                    yield [
                        "audit",
                        str(root),
                        "--diff-base",
                        "HEAD",
                        "--json-output",
                        str(report),
                        "--report-output",
                        str(temporary / f"audit-{index}.md"),
                    ]
