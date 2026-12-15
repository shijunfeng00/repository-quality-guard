"""公开 Audit 的异常出口、消费方式与真实修复对照。"""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase


class FailureConsumerContractCase(TestCase):
    """使用独立需求模型和冻结历史源码核对失败证据，而非内部实现。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """由正式 Runner 执行公开启动器。"""
        return subprocess.run

    def get_input_data(self):
        """固定源码身份，各 Case 使用独立项目与缓存。"""
        root = Path(__file__).resolve().parents[1]
        fixtures = root / "test_support/fixtures/failure_consumer"
        origins = json.loads((fixtures / "sources.json").read_text(encoding="utf-8"))
        for role in ("sample", "before", "after"):
            if role == "sample":
                source = (fixtures / "contracts.py.txt").read_bytes()
                relative = "sample.py"
            else:
                origin = origins[role]
                source = (fixtures / origin["fixture"]).read_bytes()
                if hashlib.sha256(source).hexdigest() != origin["sha256"]:
                    raise ValueError("真实异常源码身份不一致")
                relative = origins["path"]
            with TemporaryDirectory(prefix="rqg-failure-") as directory:
                work = Path(directory)
                project = work / "project"
                path = project / relative
                path.parent.mkdir(parents=True)
                path.write_bytes(source)
                yield (
                    (
                        [
                            sys.executable,
                            str(root / "scripts/quality_guard.py"),
                            "audit",
                            str(project),
                            "--json-output",
                            str(work / "audit.json"),
                            "--report-output",
                            str(work / "audit.md"),
                        ],
                    ),
                    {
                        "env": dict(
                            os.environ, REPO_QUALITY_GUARD_CACHE_DIR=str(work / "cache")
                        ),
                        "capture_output": True,
                        "text": True,
                        "check": False,
                    },
                )

    def get_output_data(self):
        """独立规定合法控制、失败消费及历史修复的验收行为。"""
        yield "sample"
        yield "before"
        yield "after"

    def equals(self, expected, actual):
        """核对公开报告中的具体语义，不将未知业务义务判成已证缺陷。"""
        if actual.returncode not in {0, 3}:
            print(actual.stderr)
            return False
        path = Path(actual.args[actual.args.index("--json-output") + 1])
        findings = json.loads(path.read_text(encoding="utf-8"))["scan"]["findings"]
        rows = [
            row
            for row in findings
            if row["code"] in {"QG007", "QG048", "QG214", "QG215"}
        ]
        if expected == "sample":
            by_code = {row["code"]: row for row in rows}
            if len(rows) != 4 or set(by_code) != {"QG007", "QG048", "QG214", "QG215"}:
                return False
            contracts = {
                key: row["evidence"]["failure_consumer_contract"]
                for key, row in by_code.items()
            }
            if any(
                item["business_failure_obligation"] != "UNKNOWN"
                for item in contracts.values()
            ):
                return False
            fallback = contracts["QG214"]
            return (
                fallback["owner"] == "sample._fallback"
                and fallback["outcomes"] == ["return"]
                and {
                    call["symbol"].split(".")[-1]: call["consumption"]
                    for call in fallback["call_sites"]
                }
                == {
                    "discard": "DISCARDED",
                    "forward": "RETURNED",
                    "assign": "ASSIGNED",
                    "condition": "CONDITION",
                }
                and contracts["QG007"]["issue_group"]
                == contracts["QG215"]["issue_group"]
                and all(
                    contracts[code]["outcomes"] == ["fallthrough"]
                    and any(
                        'logging.info("producer finished")' in statement["source"]
                        for statement in contracts[code]["post_handler_statements"]
                    )
                    for code in ("QG007", "QG048", "QG215")
                )
                and contracts["QG048"]["owner"] == "sample._logged_continue"
            )
        if expected == "after":
            return not any("ingest_from_bulk_ndjson" in row["symbol"] for row in rows)
        # 原独立 Oracle：refresh 丢失一次故障；007 为主，215 为重叠证据。
        relevant = []
        for row in rows:
            item = row["evidence"].get("failure_consumer_contract", {})
            if "ingest_from_bulk_ndjson" in row["symbol"] and any(
                "KG ingest 完成" in statement["source"]
                for statement in item.get("post_handler_statements", [])
            ):
                relevant.append((row["code"], item))
        return (
            len(relevant) == 2
            and {code for code, _ in relevant} == {"QG007", "QG215"}
            and len({item["issue_group"] for _, item in relevant}) == 1
            and all(
                item["outcomes"] == ["fallthrough"]
                and item["business_failure_obligation"] == "UNKNOWN"
                for _, item in relevant
            )
        )
