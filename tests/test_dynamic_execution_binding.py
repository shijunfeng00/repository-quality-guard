"""QG190 must use Python import bindings through the public audit command."""

from __future__ import annotations

import io
import json
import os
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from rqgtest import CaseConfig, TestCase

from scripts.quality_guard import main


class DynamicExecutionImportBindingCase(TestCase):
    """Standard-library identities are blocked; project names remain ordinary."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return main

    def get_input_data(self):
        sources = (
            "import importlib.util\ndef run():\n    return importlib.import_module('json')\n",
            "import importlib.util as utility\ndef run():\n    return utility.import_module('json')\n",
            "from .importlib import import_module\ndef run():\n    return import_module('json')\n",
            "from .builtins import eval\ndef run():\n    return eval('ordinary data')\n",
            "from importlib import import_module as load\ndef run():\n    return load('json')\n",
            "import builtins as native\ndef run():\n    return native.eval('1 + 1')\n",
            "def eval(value):\n    return value\ndef run():\n    return eval('ordinary data')\n",
            "def run(eval):\n    return eval('ordinary data')\n",
            "from .helpers import *\ndef run():\n    return eval('ordinary data')\n",
            "def run():\n    return eval('1 + 1')\n",
            "import builtins as native\nfrom .helpers import *\ndef run():\n    return native.eval('ordinary data')\n",
        )
        for source in sources:
            with tempfile.TemporaryDirectory(
                prefix="rqg-dynamic-binding-"
            ) as directory:
                root = Path(directory)
                project = root / "project"
                project.mkdir()
                (project / "__init__.py").write_text("", encoding="utf-8")
                (project / "sample.py").write_text(source, encoding="utf-8")
                (project / "importlib.py").write_text(
                    "def import_module(value):\n    return value\n", encoding="utf-8"
                )
                (project / "builtins.py").write_text(
                    "def eval(value):\n    return value\n", encoding="utf-8"
                )
                (project / "helpers.py").write_text(
                    "from . import builtins as native\nfrom .builtins import eval\n",
                    encoding="utf-8",
                )
                profile = root / "profile"
                profile.mkdir()
                (profile / "profile.json").write_text(
                    json.dumps(
                        {
                            "schema": "repository-quality-guard/profile-v1",
                            "name": "dynamic-binding-regression",
                            "version": "1",
                            "capabilities": ["dynamic-execution-blocker"],
                        }
                    ),
                    encoding="utf-8",
                )
                previous_cache = os.environ.get("REPO_QUALITY_GUARD_CACHE_DIR")
                os.environ["REPO_QUALITY_GUARD_CACHE_DIR"] = str(root / "cache")
                try:
                    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                        yield (
                            (
                                [
                                    "audit",
                                    str(project),
                                    "--profile",
                                    str(profile),
                                    "--json-output",
                                    str(root / "findings.json"),
                                    "--report-output",
                                    str(root / "findings.md"),
                                ],
                            ),
                            {},
                        )
                finally:
                    if previous_cache is None:
                        del os.environ["REPO_QUALITY_GUARD_CACHE_DIR"]
                    else:
                        os.environ["REPO_QUALITY_GUARD_CACHE_DIR"] = previous_cache

    def get_output_data(self):
        yield {(3, "importlib.import_module")}
        yield set()
        yield set()
        yield set()
        yield {(3, "importlib.import_module")}
        yield {(3, "builtins.eval")}
        yield set()
        yield set()
        yield set()
        yield {(2, "builtins.eval")}
        yield set()

    def equals(self, expected, actual):
        if actual not in {0, 3}:
            return False
        root = Path(os.environ["REPO_QUALITY_GUARD_CACHE_DIR"]).parent
        report = json.loads((root / "findings.json").read_text(encoding="utf-8"))
        if not (report["schema"] == "repository-quality-guard/scan-report-v1"):
            return False
        findings = [
            item for item in report["scan"]["findings"] if item["code"] == "QG190"
        ]
        if len(findings) != len(expected) or any(
            Path(finding["path"]).name != "sample.py"
            or finding["severity"] != "critical"
            or finding["evidence"]["absolute_blocker"] is not True
            for finding in findings
        ):
            return False
        return all(
            any(
                finding["line"] == line and f"`{identity}()`" in finding["message"]
                for finding in findings
            )
            for line, identity in expected
        )
