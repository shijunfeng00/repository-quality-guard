"""为测试域的候选基线比较提供真实 Git 与声明式 Profile 输入。"""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory


_ROOT = Path(__file__).resolve().parents[1]
QUALITY_CLAIM_TEST_CASES = tuple(
    json.loads(
        (
            _ROOT / "test_support/fixtures/quality_claim_test_domain/cases.json"
        ).read_text(encoding="utf-8")
    )
)


@contextmanager
def quality_claim_test_domain_input(case):
    """只准备独立基线、工作区与 CLI 参数；Audit 仍由 TestUnit 执行。

    Args:
        case: 冻结的历史或新增测试域候选输入及独立预期。

    Yields:
        subprocess.run 所需实参与关键字参数。
    """
    with TemporaryDirectory(prefix="rqg-claim-test-domain-") as directory:
        root = Path(directory)
        project = root / "project"
        source = project / case["path"]
        source.parent.mkdir(parents=True)
        source.write_text(case["before"], encoding="utf-8")
        for arguments in (
            ("init", "-q"),
            ("add", case["path"]),
            (
                "-c",
                "user.name=RQG Test Domain",
                "-c",
                "user.email=rqg-test-domain@example.invalid",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "-qm",
                "固定测试域基线",
            ),
        ):
            subprocess.run(
                ("git", *arguments), cwd=project, check=True, capture_output=True
            )
        source.write_text(case["after"], encoding="utf-8")
        profile = root / "profile"
        profile.mkdir()
        (profile / "profile.json").write_text(
            json.dumps(
                {
                    "schema": "repository-quality-guard/profile-v1",
                    "name": "quality-claim-test-domain",
                    "version": "1",
                    "nonblocking_paths": [case["path"]],
                    "test_baseline_passthrough_paths": [case["path"]],
                }
            ),
            encoding="utf-8",
        )
        environment = os.environ.copy()
        environment["REPO_QUALITY_GUARD_CACHE_DIR"] = str(root / "cache")
        command = [
            sys.executable,
            str(_ROOT / "scripts/quality_guard.py"),
            "audit",
            str(project),
            "--diff-base",
            "HEAD",
            "--profile",
            str(profile),
            "--report-output",
            str(root / "audit.md"),
            "--json-output",
            str(root / "audit.json"),
        ]
        try:
            yield (
                (command,),
                {
                    "cwd": str(_ROOT),
                    "env": environment,
                    "capture_output": True,
                    "text": True,
                    "check": False,
                },
            )
        finally:
            artifacts = os.getenv("RQG_CLAIM_TEST_DOMAIN_ARTIFACT_DIR")
            if artifacts:
                destination = Path(artifacts) / case["id"]
                destination.mkdir(parents=True, exist_ok=True)
                for path in root.iterdir():
                    if path.is_file():
                        shutil.copy2(path, destination / path.name)
                shutil.copy2(source, destination / "tracing.py")
