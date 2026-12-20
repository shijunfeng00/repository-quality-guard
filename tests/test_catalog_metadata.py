"""Ignored naming inputs must still invalidate a searchable API catalog."""

import subprocess
import tempfile
from pathlib import Path

from rqgtest import CaseConfig, TestCase

from runtime.src.api_catalog import search_api_catalog
from runtime.src.config import GuardConfig


class CatalogNamingInputsCase(TestCase):
    """Check resolved names on initial, edited, independent and restored reads."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return search_api_catalog

    def get_input_data(self):
        scenarios = (
            (
                {"src/pkg/mod.py": "def selected_fun(): pass\n"},
                "pyproject.toml",
                '[tool.setuptools.packages.find]\nwhere=["src"]\n',
                '[tool.setuptools.packages.find]\nwhere=["src/pkg"]\n',
                "selected_fun",
            ),
            (
                {
                    "src/lib.rs": "mod nested;\n",
                    "src/nested/mod.rs": "pub fn inner_function() {}\n",
                    "Cargo.toml": '[package]\nname="outer_project"\nversion="0.1.0"\n',
                },
                "src/nested/Cargo.toml",
                '[package]\nname="inner_one"\nversion="0.1.0"\n',
                '[package]\nname="inner_two"\nversion="0.1.0"\n',
                "inner_function",
            ),
        )
        for files, metadata, before, after, query in scenarios:
            with tempfile.TemporaryDirectory() as folder:
                base = Path(folder)
                repo = base / "repo"
                subprocess.run(["git", "init", "-q", str(repo)], check=True)
                (repo / ".gitignore").write_text(metadata + "\n")
                for name, text in files.items():
                    path = repo / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(text)
                subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
                for contents, output in (
                    (before, "warm"),
                    (after, "warm"),
                    (after, "cold"),
                    (before, "warm"),
                ):
                    (repo / metadata).write_text(contents)
                    yield ((repo, base / output, GuardConfig(), query),)

    def get_output_data(self):
        for old, new in (
            ("pkg.mod.selected_fun", "mod.selected_fun"),
            ("inner_one.inner_function", "inner_two.inner_function"),
        ):
            yield from (old, new, new, old)

    def equals(self, expected, actual):
        hits, _ = actual
        return (
            bool(hits)
            and hits[0].record.symbol.split("::")[-1].split("@")[0] == expected
        )
