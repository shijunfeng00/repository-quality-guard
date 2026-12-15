"""One lightweight RQGTest Case per language with active QG behavior rules."""

from pathlib import Path

from rqgtest import CaseConfig, TestCase
from scripts.quality_guard import main
from test_support.qg_corpus_support import (
    equals,
    get_input_data,
    get_output_data,
)


class PythonQGCorpusCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return main

    def get_input_data(self):
        yield from get_input_data(
            "python", Path(__file__).resolve().parent / "cases" / "qg" / "python"
        )

    def get_output_data(self):
        yield from get_output_data(
            "python", Path(__file__).resolve().parent / "cases" / "qg" / "python"
        )

    def equals(self, expected, actual):
        return equals(expected, actual)


class JavaScriptQGCorpusCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return main

    def get_input_data(self):
        yield from get_input_data(
            "javascript",
            Path(__file__).resolve().parent / "cases" / "qg" / "javascript",
        )

    def get_output_data(self):
        yield from get_output_data(
            "javascript",
            Path(__file__).resolve().parent / "cases" / "qg" / "javascript",
        )

    def equals(self, expected, actual):
        return equals(expected, actual)


class TypeScriptQGCorpusCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return main

    def get_input_data(self):
        yield from get_input_data(
            "typescript",
            Path(__file__).resolve().parent / "cases" / "qg" / "typescript",
        )

    def get_output_data(self):
        yield from get_output_data(
            "typescript",
            Path(__file__).resolve().parent / "cases" / "qg" / "typescript",
        )

    def equals(self, expected, actual):
        return equals(expected, actual)


class CssQGCorpusCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return main

    def get_input_data(self):
        yield from get_input_data(
            "css", Path(__file__).resolve().parent / "cases" / "qg" / "css"
        )

    def get_output_data(self):
        yield from get_output_data(
            "css", Path(__file__).resolve().parent / "cases" / "qg" / "css"
        )

    def equals(self, expected, actual):
        return equals(expected, actual)


class HtmlQGCorpusCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return main

    def get_input_data(self):
        yield from get_input_data(
            "html", Path(__file__).resolve().parent / "cases" / "qg" / "html"
        )

    def get_output_data(self):
        yield from get_output_data(
            "html", Path(__file__).resolve().parent / "cases" / "qg" / "html"
        )

    def equals(self, expected, actual):
        return equals(expected, actual)


class CQGCorpusCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return main

    def get_input_data(self):
        yield from get_input_data(
            "c", Path(__file__).resolve().parent / "cases" / "qg" / "c"
        )

    def get_output_data(self):
        yield from get_output_data(
            "c", Path(__file__).resolve().parent / "cases" / "qg" / "c"
        )

    def equals(self, expected, actual):
        return equals(expected, actual)


class CppQGCorpusCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return main

    def get_input_data(self):
        yield from get_input_data(
            "cpp", Path(__file__).resolve().parent / "cases" / "qg" / "cpp"
        )

    def get_output_data(self):
        yield from get_output_data(
            "cpp", Path(__file__).resolve().parent / "cases" / "qg" / "cpp"
        )

    def equals(self, expected, actual):
        return equals(expected, actual)


class JavaQGCorpusCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return main

    def get_input_data(self):
        yield from get_input_data(
            "java", Path(__file__).resolve().parent / "cases" / "qg" / "java"
        )

    def get_output_data(self):
        yield from get_output_data(
            "java", Path(__file__).resolve().parent / "cases" / "qg" / "java"
        )

    def equals(self, expected, actual):
        return equals(expected, actual)


class GoQGCorpusCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return main

    def get_input_data(self):
        yield from get_input_data(
            "go", Path(__file__).resolve().parent / "cases" / "qg" / "go"
        )

    def get_output_data(self):
        yield from get_output_data(
            "go", Path(__file__).resolve().parent / "cases" / "qg" / "go"
        )

    def equals(self, expected, actual):
        return equals(expected, actual)


class RustQGCorpusCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return main

    def get_input_data(self):
        yield from get_input_data(
            "rust", Path(__file__).resolve().parent / "cases" / "qg" / "rust"
        )

    def get_output_data(self):
        yield from get_output_data(
            "rust", Path(__file__).resolve().parent / "cases" / "qg" / "rust"
        )

    def equals(self, expected, actual):
        return equals(expected, actual)
