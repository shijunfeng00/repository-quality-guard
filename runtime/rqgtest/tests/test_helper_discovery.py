"""T01 public CLI discovery contract."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SOURCE = Path(__file__).resolve().parents[1] / "src"


class DiscoveryHelpers(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.project = Path(self.tmp.name)
        (self.project / "tests").mkdir()
        (self.project / "ops.py").write_text("def identity(value): return value\n")
        for directory in ("utils", "other/nested"):
            folder = self.project / "tests" / directory
            folder.mkdir(parents=True)
            (folder / "helper.py").write_text("def input_value(): return 42\n")
            helper_module = directory.replace("/", ".") + ".helper"
            (folder / "test_example.py").write_text(
                "from rqgtest import TestCase\n"
                f"from {helper_module} import input_value\n"
                "from ops import identity\n"
                + "class ExampleCase(TestCase):\n"
                + "    def get_enterpoint(self): return identity\n"
                + "    def get_input_data(self): return ((input_value(),), {})\n"
                + "    def get_output_data(self): return 42\n"
                + "    def equals(self, expected, actual): return expected == actual\n"
            )

    def cli(self, *args):
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join((str(SOURCE), str(self.project)))
        return subprocess.run(
            [sys.executable, "-m", "rqgtest.run", *args],
            cwd=self.project,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def test_helpers_in_arbitrary_directories_and_explicit_selection(self):
        full = self.cli()
        self.assertEqual(full.returncode, 0, full.stderr)
        self.assertIn("2/2 PASS", full.stdout)
        selected = self.cli("--file", "tests/utils/test_example.py")
        self.assertEqual(selected.returncode, 0, selected.stderr)
        self.assertIn("1/1 PASS", selected.stdout)
        helper = self.cli("--file", "tests/utils/helper.py")
        self.assertEqual(helper.returncode, 2)

    def test_hidden_case_rejected_without_importing_unselected_helper(self):
        helper = self.project / "tests/other/nested/helper.py"
        helper.write_text(
            "from rqgtest import TestCase as Base\n"
            "raise RuntimeError('must not import')\n"
            "class HiddenCase(Base): pass\n"
        )
        selected = self.cli("--file", "tests/utils/test_example.py")
        self.assertEqual(selected.returncode, 0, selected.stderr)
        full = self.cli()
        self.assertEqual(full.returncode, 2)
        self.assertIn("helper.py:3", full.stderr)
        self.assertIn("Case declaration", full.stderr)
        self.assertNotIn("must not import", full.stderr)

    def test_foreign_bases_do_not_certify_case_ownership(self):
        helper = self.project / "tests/other/nested/extra.py"
        helper.write_text(
            "from rqgtest import TestCase as Base\n"
            "Base = object\n"
            "class Ordinary(Base): pass\n"
            "def unrelated():\n"
            "    from rqgtest import TestCase as Foreign\n"
            "class Unresolved(Foreign): pass\n"
            "raise RuntimeError('must not import')\n"
        )
        full = self.cli()
        self.assertEqual(full.returncode, 0, full.stderr)
        self.assertIn("2/2 PASS", full.stdout)


if __name__ == "__main__":
    unittest.main()
