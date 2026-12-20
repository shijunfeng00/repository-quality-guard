"""Keep source selection stable when one process switches exclusion policies."""

from rqgtest import CaseConfig, TestCase
from runtime.src.config import GuardConfig
from runtime.src.source_inputs import source_language, unsupported_source_language


class SourcePatternCase(TestCase):
    """Check complete path matching, policy changes and mixed suffixes."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return source_language

    def get_input_data(self):
        policy = GuardConfig(exclude=("build/**", "src/[ab]?/*.py", "code+/**"))
        for path in (
            "build/sub/a.py",
            "src/a1/f.py",
            "src/c1/f.py",
            "code+/a.js",
            "code/a.js",
            "rebuild/sub/a.py",
            "src/new.TSX",
            "src/a.md",
        ):
            yield ((path, policy),)
        yield (("build/sub/a.py", GuardConfig(exclude=())),)
        yield (("build/sub/a.py", policy),)

    def equals(self, expected, actual):
        return expected == actual

    def get_output_data(self):
        yield from (
            "",
            "",
            "python",
            "",
            "javascript",
            "python",
            "typescript",
            "",
            "python",
            "",
        )


class CandidatePatternCase(TestCase):
    """Keep candidate-only languages subject to the same path policy."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return unsupported_source_language

    def get_input_data(self):
        for patterns in (("src/?.rs",), (), ("other/*", "src/*")):
            yield (("src/a.rs", GuardConfig(exclude=patterns)),)

    def equals(self, expected, actual):
        return expected == actual

    def get_output_data(self):
        yield from ("", "rust", "")
