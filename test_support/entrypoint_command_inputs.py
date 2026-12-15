"""准备 QG245 入口身份的独立源码输入，不执行其中的 Case。"""

from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory


COMMAND_IDENTITY_MODES = (
    "production_direct",
    "production_git_setup",
    "launcher_same_command",
    "launcher_git_setup",
    "launcher_yield_only",
)
REPORT_ENVIRONMENT = "RQG_ENTRYPOINT_IDENTITY_REPORT"


def command_identity_source(mode: str) -> str:
    """按固定身份关系构造五份可审阅输入，预期值由 Case 独立声明。"""
    selections = {
        "production_direct": ("audit", 'audit("sample")'),
        "production_git_setup": (
            "audit", 'subprocess.run(["git", "init", "-q"], check=True)'
        ),
        "launcher_same_command": (
            "subprocess.run",
            'subprocess.run(["python", "quality_guard.py", "audit", "sample"], check=False)',
        ),
        "launcher_git_setup": (
            "subprocess.run", 'subprocess.run(["git", "init", "-q"], check=True)'
        ),
        "launcher_yield_only": ("subprocess.run", "pass"),
    }
    entry, preparation = selections[mode]
    return (
        '"""仅作为被审计数据，不实际执行此文件中的命令。"""\n\n'
        "import subprocess\n"
        "from rqgtest import TestCase\n"
        "from app import audit\n\n"
        "class CommandCase(TestCase):\n"
        '    """核对入口与准备阶段调用的来源身份。"""\n\n'
        "    def get_enterpoint(self):\n"
        f"        return {entry}\n\n"
        "    def get_input_data(self):\n"
        f"        {preparation}\n"
        '        yield ((["python", "quality_guard.py", "audit", "sample"],), {})\n\n'
        "    def get_output_data(self):\n"
        "        yield 0\n\n"
        "    def equals(self, expected, actual):\n"
        "        return expected == actual\n"
    )


@contextmanager
def command_identity_project(mode: str):
    """提供独立 Git 根及报告位置；退出后恢复原来的观察位置。"""
    previous = os.environ.get(REPORT_ENVIRONMENT)
    with TemporaryDirectory(prefix="rqg-entrypoint-command-") as directory:
        root = Path(directory)
        (root / "tests").mkdir()
        (root / "app.py").write_text(
            '"""本仓公开入口的固定输入。"""\n\n'
            "def audit(path: str) -> int:\n"
            '    """返回公开输入的长度。"""\n'
            "    return len(path)\n",
            encoding="utf-8",
        )
        (root / "tests/test_command.py").write_text(
            command_identity_source(mode), encoding="utf-8"
        )
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        os.environ[REPORT_ENVIRONMENT] = str(root / "audit.md")
        try:
            yield root
        finally:
            if previous is None:
                del os.environ[REPORT_ENVIRONMENT]
            else:
                os.environ[REPORT_ENVIRONMENT] = previous
