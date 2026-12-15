"""源码解析跨进程复用与真实内容、路径和独立 AST 的公开合同。"""

import ast
import hashlib
import json
import os
from pathlib import Path
import pickle
import subprocess
import sys
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase
from test_support.python_content_probe import (
    CONTENT_SOURCE,
    INVALID_SOURCE,
    CachePayload,
    extension_cache_payload,
    poison_parse_cache,
    damage_parse_cache,
)


class PythonContentReuseCase(TestCase):
    """同内容、真实修改、改路径、AST 污染和恶意缓存使用独立子进程验证。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """由正式执行器启动实际公开快照探针，不替换 parser。"""
        return subprocess.run

    def get_input_data(self):
        """逐轮改变真实源码或缓存，保留其余内容和独立预期。"""
        with TemporaryDirectory(prefix="rqg-python-content-") as directory:
            root = Path(directory)
            project, cache = root / "project", root / "cache"
            project.mkdir()
            sources = {
                "a.py": CONTENT_SOURCE,
                "b.py": CONTENT_SOURCE,
                "bad.py": INVALID_SOURCE,
            }
            for relative, source in sources.items():
                (project / relative).write_text(source, encoding="utf-8")
            environment = dict(os.environ)
            environment["REPO_QUALITY_GUARD_CACHE_DIR"] = str(cache)
            environment["PYTHONDONTWRITEBYTECODE"] = "1"
            arguments = [
                sys.executable,
                "-m",
                "test_support.python_content_probe",
                str(project),
                "directory",
            ]
            for _ in range(2):
                yield (
                    (arguments,),
                    {"capture_output": True, "text": True, "env": environment},
                )
            before = (project / "a.py").stat()
            sources["a.py"] = CONTENT_SOURCE.replace("+ 1", "+ 2")
            (project / "a.py").write_text(sources["a.py"], encoding="utf-8")
            os.utime(project / "a.py", ns=(before.st_atime_ns, before.st_mtime_ns))
            yield (
                (arguments,),
                {"capture_output": True, "text": True, "env": environment},
            )
            (project / "bad.py").rename(project / "syntax.py")
            sources["syntax.py"] = sources.pop("bad.py")
            yield (
                (arguments,),
                {"capture_output": True, "text": True, "env": environment},
            )
            yield (
                ([*arguments, "mutate"],),
                {"capture_output": True, "text": True, "env": environment},
            )
            yield (
                ([*arguments, "gc-disabled"],),
                {"capture_output": True, "text": True, "env": environment},
            )
            payload = pickle.dumps(CachePayload(root / "executed"))
            poison_parse_cache(cache, payload)
            yield (
                (arguments,),
                {"capture_output": True, "text": True, "env": environment},
            )
            payload = extension_cache_payload(root / "executed")
            poison_parse_cache(cache, payload)
            yield (
                ([*arguments, "extension"],),
                {"capture_output": True, "text": True, "env": environment},
            )
            for kind in ("missing-fields", "cycle", "truncated"):
                damage_parse_cache(cache, kind)
                suffix = ["gc-disabled"] if kind == "cycle" else []
                yield (
                    ([*arguments, *suffix],),
                    {
                        "capture_output": True,
                        "text": True,
                        "env": environment,
                        "timeout": 15,
                    },
                )

    def get_output_data(self):
        """计数来自独立的内容变化集合，不从被测缓存命中状态派生。"""
        original = {
            "a.py": CONTENT_SOURCE,
            "b.py": CONTENT_SOURCE,
            "bad.py": INVALID_SOURCE,
        }
        changed = {**original, "a.py": CONTENT_SOURCE.replace("+ 1", "+ 2")}
        renamed = {
            "a.py": changed["a.py"],
            "b.py": CONTENT_SOURCE,
            "syntax.py": INVALID_SOURCE,
        }
        yield 2, original
        yield 0, original
        yield 1, changed
        yield 0, renamed
        yield 0, renamed
        yield 0, renamed
        yield 3, renamed
        yield 3, renamed
        yield 2, renamed
        yield 2, renamed
        yield 3, renamed

    def equals(self, expected, actual):
        """完整 AST 与 CPython 的冷解析比对，同时检查位置、路径和未执行副作用。"""
        parse_calls, expected_sources = expected
        root = Path(actual.args[3]).parent
        if actual.returncode != 0 or (root / "executed").exists():
            return False
        document = json.loads(actual.stdout)
        if document["ast_parse_calls"] != parse_calls:
            return False
        if document["gc_before"] != document["gc_after"]:
            return False
        units = document["units"]
        if set(units) != set(expected_sources):
            return False
        for path, source in expected_sources.items():
            unit = units[path]
            try:
                tree = ast.parse(source, filename=path, type_comments=True)
            except SyntaxError as error:
                expected_tree = None
                expected_error = [error.lineno or 1, error.offset or 1, error.msg]
            else:
                expected_tree = ast.dump(tree, include_attributes=True)
                expected_error = None
            if (
                unit["path"] != path
                or unit["source_sha256"] != hashlib.sha256(source.encode()).hexdigest()
                or unit["tree"] != expected_tree
                or unit["syntax_error"] != expected_error
            ):
                return False
        return True
