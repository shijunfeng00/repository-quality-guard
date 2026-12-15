"""公开 Audit/Verify 区分未决结构候选与已有合同证明的确定回归。"""

import hashlib
import json
from pathlib import Path
import re
import subprocess

from rqgtest import CaseConfig, TestCase

from test_support.quality_claim_inputs import (
    CLAIM_SCENARIOS,
    quality_claim_command,
    quality_claim_project,
)


class QualityClaimGateCase(TestCase):
    """真实 Git 函数体变化进入各自的语义或质量门禁通道。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        for scenario, _code in CLAIM_SCENARIOS:
            with quality_claim_project(scenario) as (root, _source, _after):
                yield quality_claim_command(root, "audit")
                yield quality_claim_command(root, "verify")

    def get_output_data(self):
        for _scenario, code in CLAIM_SCENARIOS:
            yield code, "audit"
            yield code, "verify"

    def equals(self, expected, actual):
        code, operation = expected
        markdown_path = Path(actual.args[actual.args.index("--report-output") + 1])
        root = markdown_path.parent
        (root / f"{operation}.stdout.txt").write_text(actual.stdout, encoding="utf-8")
        (root / f"{operation}.stderr.txt").write_text(actual.stderr, encoding="utf-8")
        if operation == "verify":
            return (
                actual.returncode == 3
                and "verify REJECT" in actual.stderr
                and "verify ACCEPT" not in actual.stdout
            )
        if actual.returncode != 3 or not markdown_path.is_file():
            return False
        document = json.loads((root / "audit.json").read_text(encoding="utf-8"))
        markdown = markdown_path.read_text(encoding="utf-8")
        scan = document["scan"]
        findings = [row for row in scan["findings"] if row["code"] == code]
        if (
            len(findings) != 1
            or not document["target"]["git_repository"]
            or document["audit"]["mode"] != "normal"
            or document["audit"]["status"] != "UNVERIFIED"
            or scan["baseline"] is None
            or scan["source_manifest"]["files"]["sample.py"]["sha256"]
            != hashlib.sha256((root / "project/sample.py").read_bytes()).hexdigest()
        ):
            return False
        regressions = [
            row
            for finding in scan["findings"]
            if finding["code"] == "QG179"
            for kind in ("introduced", "worsened")
            for row in finding["evidence"][kind]
            if row["code"] == code
        ]
        delta = markdown.split("<!-- RQG:AUTO:BEGIN quality_deltas -->", 1)[1].split(
            "<!-- RQG:AUTO:END quality_deltas -->", 1
        )[0]
        finding = findings[0]
        if code == "QG157":
            return (
                finding["severity"] == "critical"
                and finding["evidence"]["requiredness"] == "REQUIRED"
                and len(regressions) == 1
                and code in delta
            )
        evidence = finding["evidence"]
        semantic = markdown.split("<!-- RQG:AUTO:BEGIN semantic_delta -->", 1)[1].split(
            "<!-- RQG:AUTO:END semantic_delta -->", 1
        )[0]
        ids = re.findall(rf"^\| (SEM-[0-9a-f]{{10}}) \| `{code}` \|", semantic, re.M)
        return (
            finding["severity"] == "warning"
            and evidence.get("quality_claim") == "UNRESOLVED"
            and evidence["semantic_review_required"] is True
            and bool(evidence["semantic_review_kind"])
            and bool(evidence["semantic_review_question"])
            and not regressions
            and code not in delta
            and len(ids) == 1
            and f"| {ids[0]} | PENDING |" in markdown
            and any(ids[0] in issue for issue in document["audit"]["report_issues"])
        )


class QualityClaimIdentityCase(TestCase):
    """行号移动保持 SEM 身份；重复候选由基线多重计数识别真正新增项。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        with quality_claim_project("pop", repeated=True) as (root, source, after):
            yield quality_claim_command(root, "audit", "historical")
            source.write_text("\n\n\n" + after, encoding="utf-8")
            yield quality_claim_command(root, "audit", "moved")
            source.write_text(
                "\n\n\n"
                + after.replace(
                    "return payload.pop(key, 0)",
                    "return payload.pop(key, 0) + payload.pop(key, 0)",
                ),
                encoding="utf-8",
            )
            yield quality_claim_command(root, "audit", "duplicate")
            yield quality_claim_command(root, "verify", "duplicate")

    def get_output_data(self):
        yield "historical", 1, 0
        yield "moved", 1, 0
        yield "duplicate", 2, 1
        yield "verify", 2, 1

    def equals(self, expected, actual):
        label, count, delta_count = expected
        path = Path(actual.args[actual.args.index("--report-output") + 1])
        if label == "verify":
            return actual.returncode == 3 and "verify REJECT" in actual.stderr
        if actual.returncode != 3:
            return False
        document = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
        markdown = path.read_text(encoding="utf-8")
        semantic = markdown.split("<!-- RQG:AUTO:BEGIN semantic_delta -->", 1)[1].split(
            "<!-- RQG:AUTO:END semantic_delta -->", 1
        )[0]
        ids = re.findall(r"^\| (SEM-[0-9a-f]{10}) \| `QG025` \|", semantic, re.M)
        rows = [row for row in document["scan"]["findings"] if row["code"] == "QG025"]
        if (
            len(rows) != count
            or len(set(ids)) != count
            or f"- 本轮 Delta：{delta_count}\n" not in markdown
            or any(row["evidence"].get("quality_claim") != "UNRESOLVED" for row in rows)
            or not all(f"| {identifier} | PENDING |" in markdown for identifier in ids)
        ):
            return False
        if label != "historical":
            previous = (path.parent / "historical.md").read_text(encoding="utf-8")
            prior_ids = set(
                re.findall(r"^\| (SEM-[0-9a-f]{10}) \| `QG025` \|", previous, re.M)
            )
            if not prior_ids.issubset(ids):
                return False
        return True
