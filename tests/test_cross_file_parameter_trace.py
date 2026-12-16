"""导出的中间函数应传递可证明的形参读取关系。"""

import argparse
import io
import sys
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase
from runtime.src.evidence_lookup import add_arguments, execute_query


class CrossFileParameterTraceCase(TestCase):
    """只在由实参读取证明转发时继续追踪。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return execute_query

    def get_input_data(self):
        parser = argparse.ArgumentParser()
        add_arguments(parser)
        for argument in ("word", "'fixed'"):
            with TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
                (Path(tmp) / "terms.ts").write_text(
                    "export function terms(query: string) { return query; }\n"
                )
                (Path(tmp) / "wrapper.ts").write_text(
                    "import { terms } from './terms';\n"
                    f"export function wrapper(word: string) {{ return terms({argument}); }}\n"
                )
                (Path(tmp) / "boot.ts").write_text(
                    "import { wrapper } from './wrapper';\n"
                    "export function boot(raw: string) { return wrapper(raw); }\n"
                )
                yield (parser.parse_args([
                    "--repo", tmp, "--symbol", "terms", "--variable", "query", "--trace"
                ]),), {}

    def get_output_data(self):
        yield True
        yield False

    def equals(self, expected, actual):
        result = sys.stdout.getvalue()
        return (
            actual == 0
            and "wrapper → terms" in result
            and ("boot → wrapper → terms" in result) == expected
        )
