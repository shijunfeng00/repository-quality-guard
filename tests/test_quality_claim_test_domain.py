"""公开 Audit 保持 Profile 测试域的历史与新增候选分账。"""

import json
from pathlib import Path
import re
import subprocess

from rqgtest import CaseConfig, TestCase
from test_support.quality_claim_test_domain_inputs import (
    QUALITY_CLAIM_TEST_CASES,
    quality_claim_test_domain_input,
)


class QualityClaimTestDomainCase(TestCase):
    """测试基线不因生产 SEM 分流而遗失历史指纹，真正新增仍独立披露。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        for case in QUALITY_CLAIM_TEST_CASES:
            with quality_claim_test_domain_input(case) as command:
                yield command

    def get_output_data(self):
        for case in QUALITY_CLAIM_TEST_CASES:
            yield case["code"], case["historical"]

    def equals(self, expected, actual):
        code, historical = expected
        path = Path(actual.args[actual.args.index("--json-output") + 1])
        path.with_suffix(".stdout").write_text(actual.stdout, encoding="utf-8")
        path.with_suffix(".stderr").write_text(actual.stderr, encoding="utf-8")
        if actual.returncode != 3 or not path.is_file():
            return False
        document = json.loads(path.read_text(encoding="utf-8"))
        report = document["scan"]
        current = [item for item in report["test_findings"] if item["code"] == code]
        baseline = report["test_summary"]["baseline"]
        markdown = path.with_suffix(".md").read_text(encoding="utf-8")
        if len(current) != 1 or baseline is None:
            return False
        finding = current[0]
        previous = baseline["finding_severities"].get(finding["fingerprint"])
        return (
            document["target"]["git_repository"]
            and document["audit"]["mode"] == "normal"
            and document["audit"]["status"] == "UNVERIFIED"
            and report["test_summary"]["files_scanned"] == 1
            and finding["path"] == "tools/tracing.py"
            and finding["severity"] == "warning"
            and previous == ("warning" if historical else None)
            and not any(item["code"] in {code, "QG179"} for item in report["findings"])
            and "tool_status: ACCEPT" in markdown
            and code in markdown
            and not re.search(rf"^\| SEM-[0-9a-f]{{10}} \| `{code}` \|", markdown, re.M)
        )
