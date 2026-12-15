"""公开批量审计必须完整交付每个并发请求的真实扫描结果。"""

from __future__ import annotations

import io
import json
import os
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from rqgtest import CaseConfig, TestCase

from scripts.quality_guard import main


class ConcurrentAuditResultsRemainReadableCase(TestCase):
    """连续批次保持生产并发设置，每个目标的正反例 Finding 都必须完整可读。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return main

    def get_input_data(self):
        swallowed = (
            "def sample():\n"
            "    try:\n"
            "        work()\n"
            "    except ValueError:\n"
            "        pass\n"
        )
        propagated = (
            "def sample():\n"
            "    try:\n"
            "        work()\n"
            "    except Exception as caught:\n"
            '        raise ValueError("broken") from caught\n'
        )
        with tempfile.TemporaryDirectory(prefix="rqg-concurrent-audit-") as directory:
            root = Path(directory)
            targets = []
            for index in range(32):
                case_id = f"target-{index:02d}"
                project = root / case_id
                project.mkdir()
                (project / "sample.py").write_text(
                    swallowed if index % 2 == 0 else propagated,
                    encoding="utf-8",
                )
                targets.append({"id": case_id, "path": str(project)})
            manifest = root / "targets.json"
            manifest.write_text(
                json.dumps(
                    {
                        "schema": "repository-quality-guard/audit-targets-v1",
                        "targets": targets,
                    }
                ),
                encoding="utf-8",
            )
            previous_cache = os.environ.get("REPO_QUALITY_GUARD_CACHE_DIR")
            os.environ["REPO_QUALITY_GUARD_CACHE_DIR"] = str(root / "cache")
            try:
                # 同一公开入口连续接收批次；不改 worker 数，也不替换进程/扫描器。
                for _ in range(3):
                    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                        yield (
                            (
                                [
                                    "audit",
                                    "--targets-manifest",
                                    str(manifest),
                                    "--json-output",
                                    str(root / "findings.json"),
                                    "--report-output",
                                    str(root / "findings.md"),
                                ],
                            ),
                            {},
                        )
            finally:
                if previous_cache is None:
                    del os.environ["REPO_QUALITY_GUARD_CACHE_DIR"]
                else:
                    os.environ["REPO_QUALITY_GUARD_CACHE_DIR"] = previous_cache

    def get_output_data(self):
        for _ in range(3):
            yield {
                f"target-{index:02d}": {"QG007"} if index % 2 == 0 else set()
                for index in range(32)
            }

    def equals(self, expected, actual):
        if actual not in {0, 3}:
            return False
        root = Path(os.environ["REPO_QUALITY_GUARD_CACHE_DIR"]).parent
        report = json.loads((root / "findings.json").read_text(encoding="utf-8"))
        if not (report["schema"] == "repository-quality-guard/scan-report-batch-v1"):
            return False
        if not (report["summary"]["targets"] == len(expected)):
            return False
        if not (report["summary"]["parallelism"]["workers"] > 1):
            return False
        observed = {}
        for result in report["results"]:
            if not (result["id"] not in observed):
                return False
            observed[result["id"]] = {
                finding["code"]
                for finding in result["scan"]["findings"]
                if finding["code"] == "QG007"
            }
        return observed == expected
