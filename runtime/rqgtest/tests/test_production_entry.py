"""Exercise entry validation through the public CLI on isolated projects."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from textwrap import dedent
import unittest

SOURCE = Path(__file__).resolve().parents[1] / "src"

PRODUCTION = """
from functools import wraps
from pathlib import Path

def increment(value):
    with Path("observations.log").open("a") as log:
        log.write("production\\n")
    return value + 1

def traced(method):
    @wraps(method)
    def decorated(value):
        return method(value)
    return decorated

decorated = traced(increment)
cycle = traced(increment)
cycle.__wrapped__ = cycle
unknown = eval("lambda value: value + 1")
"""

HELPER = """
from functools import wraps
from pathlib import Path
from specs_extra.ops import increment

reexport = increment

def helper(value):
    with Path("observations.log").open("a") as log:
        log.write("helper\\n")
    return value + 1

alias = helper

@wraps(increment)
def wrapper(value):
    return helper(value)

class Helper:
    def __init__(self, value=None):
        if value is not None:
            helper(value)

    def method(self, value):
        return helper(value)

    def __call__(self, value):
        return helper(value)
"""

CASE = """
from functools import partial
from pathlib import Path
from rqgtest import CaseConfig, TestCase
from lab.toolbox import Helper, alias, helper, reexport, wrapper
from specs_extra.ops import cycle, decorated, unknown

class {name}Case(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process={process!r}))

    def get_enterpoint(self):
{setup}        return {entry}

    def get_input_data(self):
        with Path("observations.log").open("a") as log:
            log.write("{name} input\\n")
        return ((6,), {{}})

    def get_output_data(self):
        with Path("observations.log").open("a") as log:
            log.write("{name} oracle\\n")
        return 7

    def equals(self, expected, actual):
        return expected == actual
