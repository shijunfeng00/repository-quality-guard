"""公开 Evidence 的真实默认值绑定、局部引用闭合与未知边界。"""

import argparse
import hashlib
import io
import json
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase

from runtime.src.evidence_lookup import add_arguments, execute_query


class DefaultContractEvidenceCase(TestCase):
    """固定真实 RAG/Agent 输入及独立边界经正式 evidence 参数查询验收。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return execute_query

    def get_input_data(self):
        fixtures = (
            Path(__file__).resolve().parents[1]
            / "test_support/fixtures/default_contract"
        )
        for item in json.loads((fixtures / "cases.json").read_text()):
            source = (
                (fixtures / item["source_artifact"]).read_text()
                if "source_artifact" in item
                else item["source"]
            )
            with TemporaryDirectory(prefix="rqg-default-contract-") as directory:
                root = Path(directory)
                relative = item.get("path", "sample.py")
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(source)
                parser = argparse.ArgumentParser()
                add_arguments(parser)
                arguments = parser.parse_args(
                    [
                        "--repo",
                        directory,
                        "--file",
                        relative,
                        "--symbol",
                        item.get("symbol", "local"),
                        "--contract-evidence",
                        "--max-edges",
                        str(item.get("max_calls", 40)),
                    ]
                )
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    yield ((arguments,), {})

    def get_output_data(self):
        fixtures = (
            Path(__file__).resolve().parents[1]
            / "test_support/fixtures/default_contract"
        )
        for item in json.loads((fixtures / "cases.json").read_text()):
            source = (
                (fixtures / item["source_artifact"]).read_text()
                if "source_artifact" in item
                else item["source"]
            )
            yield item, source

    def equals(self, expected, actual):
        item, source = expected
        if actual != 0:
            return False
        document = json.loads(sys.stdout.getvalue())
        document = document.get("source_parameter_contract", document)
        sha = hashlib.sha256(source.encode()).hexdigest()
        if (
            document["schema"] != "rqg.source.parameter_contract.v1"
            or document["evidence_authority"] != "SOURCE_LEXICAL_BINDING"
            or document["target"]["source_sha256"] != sha
            or item.get("source_sha256", sha) != sha
            or len(document["calls"]) != item["calls"]
            or document["closure"]["status"] != item["closure"]
            or document["closure"]["runtime_dispatch"] != "OPEN_WORLD"
            or document["none_value_domain"] != "SOURCE_BOUND_ARGUMENTS"
            or document["rule_publication"] != "QG247_ENABLED_IN_AUDIT"
            or document["truncated"] != item.get("truncated", False)
        ):
            return False
        if "references" in item and len(document["references"]) != item["references"]:
            return False
        if not set(item.get("reasons", ())).issubset(
            document["closure"]["open_reasons"]
        ):
            return False
        defaults = {row["parameter"]: row for row in document["defaults"]}
        if set(defaults) != set(item["defaults"]):
            return False
        for name, values in item["defaults"].items():
            row = defaults[name]
            if (
                [
                    row["status"],
                    row["explicit_calls"],
                    row["omitted_calls"],
                    row["explicit_none_calls"],
                    row["unknown_calls"],
                ]
                != values
                or row["none_guard_removal"] != "NOT_PROVEN"
                or row["parameter_removal"] != "NOT_PROVEN"
                or not set(item.get("default_reasons", ())).issubset(
                    row["open_reasons"]
                )
            ):
                return False
        if (
            "bindings" in item
            and [row["binding"]["status"] for row in document["calls"]]
            != item["bindings"]
        ):
            return False
        lines = source.encode().splitlines(keepends=True)
        for call in document["calls"]:
            if call["source_sha256"] != sha:
                return False
            for row in call["binding"]["parameters"]:
                if row["binding"] == "default" and row["actuals"]:
                    return False
                for argument in row["actuals"]:
                    span = argument["span"]
                    start = (
                        sum(map(len, lines[: span["line"] - 1])) + span["column"] - 1
                    )
                    end = (
                        sum(map(len, lines[: span["end_line"] - 1]))
                        + span["end_column"]
                        - 1
                    )
                    original = source.encode()[start:end].decode()
                    if original != argument["source"] or (
                        argument["literal_none"] and original != "None"
                    ):
                        return False
        return True
