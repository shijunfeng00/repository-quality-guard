"""准备被 Git 忽略的模型配置和独立 Audit 缓存输入。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


def audit_model_cache_inputs(mode: str):
    """只创建仓库并切换配置，公开 Audit 由 TestUnit 逐步启动。"""
    command = Path(__file__).resolve().parents[1] / "scripts" / "quality_guard.py"
    with TemporaryDirectory(prefix="rqg-model-cache-") as directory:
        temporary = Path(directory)
        root = temporary / "repo"
        root.mkdir()
        (root / "sample.py").write_text(
            "def entry():\n    return 1\n", encoding="utf-8"
        )
        (root / ".gitignore").write_text(".bifrost/\n", encoding="utf-8")
        config = root / ".bifrost" / "packs.json"
        config.parent.mkdir()
        valid = json.dumps({"schema_version": 1, "ecosystems": ["python"]})
        invalid = json.dumps({"schema_version": 999, "ecosystems": ["python"]})
        config.write_text(valid, encoding="utf-8")
        for args in (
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
                "model cache fixture",
            ),
        ):
            subprocess.run(("git", *args), cwd=root, check=True, capture_output=True)
        steps = {
            "unchanged": (valid, valid),
            "invalid_after_cached": (valid, valid, invalid),
            "restore_after_rejection": (valid, invalid, valid),
        }[mode]
        environment = {
            **os.environ,
            "REPO_QUALITY_GUARD_CACHE_DIR": str(temporary / "cache"),
        }
        for index, content in enumerate(steps):
            config.write_text(content, encoding="utf-8")
            yield (
                (
                    [
                        sys.executable,
                        str(command),
                        "audit",
                        str(root),
                        "--diff-base",
                        "HEAD",
                        "--json-output",
                        str(temporary / f"audit-{index}.json"),
                        "--report-output",
                        str(temporary / f"audit-{index}.md"),
                    ],
                ),
                {
                    "capture_output": True,
                    "text": True,
                    "check": False,
                    "env": environment,
                    "timeout": 90,
                },
            )
