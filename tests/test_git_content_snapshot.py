"""真实 Git 对象跨提交复用、INDEX 固定和导出属性的源码身份合同。"""

import ast
import hashlib
import json
import subprocess

from rqgtest import CaseConfig, TestCase
from test_support.git_content_inputs import (
    GIT_EXPECTATIONS,
    PROJECT_CONFIG,
    git_content_inputs,
    git_export_inputs,
)


class GitContentSnapshotCase(TestCase):
    """相邻提交只读取和解析两份变化内容，暂存审计保持已捕获 INDEX。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        yield from git_content_inputs()

    def get_output_data(self):
        yield from GIT_EXPECTATIONS

    def equals(self, expected, actual):
        if actual.returncode != 0:
            return False
        parses, blobs, sources, mode = expected
        document = json.loads(actual.stdout)
        commands = document["git_commands"]
        batch = [row for row in commands if row["command"] == ["cat-file", "--batch"]]
        if (
            document["ast_parse_calls"] != parses
            or sum(len(row["objects"]) for row in batch) != blobs
            or len(batch) != int(blobs > 0)
            or any(row["command"][0] in {"show", "archive"} for row in commands)
            or set(document["units"]) != set(sources)
            or document["gc_before"] != document["gc_after"]
            or document["project_configs"]["pyproject.toml"] != PROJECT_CONFIG
        ):
            return False
        if (
            mode in {"index", "frozen-index"}
            and sum(row["command"][0] == "ls-files" for row in commands) != 1
        ):
            return False
        for path, source in sources.items():
            unit = document["units"][path]
            try:
                tree = ast.parse(source, filename=path, type_comments=True)
            except SyntaxError as error:
                expected_tree = None
                expected_error = [error.lineno or 1, error.offset or 1, error.msg]
            else:
                expected_tree = ast.dump(tree, include_attributes=True)
                expected_error = None
            if (
                unit["source_sha256"] != hashlib.sha256(source.encode()).hexdigest()
                or unit["path"] != path
                or unit["tree"] != expected_tree
                or unit["syntax_error"] != expected_error
            ):
                return False
        return True


class GitExportSourceIdentityCase(TestCase):
    """审计读取提交原文，不把归档的过滤与替换当成源码内容。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        yield from git_export_inputs()

    def get_output_data(self):
        yield 2
        yield 0

    def equals(self, expected, actual):
        if actual.returncode != 0:
            return False
        document = json.loads(actual.stdout)
        sources = {
            "hidden.py": "value = 1\n",
            "version.py": 'revision = "$Format:%H$"\n',
        }
        return (
            document["ast_parse_calls"] == expected
            and set(document["units"]) == set(sources)
            and all(
                document["units"][path]["source_sha256"]
                == hashlib.sha256(source.encode()).hexdigest()
                for path, source in sources.items()
            )
        )
