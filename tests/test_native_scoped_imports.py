"""Python import scope keeps a complete registry and isolated session cache."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase


from test_support.scoped_imports_support import inspect_scoped_imports


class NativeScopedImportsCase(TestCase):
    """Same-session language selection must never narrow later native facts."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return inspect_scoped_imports

    def get_input_data(self):
        with TemporaryDirectory(prefix="rqg-scoped-imports-") as directory:
            root = Path(directory)
            (root / "typing.py").write_text(
                "class Mapping:\n    def get(self, key): return 42\n"
            )
            (root / "app.py").write_text(
                'import typing\ndef f(x: typing.Mapping): return x.get("key")\n'
            )
            (root / "other.ts").write_text(
                "export function other(x: number): number { return x + 1; }\n"
            )
            yield ((root,), {})

    def get_output_data(self):
        yield True

    def equals(self, expected, actual):
        return expected == actual
