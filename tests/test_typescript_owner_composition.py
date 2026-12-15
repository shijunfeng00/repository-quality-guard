"""Keep consecutive composition separate from branch-dependent owner state."""

import json

from rqgtest import CaseConfig, TestCase

from scripts.quality_guard import main
from test_support.native_schema_support import audit_workspace, audit_workspace_root


class TypeScriptOwnerCompositionCase(TestCase):
    """Separate assignments to one owner can install the same method cycle."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """通过公开 Audit 的最终 QG199 Finding 验证原组合输入。"""
        return main

    def get_input_data(self):
        methods = "abcde"
        imports = "\n".join(f"import {{ bag{key} }} from './{key}';" for key in methods)
        prefix = imports + "\nclass Controller {}\ndeclare const choice: boolean;\n"
        assignments = [
            f"Object.assign(Controller.prototype, bag{key});" for key in methods
        ]
        sequential = "\n".join(assignments)
        branches = (
            "if (choice) {\n"
            + "\n".join(assignments[:3])
            + "\n} else {\n"
            + "\n".join(assignments[3:])
            + "\n}"
        )
        override = (
            "const replacement = { goa() { return 1; } };\n"
            + sequential
            + "\nObject.assign(Controller.prototype, replacement);"
        )
        for composition in (sequential, branches, override):
            with audit_workspace() as root:
                for key, target in zip(methods, methods[1:] + methods[:1]):
                    (root / f"{key}.ts").write_text(
                        f"export const bag{key} = {{ go{key}() {{ return this.go{target}(); }} }};",
                        encoding="utf-8",
                    )
                (root / "controller.ts").write_text(
                    prefix + composition, encoding="utf-8"
                )
                yield (
                    (
                        [
                            "audit",
                            str(root),
                            "--json-output",
                            str(root / "findings.json"),
                            "--report-output",
                            str(root / "findings.md"),
                        ],
                    ),
                    {},
                )

    def get_output_data(self):
        yield [5]
        yield []
        yield []

    def equals(self, expected, actual):
        """保留顺序组合五节点环、分支和覆盖的原独立期望。"""
        if actual not in {0, 3}:
            return False
        report = json.loads(
            (audit_workspace_root() / "findings.json").read_text(encoding="utf-8")
        )
        return expected == [
            row["evidence"]["largest_scc_size"]
            for row in report["scan"]["findings"]
            if row["code"] == "QG199"
        ]
