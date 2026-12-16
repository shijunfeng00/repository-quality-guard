"""静态关系条数与原生调用点总量具有独立预算。"""

import argparse
import io
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase
from runtime.src.evidence_lookup import add_arguments, execute_query


class PathBudgetCase(TestCase):
    """大函数的直接调用应保留，后续同级分支不能突破展示预算。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return execute_query

    def get_input_data(self):
        parser = argparse.ArgumentParser()
        add_arguments(parser)
        with TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            (Path(tmp) / "large.ts").write_text(
                "export function terms(query: string) { return query; }\n"
                "export function search(q: string) {\n if (q) return terms(q);\n"
                + " console.log(q);\n" * 50 + " return q;\n}\n"
            )
            yield (parser.parse_args([
                "--repo", tmp, "--symbol", "search", "--to", "terms", "--direction", "callees"
            ]),), {}

    def get_output_data(self):
        yield "MAY"

    def equals(self, expected, actual):
        if actual != 0:
            return False
        result = json.loads(sys.stdout.getvalue())
        return (
            result["status"] == expected
            and result["scope"]["examined_edges"] <= 40
            and result["witness"][0]["source_range"]["start_line"] == 3
        )
