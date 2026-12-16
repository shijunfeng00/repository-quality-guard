"""公开查询应保留混合项目的有效证据和覆盖边界。"""

import argparse
import io
import sys
import json
import subprocess
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase
from runtime.src.evidence_lookup import add_arguments, execute_query, query_graph


class MixedDeclarationCase(TestCase):
    """函数级异常处理不应破坏同仓查询，内嵌工具不参与项目分析。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return query_graph

    def get_input_data(self):
        for body in (
            "int f() try { return 1; } catch (...) { return 0; }",
            "int f() { try { return 1; } catch (...) { return 0; } }",
            "struct A { int x; A() try : x(1) {} catch(int) {} catch(...) {} };",
            "int f() try { struct Local {}; return 1; } catch (...) { struct Local {}; return 0; }",
        ):
            with TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / "x.ts").write_text("export function live() { return 1; }")
                (root / "t.cpp").write_text(body)
                (root / "repository-quality-guard").mkdir()
                (root / "repository-quality-guard/user.py").write_text("def user(): pass")
                skill = root / ".agents/skills/repository-quality-guard"
                skill.mkdir(parents=True)
                (skill / "SKILL.md").write_text("---\nname: repository-quality-guard\n---\n")
                (skill / "tool.py").write_text("def embedded(): pass")
                subprocess.run(["git", "init", "-q", tmp], check=True)
                subprocess.run(["git", "-C", tmp, "add", "."], check=True)
                yield (root, "declarations"), {}

    def get_output_data(self):
        yield from (False, False, False, True)

    def equals(self, expected, actual):
        paths = {row["source_path"] for row in actual.records}
        local = {row["declaration_id"] for row in actual.records if row["name"] == "Local"}
        return (
            not actual.query_failed
            and paths == {"x.ts", "t.cpp", "repository-quality-guard/user.py"}
            and (not expected or len(local) == 2)
        )


class ExportedFunctionEvidenceCase(TestCase):
    """TS 导出声明、局部绑定、契约和有条件的单跳路径。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return execute_query

    def get_input_data(self):
        parser = argparse.ArgumentParser()
        add_arguments(parser)
        for args in (
            ["--symbol", "terms", "--variable", "query"],
            ["--symbol", "terms", "--contract-evidence"],
            ["--symbol", "search", "--to", "terms", "--direction", "callees", "--max-edges", "3"],
        ):
            with TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
                root = Path(tmp)
                (root / "match.ts").write_text(
                    "export function terms(query: string) { return query; }\n"
                    "export function other(x: string) { return terms(x) + terms(x); }\n"
                    "export function search(x: string) { return x ? terms(x) : other(x); }\n"
                )
                subprocess.run(["git", "init", "-q", tmp], check=True)
                subprocess.run(["git", "-C", tmp, "add", "."], check=True)
                yield (parser.parse_args(["--repo", tmp, *args]),), {}

    def get_output_data(self):
        yield "variable"
        yield "contract"
        yield "path"

    def equals(self, expected, actual):
        if actual != 0:
            return False
        text = sys.stdout.getvalue()
        if expected == "variable":
            return "原生绑定 1 项" in text and "native_procedure_unavailable" not in text
        data = json.loads(text)
        if expected == "contract":
            return (
                data["target"]["source_path"] == "match.ts"
                and data["target"]["declaration_id"]
                and data["provider_run"]["sha256"]
                and data["status"].upper() == "PARTIAL"
            )
        return (
            data["status"] == "MAY"
            and len(data["witness"]) == 1
            and data["witness"][0]["source_range"]["start_line"] == 3
        )
