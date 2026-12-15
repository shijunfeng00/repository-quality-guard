"""配置权威的真实历史正反、合法请求消费与独立控制进入公开审计。"""

import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase

# 独立需求：单值配置、多个档位配置、请求自定义字段允许与否必须分别裁决。
from test_support.audit_case_inputs import configuration_authority_inputs as inputs


class ConfigurationAuthorityCase(TestCase):
    """经正式公开启动器检验真实历史与独立源码的报告合同。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        ROOT = Path(__file__).resolve().parents[1]

        for _, sources in inputs():
            with TemporaryDirectory(prefix="rqg-config-authority-") as directory:
                work = Path(directory)
                project = work / "project"
                for relative, raw in sources.items():
                    target = project / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(raw)
                yield (
                    (
                        [
                            sys.executable,
                            str(ROOT / "scripts/quality_guard.py"),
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
        for label, _ in inputs():
            yield label

    def equals(self, expected, actual):
        def compare_report(label, document):
            """检查精确候选及源锚，不以零 Finding 单独证明业务正确性。"""
            findings = document["scan"]["findings"]
            rows = [
                row
                for row in findings
                if row["code"] == "QG145"
                and row["evidence"].get("semantic_review_kind")
                == "configuration_authority_review"
            ]
            positive = label in {
                "fixed_before",
                "independent",
                "partial_guard",
                "mode_reassigned",
            }
            if not positive:
                return not rows
            if len(rows) != 1:
                return False
            row = rows[0]
            evidence = row["evidence"]
            contract = evidence["configuration_authority_contract"]
            if not (
                evidence["quality_claim"] == "UNRESOLVED"
                and evidence["semantic_review_required"] is True
                and evidence["parameter_removal"] == "NOT_PROVEN"
                and evidence["configuration_authority"] == "UNKNOWN"
            ):
                return False
            if label == "fixed_before":
                return (
                    row["symbol"] == "ImageProcessor.apply_precision"
                    and row["line"] == 213
                    and contract["producer"]
                    == "llm.image.ImageProcessor._processor_kwargs"
                    and contract["startup_owner"]
                    == "llm.image.ImageProcessor.startup_overrides"
                    and contract["normalizer"]
                    == "llm.image.ImageProcessor._resolve_budgets"
                    and contract["uniform_keys"] == ["high", "low", "mid"]
                    and contract["request_field"] == "mm_processor_kwargs"
                    and [
                        contract[k]
                        for k in (
                            "derive_line",
                            "read_line",
                            "copy_line",
                            "update_line",
                            "write_line",
                        )
                    ]
                    == [203, 205, 211, 212, 213]
                )
            return (
                row["symbol"] == "ExportOptions.transform"
                and contract["uniform_keys"] == ["large", "small"]
                and contract["request_field"] == "options"
                and contract["producer"].endswith(".produce")
            )

        if actual.returncode not in {0, 3}:
            return False
        path = Path(actual.args[actual.args.index("--json-output") + 1])
        return compare_report(expected, json.loads(path.read_text()))
