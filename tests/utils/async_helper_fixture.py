"""固定异步 helper 场景：独立输入区分局部交付与未经认证的 Task 执行。"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory


ASYNC_DELIVERY_BODIES = {
    "await": "return await _leaf(value)",
    "alias": "pending = _leaf(value)\n    alias = pending\n    return await alias",
    "returned": "return _leaf(value)",
    "unconsumed": "_leaf(value)\n    return value",
    "rebound": "pending = _leaf(value)\n    pending = None\n    return pending",
    "fake_task": "return create_task(_leaf(value))",
    "unactivated_task": "task = asyncio.create_task(_leaf(value))\n    return await task",
    "unactivated_cancel": "task = asyncio.create_task(_leaf(value))\n    task.cancel()\n    return await task",
}


def async_helper_source(mode: str) -> str:
    """返回独立场景的固定源码，不以 Task 拼写推导运行时身份。

    Args:
        mode: 已声明的协程使用场景。

    Returns:
        五个 helper 与公开入口组成的完整 Python 源码。
    """
    return (
        "import asyncio\n\n"
        "def create_task(pending):\n    return 0\n\n"
        "async def _leaf(value):\n    return value + 1\n\n"
        f"async def _middle(value):\n    {ASYNC_DELIVERY_BODIES[mode]}\n\n"
        "async def _root(value):\n    return await _middle(value)\n\n"
        "async def _aux_0(value):\n    return value + 2\n\n"
        "async def _aux_1(value):\n    return value + 3\n\n"
        "async def entry(value):\n"
        "    result = await _root(value)\n"
        "    return result + await _aux_0(value) + await _aux_1(value)\n"
    )


@contextmanager
def async_helper_project(mode: str) -> Iterator[Path]:
    """准备固定 Git 基线，供 TestUnit 独占执行公开 Audit 命令。

    Args:
        mode: 决定源码内容的独立场景，和 async_helper_source 共用输入。

    Yields:
        已提交 sample.py 的临时仓库；Case 完成比较后清理。
    """
    with TemporaryDirectory(prefix=f"rqg-async-helper-{mode}-") as directory:
        root = Path(directory)
        (root / "sample.py").write_text(async_helper_source(mode), encoding="utf-8")
        for args in (
            ("init", "-q"),
            ("add", "sample.py"),
            (
                "-c",
                "user.name=RQG Fixture",
                "-c",
                "user.email=rqg-fixture@example.invalid",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "-qm",
                "async delivery fixture",
            ),
        ):
            subprocess.run(("git", *args), cwd=root, check=True, capture_output=True)
        yield root
