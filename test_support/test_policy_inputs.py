"""测试政策退出与 Callable 合同的独立源码输入。"""

from contextlib import contextmanager

from test_support.native_schema_support import audit_workspace


_CASE = """from rqgtest import TestCase
from app import execute, make_entry, wrap_entry, install_case

class SampleCase(TestCase):
    def get_enterpoint(self):
        {entry}
    def get_input_data(self):
        yield ((1,), {{}})
    def get_output_data(self):
        yield 2
    def equals(self, expected, actual):
        return expected == actual
"""


@contextmanager
def test_policy_project():
    """一次公开审计覆盖独立正反例，输入不执行任何审计内部实现。"""
    with audit_workspace() as root:
        project = root / "project"
        tests = project / "tests"
        tests.mkdir(parents=True)
        (project / "app.py").write_text(
            "def execute(value):\n    return value + 1\n"
            "def make_entry():\n    return execute\n"
            "def wrap_entry(method):\n    def wrapped(self):\n        return execute\n"
            "    return wrapped\n"
            "def install_case(case):\n    case.get_enterpoint = lambda self: execute\n"
            "    return case\n",
            encoding="utf-8",
        )
        entries = {
            "integer": "return 123",
            "none": "return None",
            "container": "return {}",
            "implicit": "pass",
            "factory": "return make_entry()",
            "dynamic": "return self.registry['selected']",
            "lambda": "return lambda value: value + 1",
            "builtin": "return int",
            "reference": "return execute",
            "nested": "def nested():\n            return 123\n        return execute",
            "unreachable": "return execute\n        return 123",
            "conditional": "if False:\n            return 123\n        return execute",
            "destructured": "entry = None\n        entry, other = (execute, 1)\n        return entry",
            "closure_write": "entry = None\n        def install():\n            nonlocal entry\n"
            "            entry = execute\n        ignored = install()\n        return entry",
            "named_write": "entry = None\n        ignored = (entry := execute)\n        return entry",
            "generator": "return execute\n        yield 1",
            "nested_generator": "def values():\n            yield 1\n        return execute",
            "default_generator": "def nested(value=(yield 1)):\n            pass\n        return execute",
        }
        sources = {name: _CASE.format(entry=entry) for name, entry in entries.items()}
        ordinary = _CASE.format(entry="return execute")
        sources.update(
            {
                "helpers": ordinary + "\n    label = 'sample'\n"
                "    def __init__(self):\n        super().__init__()\n        self.value = 2\n"
                "    def helper(self, value):\n        return value\n",
                "always_true": ordinary.replace(
                    "return expected == actual", "return True"
                ),
                "empty": ordinary.replace("yield ((1,), {})", "return []"),
                "oracle": ordinary.replace(
                    "return expected == actual", "return expected == 2"
                ),
                "early_call": ordinary.replace("yield 2", "yield execute(1)"),
                "signature": ordinary.replace(
                    "def get_input_data(self):", "def get_input_data(self, extra):"
                ),
                "decorated": _CASE.format(entry="return 123").replace(
                    "    def get_enterpoint(self):",
                    "    @wrap_entry\n    def get_enterpoint(self):",
                ),
                "class_decorated": _CASE.format(entry="return 123").replace(
                    "class SampleCase",
                    "@install_case\nclass SampleCase",
                ),
                "class_rebound": _CASE.format(entry="return 123")
                + "\n    get_enterpoint = lambda self: execute\n",
                "definition_rebound": _CASE.format(entry="return 123")
                + "\n    def helper(value=(get_enterpoint := lambda self: execute)):\n        pass\n",
                "pytest": "from app import execute\nEXPECTED = 2\n"
                "def helper(value):\n    return execute(value)\n"
                "def test_execute():\n    assert helper(1) == EXPECTED\n",
                "runner": "from rqgtest import TestUnit\nfrom tests.test_reference import SampleCase\n"
                "if __name__ == '__main__':\n    TestUnit.run(SampleCase())\n",
            }
        )
        (tests / "__init__.py").write_text("", encoding="utf-8")
        for name, source in sources.items():
            (tests / f"test_{name}.py").write_text(source, encoding="utf-8")
        yield [
            "audit",
            str(project),
            "--mode",
            "ignore-diff",
            "--json-output",
            str(root / "audit.json"),
            "--report-output",
            str(root / "audit.md"),
        ]
