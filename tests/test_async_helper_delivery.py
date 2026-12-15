"""公开 Audit 保留 helper 门槛，不为未请求的 Task 分析制造回执。"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

from rqgtest import CaseConfig, TestCase

from test_support.async_helper_fixture import (
    ASYNC_DELIVERY_BODIES,
    async_helper_project,
)


class AsyncHelperDeliveryCase(TestCase):
    """原有八种异步用法保留三条 QG 判断，不依赖 Task 查询。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        command = Path(__file__).resolve().parents[1] / "scripts/quality_guard.py"
        for mode in ASYNC_DELIVERY_BODIES:
            with async_helper_project(mode) as root:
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
                            str(root / "audit.json"),
                            "--report-output",
                            str(root / "audit.md"),
                        ],
                    ),
                    {"capture_output": True, "text": True, "check": False},
                )

    def get_output_data(self):
        # 八份源码与 helper 判断不变；调度证据不能替代业务必要性审查。
        for _ in ASYNC_DELIVERY_BODIES:
            yield "sample._leaf"

    def equals(self, expected, actual):
        if actual.returncode not in {0, 3}:
            return False
        path = Path(actual.args[actual.args.index("--json-output") + 1])
        findings = json.loads(path.read_text(encoding="utf-8"))["scan"]["findings"]
        indexed = {(row["code"], row["symbol"]): row for row in findings}
        helper = indexed.get(("QG001", expected))
        owner = indexed.get(("QG013", "module:sample.py"))
        chain = indexed.get(("QG168", "sample._root"))
        if helper is None or owner is None or chain is None:
            return False
        return (
            "async_usage" not in helper["evidence"]
            and "async_usage" not in owner["evidence"]
            and "async_usage" not in chain["evidence"]["usage"]["sample._leaf"]
            and owner["evidence"]["ephemeral_helpers"] == 5
            and chain["evidence"]["chain"]
            == ["sample.entry", "sample._root", "sample._middle", "sample._leaf"]
        )
