"""Exercise catalog search using a mixed workspace and the public production entry."""

import subprocess
import tempfile
from pathlib import Path

from rqgtest import CaseConfig, TestCase
from runtime.src.api_catalog import search_api_catalog
from runtime.src.config import GuardConfig


class ApiDiscoveryCase(TestCase):
    """Check ownership, typed declarations, resource locations and refresh semantics."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return search_api_catalog

    def get_input_data(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "project"
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            fixtures = {
                "entry.ts": 'export function probe(){ // 短中文术语\n function inner(){ /* 独立密语 */ return "邻居密码" } return 2 }',
                "A.java": "class A {\n int take(int x){return x;}\n int take(){return 2;}\n}\nclass B { int take(){return 3;} }",
                "a.go": "package demo\ntype Red struct{}\ntype Blue struct{}\nfunc (v Red) Show() {}\nfunc (v Blue) Show() {}\n",
                "a.rs": "struct Red;\nstruct Blue;\nimpl Red { pub fn draw(&self){} }\nimpl Blue { pub fn draw(&self){} }",
                "a.c": "int c_add(int x){return x+1;}",
                "other.cpp": "int c_add(int x){return x+1;}",
                "proto.c": "int c_add(int x);",
                "amb.h": "int c_add(int x);",
                "a.css": "/* .card {--gap:0} */\n.card {--gap:2px;}",
                "README.md": "使用 `probe` 解决火车运输",
            }
            for path, content in fixtures.items():
                (root / path).write_text(content, encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=root, check=True)
            args = (root, Path(folder) / "out", GuardConfig.load(root))
            for query in (
                "短中文术语",
                "邻居密码",
                "take",
                "Show",
                "draw",
                "c_add",
                ".card",
                "--gap",
                "火车运输",
            ):
                yield ((*args, query),)
            (root / "README.md").write_text(
                "改用 `probe` 提交海运票据", encoding="utf-8"
            )
            yield ((*args, "火车运输"),)
            yield ((*args, "海运票据"),)
            for name in ("entry.ts", "A.java", "a.css"):
                (root / name).unlink()
            for query in ("海运票据", "take", ".card"):
                yield ((*args, query),)

    def get_output_data(self):
        yield [("entry.ts", 1)]
        yield []
        yield [("A.java", 2), ("A.java", 3), ("A.java", 5)]
        yield [("a.go", 4), ("a.go", 5)]
        yield [("a.rs", 3), ("a.rs", 4)]
        yield [("a.c", 1), ("amb.h", 1), ("other.cpp", 1), ("proto.c", 1)]
        yield [("a.css", 2)]
        yield [("a.css", 2)]
        yield [("entry.ts", 1)]
        yield []
        yield [("entry.ts", 1)]
        yield []
        yield []
        yield []

    def equals(self, expected, actual):
        hits, _ = actual
        return sorted((hit.record.path, hit.record.line) for hit in hits) == expected
