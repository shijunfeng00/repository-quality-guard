"""用公开 Audit 验证固定 Rust grammar 可观察显式 unsafe 的 FFI 封装。"""

from __future__ import annotations

import json

from rqgtest import CaseConfig, TestCase
from scripts.quality_guard import main

from test_support.native_schema_support import audit_workspace, audit_workspace_root


class RustExternProjectionCase(TestCase):
    """完整 grammar 投影保留声明与调用；不把语法可读冒充链接或运行通过。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return main

    def get_input_data(self):
        with audit_workspace() as root:
            project = root / "project"
            project.mkdir()
            (project / "lib.rs").write_text(
                'unsafe extern "Rust" {\n'
                '    fn linked_table() -> &\'static u32;\n'
                '}\n'
                'pub fn table() -> &\'static u32 {\n'
                '    unsafe { linked_table() }\n'
                '}\n',
                encoding="utf-8",
            )
            yield (([
                "audit", str(project), "--mode", "ignore-diff",
                "--json-output", str(root / "audit.json"),
                "--report-output", str(root / "audit.md"),
            ],), {})

    def get_output_data(self):
        yield (1, "tree-sitter-rust", "SYNTAX_OBSERVED_NOT_BINDING")

    def equals(self, expected, actual):
        if actual not in {0, 3}:
            return False
        report = json.loads((audit_workspace_root() / "audit.json").read_text())
        coverage = report["scan"]["multilang_summary"]
        rows = [row for row in coverage["language_coverage"] if row["language"] == "rust"]
        return len(rows) == 1 and (
            coverage["files"]["rust"], rows[0]["provider"], rows[0]["status"]
        ) == expected
