"""为结构候选与确定违约提供独立 Git 输入；实际审计由 TestUnit 执行。"""

from contextlib import contextmanager
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory


CLAIM_SCENARIOS = (
    ("setdefault", "QG012"),
    ("pop", "QG025"),
    ("projection", "QG153"),
    ("required", "QG157"),
)

_MAPPING = '''"""调用方提供键值映射，具体键是否必需尚无独立合同。"""


def consume(payload: dict[str, int], key: str) -> int:
    """处理调用方指定的字段。

    Args:
        payload: 调用方持有的可变映射。
        key: 本次操作的字段。

    Returns:
        字段对应的数值。
    """
'''

_PROJECTION = '''"""投影是否必要取决于尚未给出的生产者和消费合同。"""


def consume(payload):
    """交付调用方提供的数据。

    Args:
        payload: 来源尚未解析的对象。

    Returns:
        下游需要的数据结构。
    """
'''

_REQUIRED = '''"""必需字段来自明确声明，丢失属于合同错误。"""

from typing import TypedDict


class Payload(TypedDict):
    """金额在每个合法载荷中都必须存在。

    Attributes:
        amount: 允许为零的金额。
    """

    amount: int


def consume(payload: Payload) -> int:
    """读取声明要求存在的金额。

    Args:
        payload: 符合必需字段声明的载荷。

    Returns:
        调用方提供的金额。
    """
'''


@contextmanager
def quality_claim_project(scenario: str, *, repeated: bool = False):
    """准备源码、真实 Git 基线及独立报告目录。

    Args:
        scenario: 已冻结的结构候选或必需字段违约场景。
        repeated: 以一个真实 pop 候选作为历史基线。

    Yields:
        临时根目录、工作区源码文件及首次待审源码；不执行 Audit 或 Verify。
    """
    if scenario == "projection":
        before = _PROJECTION + "    return payload\n"
        after = _PROJECTION + (
            '    return {"left": payload.get("left"), "right": payload.get("right"), "middle": payload.get("middle")}\n'
        )
    elif scenario == "required":
        before = _REQUIRED + '    return payload["amount"]\n'
        after = _REQUIRED + (
            '    return payload["amount"] if "amount" in payload else 0\n'
        )
    else:
        before = _MAPPING + "    return payload[key]\n"
        after = _MAPPING + f"    return payload.{scenario}(key, 0)\n"
    if repeated:
        before = after
        after = after.replace(
            "    return payload.pop",
            "    # 本轮只移动观察位置。\n    return payload.pop",
        )
    with TemporaryDirectory(prefix="rqg-quality-claim-") as directory:
        root = Path(directory)
        project = root / "project"
        project.mkdir()
        source = project / "sample.py"
        source.write_text(before, encoding="utf-8")
        for arguments in (
            ("init", "-q"),
            ("add", "sample.py"),
            (
                "-c",
                "user.name=RQG Claim Fixture",
                "-c",
                "user.email=rqg-claim@example.invalid",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "-qm",
                "固定独立合同输入",
            ),
        ):
            subprocess.run(
                ("git", *arguments), cwd=project, check=True, capture_output=True
            )
        source.write_text(after, encoding="utf-8")
        try:
            yield root, source, after
        finally:
            artifacts = os.getenv("RQG_CLAIM_ARTIFACT_DIR")
            if artifacts:
                destination = Path(artifacts) / (
                    "multiplicity" if repeated else scenario
                )
                destination.mkdir(parents=True, exist_ok=True)
                for path in root.iterdir():
                    if path.is_file():
                        shutil.copy2(path, destination / path.name)
                shutil.copy2(source, destination / "sample.py")


def quality_claim_command(root: Path, operation: str, label: str = "audit"):
    """生成正式启动器参数并为本场景隔离缓存。

    Args:
        root: 输入项目与报告的共同临时父目录。
        operation: 公开 audit 或 verify 命令。
        label: 本轮报告文件名，允许连续修改保留每次原始输出。

    Returns:
        subprocess.run 所需的参数与关键字参数；执行仍由 TestUnit 负责。
    """
    runtime = Path(__file__).resolve().parents[1]
    arguments = [
        sys.executable,
        str(runtime / "scripts/quality_guard.py"),
        operation,
        str(root / "project"),
        "--diff-base",
        "HEAD",
        "--report-output",
        str(root / f"{label}.md"),
    ]
    if operation == "audit":
        arguments.extend(["--json-output", str(root / f"{label}.json")])
    environment = os.environ.copy()
    environment["REPO_QUALITY_GUARD_CACHE_DIR"] = str(root / "cache")
    return (
        (arguments,),
        {
            "cwd": str(runtime),
            "env": environment,
            "capture_output": True,
            "text": True,
            "check": False,
        },
    )
