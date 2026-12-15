"""Audit feature cycles using the class and bags bound at composition time."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase


class ScriptCompositionIdentityCase(TestCase):
    """Check import aliases, a same-named bag, and an unrelated this scope."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """Execute the public launcher with its standard CLI arguments."""
        return subprocess.run

    def get_input_data(self):
        """Create five feature modules and vary only the relevant binding."""
        alphabet = "abcde"
        for variant in ("import-aliases", "same-name-export", "nested-this"):
            with TemporaryDirectory(prefix="rqg-prototype-composition-") as directory:
                root = Path(directory)
                project = root / "project"
                project.mkdir()
                imports = []
                for index, name in enumerate(alphabet):
                    target = alphabet[(index + 1) % len(alphabet)]
                    body = f"return this.m{target}();"
                    if variant == "nested-this" and index == 0:
                        body = f"function unrelated() {{ {body} }} return unrelated;"
                    (project / f"bag-{name}.ts").write_text(
                        f"export const bag{name} = {{m{name}() {{ {body} }}}};\n",
                        encoding="utf-8",
                    )
                    imports.append(
                        f'import {{bag{name} as feature{name}}} from "./bag-{name}";'
                    )
                if variant == "same-name-export":
                    (project / "z-decoy.ts").write_text(
                        "export const baga = {replacement() { return 1; }};\n",
                        encoding="utf-8",
                    )
                bags = ", ".join(f"feature{name}" for name in alphabet)
                (project / "controller.ts").write_text(
                    "\n".join(imports)
                    + "\nclass Controller {}\n"
                    + f"Object.assign(Controller.prototype, {bags});\n",
                    encoding="utf-8",
                )
                command = [
                    sys.executable,
                    str(
                        Path(__file__).resolve().parents[1] / "scripts/quality_guard.py"
                    ),
                    "audit",
                    str(project),
                    "--json-output",
                    str(root / "audit.json"),
                    "--report-output",
                    str(root / "audit.md"),
                ]
                yield (
                    (command,),
                    {"capture_output": True, "text": True, "check": False},
                )

    def get_output_data(self):
        """Only the cycle among the five imported bags is a Finding."""
        cycle = [("Controller", 5, [f"bag-{name}.ts" for name in "abcde"])]
        yield cycle
        yield cycle
        yield []

    def equals(self, expected, actual):
        """Match the Finding and its real module-level cycle."""
        if actual.returncode not in {0, 3}:
            return False
        report = Path(actual.args[actual.args.index("--json-output") + 1])
        scan = json.loads(report.read_text(encoding="utf-8"))["scan"]
        findings = [
            (
                item["symbol"],
                item["evidence"]["largest_scc_size"],
                item["evidence"]["modules"],
            )
            for item in scan["findings"]
            if item["code"] == "QG199"
        ]
        return findings == expected
