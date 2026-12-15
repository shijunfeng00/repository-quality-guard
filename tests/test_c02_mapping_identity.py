"""Public audit of builtin, local owner, alias, rebinding and open MRO."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase

class MappingIdentityCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        with TemporaryDirectory(prefix="rqg-c02-") as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            sources = {'actual.py': 'from typing import Mapping as M\nfrom collections.abc import Mapping as A\nfrom typing import Mapping\nimport fake\n\ndef builtin(x: dict):\n    return x.get()\n\ndef typed(x: Mapping):\n    return x.get()\n\ndef typed_alias(x: M):\n    return x.get()\n\ndef abc_alias(x: A):\n    return x.get()\n\ndef local_alias(x: dict):\n    y = x\n    return y.get()\n\ndef rebound(x: dict):\n    x = fake.Mapping()\n    return x.get()\n\ndef qualified_fake(x: fake.Mapping):\n    return x.get()\n\nclass Open(fake.Mapping, dict):\n    pass\n\ndef unknown_mro(x: Open):\n    return x.get()\n', 'shadow.py': 'from fake import Mapping\n\ndef imported_fake(x: Mapping):\n    return x.get()\n', 'fake.py': 'class Mapping:\n    def get(self): return 1\n', 'builtins_shadow.py': 'class dict:\n    def get(self): return 1\n\ndef fake_builtin(x: dict):\n    return x.get()\n', 'generic.py': 'from __future__ import annotations\nfrom fake import Mapping\n\ndef fake_generic(x: Mapping[str, str]):\n    return x.get()\n\ndef builtin_generic(x: dict[str, str]):\n    return x.get()\n\nimport fake\ndef rebound_generic(x: dict[str, str]):\n    x = fake.Mapping()\n    return x.get()\n', 'rebound_import.py': 'from typing import Mapping\nimport fake\nMapping = fake.Mapping\n\ndef replaced(x: Mapping):\n    return x.get()\n'}
            for name, source in sources.items():
                (project / name).write_text(source, encoding="utf-8")
            command = [sys.executable, str(Path(__file__).resolve().parents[1] / "scripts/quality_guard.py"),
                       "audit", str(project), "--json-output", str(root / "audit.json"),
                       "--report-output", str(root / "audit.md")]
            yield ((command,), {"capture_output": True, "text": True, "check": False})

    def get_output_data(self):
        # 导入别名不改变 Mapping.get 必须提供 key 的合同；本地遮蔽反例仍保留。
        yield [("actual.py", "builtin"), ("actual.py", "typed"), ("actual.py", "typed_alias"), ("actual.py", "abc_alias"), ("actual.py", "local_alias"), ("generic.py", "builtin_generic")]

    def equals(self, expected, actual):
        if actual.returncode not in {0, 3}:
            return False
        report = Path(actual.args[actual.args.index("--json-output") + 1])
        findings = json.loads(report.read_text(encoding="utf-8"))["scan"]["findings"]
        return [(row["path"], row["symbol"]) for row in findings if row["code"] == "QG003"] == expected


class MappingQualifiedIdentityCase(TestCase):
    """Keep legacy external results while rejecting native-proven local shadows."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        cases = [
            {"sample.py": "import typing\nimport typing as t\ndef plain(x: typing.Mapping):\n    return x.get()\ndef alias(x: t.Mapping):\n    return x.get()\n"},
            {"foreign.py": "class Foreign:\n    def get(self): return 1\n",
             "typing.py": "from foreign import Foreign\nclass Mapping(Foreign):\n    pass\n",
             "sample.py": "import typing\ndef run(x: typing.Mapping):\n    return x.get()\n"},
            {"foreign.py": "class Foreign:\n    def get(self): return 1\n",
             "typing.py": "from foreign import Foreign\nclass Mapping(Foreign):\n    pass\n",
             "sample.py": "from typing import Mapping\ndef run(x: Mapping):\n    return x.get()\n"},
            {"fake.py": "class Mapping:\n    def get(self): return 1\n",
             "sample.py": "import typing\nimport fake\ntyping = fake\ndef run(x: typing.Mapping):\n    return x.get()\n"},
            {"fake.py": "class Mapping:\n    def get(self): return 1\n",
             "sample.py": "import typing as t\nimport fake\nt = fake\ndef run(x: t.Mapping):\n    return x.get()\n"},
        ]
        with TemporaryDirectory(prefix="rqg-c02-qualified-") as directory:
            root = Path(directory)
            for index, files in enumerate(cases):
                project = root / str(index)
                project.mkdir()
                for name, source in files.items():
                    (project / name).write_text(source, encoding="utf-8")
                command = [sys.executable, str(Path(__file__).resolve().parents[1] / "scripts/quality_guard.py"),
                           "audit", str(project), "--json-output", str(root / (str(index) + ".json")),
                           "--report-output", str(root / (str(index) + ".md"))]
                yield ((command,), {"capture_output": True, "text": True, "check": False})

    def get_output_data(self):
        yield ["plain", "alias"]
        yield []
        yield []
        yield []
        yield []

    def equals(self, expected, actual):
        if actual.returncode not in {0, 3}:
            return False
        report = Path(actual.args[actual.args.index("--json-output") + 1])
        findings = json.loads(report.read_text(encoding="utf-8"))["scan"]["findings"]
        return [row["symbol"] for row in findings if row["code"] == "QG003"] == expected
