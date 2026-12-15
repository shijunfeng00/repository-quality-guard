"""Bifrost and Tree-sitter agreement retains UNKNOWN for missing call coverage."""

from __future__ import annotations
from pathlib import Path
from tempfile import TemporaryDirectory
from rqgtest import CaseConfig, TestCase
from test_support.cpp_native_proof_support import inspect_project


class NativeCppCallProofCase(TestCase):
    """Exact single call, exact duplicate call and open implicit-call case."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return inspect_project

    def get_input_data(self):
        for statement in (
            "return _first(x);",
            "_first(x); return _first(x);",
            "return _first(x) + _first(x + 1);",
        ):
            with TemporaryDirectory(prefix="rqg-cpp-native-evidence-") as directory:
                root = Path(directory)
                (root / "main.cpp").write_text(
                    "static int _third(int x) { return x + 1; }\n"
                    "static int _second(int x) { return _third(x); }\n"
                    "static int _first(int x) { return _second(x); }\n"
                    f"int entry(int x) {{ {statement} }}\n",
                    encoding="utf-8",
                )
                yield ((root,), {})

    def get_output_data(self):
        yield (3, 1)
        yield (4, 0)
        yield None

    def equals(self, expected, actual):
        return expected == actual
