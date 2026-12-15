"""只准备原生认证项目与原有 Git 输入；不执行 Graph/Audit 或返回判定。"""

from __future__ import annotations

from contextlib import contextmanager
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from test_support.checked_task_fixture import checked_task_source


@contextmanager
def checked_task_policy_project(case: str):
    """只提交原始 app 源码。

    Args:
        case: 固定的 Task 场景名称。

    Yields:
        临时项目根；生产 Audit 由标准 Case 的真实 CLI 入口执行。
    """
    with TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "app").mkdir()
        (root / "app/sample.py").write_text(checked_task_source(case), encoding="utf-8")
        for args in (
            ("init", "-q"),
            ("add", "app/sample.py"),
            (
                "-c",
                "user.name=RQG Fixture",
                "-c",
                "user.email=rqg-fixture@example.invalid",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "-qm",
                "checked Task helper fixture",
            ),
        ):
            subprocess.run(("git", *args), cwd=root, check=True, capture_output=True)
        yield root