"""


class ProductionEntrypointCLI(unittest.TestCase):
    """Check reports and independent input, oracle, and invocation side effects."""

    def make_project(self, cases):
        temporary = tempfile.TemporaryDirectory(prefix="rqgtest-production-entry-")
        self.addCleanup(temporary.cleanup)
        project = Path(temporary.name)
        (project / "specs/lab").mkdir(parents=True)
        # A distinct production package deliberately shares the test root's prefix.
        (project / "specs_extra").mkdir()
        (project / "specs_extra/ops.py").write_text(PRODUCTION, encoding="utf-8")
        (project / "specs/lab/toolbox.py").write_text(HELPER, encoding="utf-8")
        for name, entry, setup, process in cases:
            path = project / f"specs/test_{name.lower()}.py"
            path.write_text(
                CASE.format(name=name, entry=entry, setup=setup, process=process),
                encoding="utf-8",
            )
        return project

    def invoke(self, project, *args):
        report = project / "ledger.json"
        log = project / "observations.log"
        log.unlink(missing_ok=True)
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join((str(SOURCE), str(project)))
        command = [sys.executable, "-m", "rqgtest.run", "--tests-root", "specs"]
        result = subprocess.run(
            [*command, "--report", str(report), *args],
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        ledger = json.loads(report.read_text(encoding="utf-8"))
        events = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        return result, ledger, events

    def test_reexport_and_production_decorator_keep_production_identity(self):
        project = self.make_project(
            (
                ("Reexport", "reexport", "", "main"),
                ("Decorated", "partial(decorated)", "", "pool"),
            )
        )
        for selector, names in (
            ((), ("Reexport", "Decorated")),
            (("--case", "specs/test_reexport.py::ReexportCase"), ("Reexport",)),
            (("--file", "specs/test_decorated.py"), ("Decorated",)),
        ):
            with self.subTest(selector=selector):
                result, ledger, events = self.invoke(project, *selector)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(ledger["passed"], len(names))
                self.assertEqual(ledger["total"], len(names))
                self.assertCountEqual(
                    events,
                    [
                        event
                        for name in names
                        for event in (f"{name} input", f"{name} oracle", "production")
                    ],
                )

    def test_known_test_entries_are_rejected_before_inputs_or_calls(self):
        local_definition = dedent(
            """
            def local(value):
                return helper(value)
            """
        )
        setup = "".join(
            f"        {line}\n" for line in local_definition.strip().splitlines()
        )
        cases = (
            ("Local", "local", setup, "main"),
            ("Alias", "alias", "", "pool"),
            ("Partial", "partial(alias)", "", "pool"),
            ("Bound", "Helper().method", "", "pool"),
            ("Class", "Helper", "", "pool"),
            ("Instance", "Helper()", "", "pool"),
            ("Wraps", "wrapper", "", "pool"),
            ("Cycle", "cycle", "", "pool"),
            ("Unknown", "unknown", "", "pool"),
            ("Builtin", "abs", "", "pool"),
        )
        project = self.make_project(cases)
        full, full_ledger, events = self.invoke(project)
        self.assertEqual(full.returncode, 2, full.stderr)
        self.assertEqual(full_ledger["passed"], 0)
        self.assertEqual(full_ledger["total"], len(cases))
        self.assertEqual(events, [])
        by_name = {row["name"].split("::")[1]: row for row in full_ledger["results"]}
        for name, *_ in cases:
            with self.subTest(entry=name):
                case_name = f"{name}Case"
                file_name = f"specs/test_{name.lower()}.py"
                selected, ledger, events = self.invoke(
                    project, "--case", f"{file_name}::{case_name}"
                )
                self.assertEqual(selected.returncode, 2, selected.stderr)
                self.assertEqual(ledger["results"], [by_name[case_name]])
                self.assertEqual(events, [])
                detail = by_name[case_name]["detail"]
                self.assertEqual(by_name[case_name]["status"], "INVALID")
                if name in ("Unknown", "Builtin"):
                    self.assertIn(
                        "origin unverified: no verifiable source path", detail
                    )
                elif name == "Cycle":
                    self.assertIn(
                        "origin unverified: callable identity chain is cyclic", detail
                    )
                else:
                    self.assertIn("resolves to test source:", detail)
                    source = "test_local.py" if name == "Local" else "lab/toolbox.py"
                    self.assertIn(source, detail.replace("\\", "/"))

    def test_all_declared_source_roots_apply_to_every_selection(self):
        project = self.make_project(
            (
                ("Cross", "cross_helper", "", "main"),
                ("Wrapped", "partial(external_wrapper)", "", "pool"),
                ("SameName", "increment", "", "pool"),
            )
        )
        for directory in ("supplemental/deep", "another/deep"):
            root = project / directory
            root.mkdir(parents=True)
            (root / "tools.py").write_text(HELPER, encoding="utf-8")
            (root / "test_unselected.py").write_text(
                "raise AssertionError('extra roots must not discover cases')\n",
                encoding="utf-8",
            )
        aliases = {
            "cross": "from supplemental.deep.tools import helper as cross_helper",
            "wrapped": "from another.deep.tools import wrapper as external_wrapper",
            "samename": "from specs_extra.ops import increment",
        }
        for name, declaration in aliases.items():
            path = project / "specs" / f"test_{name}.py"
            path.write_text(declaration + "\n" + path.read_text(), encoding="utf-8")
        scopes = ("--test-source-root", "supplemental", "--test-source-root", "another")
        full, report, events = self.invoke(project, *scopes)
        self.assertEqual(full.returncode, 2, full.stderr)
        self.assertCountEqual(
            events, ["SameName input", "SameName oracle", "production"]
        )
        outcomes = {row["name"].split("::")[1]: row for row in report["results"]}
        self.assertEqual(outcomes["SameNameCase"]["status"], "PASS")
        for case, root in (("CrossCase", "supplemental"), ("WrappedCase", "another")):
            self.assertEqual(outcomes[case]["status"], "INVALID")
            self.assertIn("resolves to test source", outcomes[case]["detail"])
            self.assertIn(root, outcomes[case]["detail"])

        for selector, names in (
            (("--file", "specs/test_cross.py"), ("CrossCase",)),
            (("--case", "specs/test_wrapped.py::WrappedCase"), ("WrappedCase",)),
            (
                ("--files", "specs/test_cross.py", "specs/test_wrapped.py"),
                ("CrossCase", "WrappedCase"),
            ),
        ):
            with self.subTest(selector=selector):
                result, actual, events = self.invoke(project, *scopes, *selector)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(actual["results"], [outcomes[name] for name in names])
                self.assertEqual(events, [])

    def test_resolved_symlink_source_is_checked_against_separate_root(self):
        project = self.make_project((("Linked", "linked", "", "pool"),))
        extra = project / "supplemental"
        extra.mkdir()
        helper = extra / "helper.py"
        helper.write_text(HELPER, encoding="utf-8")
        try:
            (project / "linked_helper.py").symlink_to(helper)
        except (OSError, NotImplementedError) as error:
            self.skipTest(f"Cannot create source symlink: {error}")
        path = project / "specs" / "test_linked.py"
        path.write_text(
            "from linked_helper import helper as linked\n" + path.read_text(),
            encoding="utf-8",
        )
        result, report, events = self.invoke(
            project, "--test-source-root", str(extra), "--file", str(path)
        )
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(report["passed"], 0)
        self.assertEqual(report["results"][0]["status"], "INVALID")
        self.assertIn(
            "resolves to test source: helper.py", report["results"][0]["detail"]
        )
        self.assertEqual(events, [])


if __name__ == "__main__":
    unittest.main()
