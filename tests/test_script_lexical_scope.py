"""QG195 依据实际绑定范围识别 JS/TS 重复实现。"""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase


class ScriptLexicalScopeCase(TestCase):
    """用公开 Audit 检查重复实现所在文件、级别和证据行。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """正式启动器执行审计。"""
        return subprocess.run

    def get_input_data(self):
        """每组保留一个必报对照，防止整组缺失时空结果通过。"""
        tests = Path(__file__).resolve().parent
        fixtures = tests / "cases" / "lexical_scope"
        groups = (
            {
                "scope.ts": (fixtures / "scope.ts.txt").read_text(encoding="utf-8"),
                "repair.ts": (fixtures / "repair.ts.txt").read_text(encoding="utf-8"),
                "branches.ts": "if (flag) { const run = () => 1; } else { const run = () => 2; }",
                "siblings.js": "{ let apply = () => 1; } { let apply = () => 2; }",
                "same.ts": "function same() { return 1; }\nfunction same() { return 2; }",
            },
            {
                "classes.ts": "class First { read() {} } class Second { read() {} }",
                "objects.js": "const pair = [{read() {}}, {read() {}}];",
                "owners.ts": "class Box { static getItem() {} getItem() {} }",
                "accessors.ts": "class Item { get id() { return 1; } set id(v: number) {} }",
                "methods.ts": "class Row {\n  read() { return 1; }\n  read() { return 2; }\n}",
            },
            {
                "overload.ts": "function cast(x: string): string;\nfunction cast(x: number): number;\n"
                "function cast(x: string | number) { return x; }",
                "repeated.ts": "function parse(x: string): string;\n"
                "function parse(x: string) { return x; }\nfunction parse(x: string) { return x.trim(); }",
                "named.js": "const a = function local() {}; const b = function local() {};",
            },
            {
                "var.js": "function outer() {\n { var f = () => 1; }\n { var f = () => 2; }\n}",
                "block.ts": "{\n const f = () => 1;\n const f = () => 2;\n}",
                "nested.ts": "function foo() { const op = () => 0; { const op = () => 1; } }",
                "loops.js": "for (let f = () => 1; false;) {} for (let f = () => 2; false;) {}",
                "switch.ts": "switch (x) {\n case 0: const p = () => 1; break;\n"
                " case 1: const p = () => 2; break;\n}",
            },
        )
        for group in groups:
            with TemporaryDirectory() as tmp:
                root = Path(tmp)
                project = root / "project"
                project.mkdir()
                for path, source in group.items():
                    (project / path).write_text(source, encoding="utf-8")
                yield (
                    (
                        [
                            sys.executable,
                            str(tests.parent / "scripts/quality_guard.py"),
                            "audit",
                            str(project),
                            "--mode",
                            "ignore-diff",
                            "--json-output",
                            str(root / "audit.json"),
                            "--report-output",
                            str(root / "report.md"),
                        ],
                    ),
                    {"capture_output": True, "text": True, "check": False},
                )

    def get_output_data(self):
        """仅同一绑定的多个实现体应产生错误，证据排除重载签名。"""
        yield [("same.ts", "error", [1, 2])]
        yield [("methods.ts", "error", [2, 3])]
        yield [("repeated.ts", "error", [2, 3])]
        yield [
            ("block.ts", "error", [2, 3]),
            ("switch.ts", "error", [2, 3]),
            ("var.js", "error", [2, 3]),
        ]

    def equals(self, expected, actual):
        """完整比较 QG195 发现，拒绝额外告警与漏报。"""
        if actual.returncode not in {0, 3}:
            return False
        path = Path(actual.args[actual.args.index("--json-output") + 1])
        findings = json.loads(path.read_text(encoding="utf-8"))["scan"]["findings"]
        return expected == sorted(
            (row["path"], row["severity"], row["evidence"]["lines"])
            for row in findings
            if row["code"] == "QG195"
        )
