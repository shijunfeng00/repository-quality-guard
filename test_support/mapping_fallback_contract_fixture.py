"""为必需字段和普通查询合同准备真实 normal 模式 Git 修订。"""

from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


_REQUIRED = '''from typing import TypedDict

class Payload(TypedDict):
    """生产者合同要求金额字段存在，零也是合法金额。"""
    amount: int

'''

_EXPRESSION = "    return payload['amount'] if 'amount' in payload else 0\n"
_ASSIGNMENT = (
    "    if 'amount' in payload:\n"
    "        result = payload['amount']\n"
    "    else:\n"
    "        result = 0\n"
    "    return result\n"
)
_EXCEPTION = (
    "    try:\n"
    "        result = payload['amount']\n"
    "    except KeyError:\n"
    "        result = 0\n"
    "    return result\n"
)


@contextmanager
def mapping_fallback_audit_input(mode: str):
    """只准备公开审计的输入，执行由正式 TestUnit 负责。

    Args:
        mode: 独立编写的必需、可选或未知字段合同。

    Yields:
        带真实 Git 基线及函数体变化的 normal 模式参数。本 Case 验证源码合同，
        Graph 工具在此输入边界不可用，不伪造原生回应或计作原生能力验收。
    """
    header = _REQUIRED
    annotation = ": Payload"
    prefix = ""
    body = {
        "required_assignment": _ASSIGNMENT,
        "required_exception": _EXCEPTION,
        "cache_assignment": _ASSIGNMENT,
        "cache_exception": _EXCEPTION,
    }.get(mode, _EXPRESSION)
    if mode.startswith("cache_"):
        header = (
            "def produce() -> dict[str, int]:\n"
            '    """空查询缓存是合法的生产者结果。"""\n'
            "    return {}\n\n"
        )
        annotation = ": dict[str, int]"
    elif mode == "optional_member":
        header = _REQUIRED.replace(
            "import TypedDict", "import NotRequired, TypedDict"
        ).replace("amount: int", "amount: NotRequired[int]")
    elif mode == "optional_total":
        header = _REQUIRED.replace(
            "Payload(TypedDict)", "Payload(TypedDict, total=False)"
        )
    elif mode == "required_marker":
        header = (
            _REQUIRED.replace("import TypedDict", "import Required, TypedDict")
            .replace("Payload(TypedDict)", "Payload(TypedDict, total=False)")
            .replace("amount: int", "amount: Required[int]")
        )
    elif mode == "unknown_owner":
        header = ""
        annotation = ""
    elif mode == "rebound":
        prefix = "    payload = {}\n"
    elif mode == "foreign_owner":
        header = _REQUIRED.replace("from typing import", "from external_schema import")
    elif mode == "nested_attribute":
        body = _EXPRESSION.replace("payload", "payload.details")
    elif mode == "established_guard":
        prefix = "    if 'amount' not in payload:\n        raise KeyError('amount')\n"
    function = (
        f"def consume(payload{annotation}) -> int:\n"
        '    """读取合同金额，或处理合同明确允许的未命中。"""\n'
    )
    before = header + function + prefix + "    return payload['amount']\n"
    after = header + function + prefix + body
    if mode == "required_self_field":
        owner = (
            "class Owner:\n"
            '    """在完整生命周期内拥有必需字段载荷。"""\n'
            "    def __init__(self, payload: Payload):\n"
            '        """保存生产者提供的完整值。"""\n'
            "        self.payload: Payload = payload\n\n"
            "    def consume(self) -> int:\n"
            '        """读取必需金额字段。"""\n'
        )
        before = header + owner + "        return self.payload['amount']\n"
        after = header + owner + "    " + _EXPRESSION.replace("payload", "self.payload")
    with TemporaryDirectory(prefix="rqg-mapping-fallback-contract-") as directory:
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
                "user.name=RQG Fixture",
                "-c",
                "user.email=rqg-fixture@example.invalid",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "-qm",
                "authored mapping contract",
            ),
        ):
            subprocess.run(
                ("git", *arguments), cwd=project, check=True, capture_output=True
            )
        source.write_text(after, encoding="utf-8")
        arguments = [
            sys.executable,
            str(Path(__file__).resolve().parents[1] / "scripts/quality_guard.py"),
            "audit",
            str(project),
            "--diff-base",
            "HEAD",
            "--json-output",
            str(root / "audit.json"),
            "--report-output",
            str(root / "audit.md"),
        ]
        previous = os.environ.get("RQG_GRAPH_CLI")
        os.environ["RQG_GRAPH_CLI"] = str(root / "unavailable-native-graph")
        try:
            yield arguments
        finally:
            if previous is None:
                os.environ.pop("RQG_GRAPH_CLI", None)
            else:
                os.environ["RQG_GRAPH_CLI"] = previous
