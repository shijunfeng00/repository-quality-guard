"""相邻提交、暂存坏代码与工作树修复的真实 Git 输入。"""

import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from test_support.native_schema_support import prepare_git
from test_support.python_content_probe import CONTENT_SOURCE, INVALID_SOURCE


BASE_SOURCES = {
    "a.py": CONTENT_SOURCE,
    "b.py": "value = 20\n",
    "space name.py": "value = 30\n",
    "line\nbreak.py": "value = 40\n",
}
TARGET_SOURCES = {
    **BASE_SOURCES,
    "a.py": CONTENT_SOURCE.replace("+ 1", "+ 2"),
    "b.py": "value = 21\n",
}
INDEX_SOURCES = {**TARGET_SOURCES, "a.py": INVALID_SOURCE}
WORKTREE_SOURCES = {**TARGET_SOURCES, "a.py": CONTENT_SOURCE.replace("+ 1", "+ 3")}
RENAMED_SOURCES = {
    path: source for path, source in INDEX_SOURCES.items() if path != "space name.py"
}
RENAMED_SOURCES["renamed space.py"] = BASE_SOURCES["space name.py"]
PROJECT_CONFIG = '[tool.repo_quality_guard]\ntest_roots = ["checks"]\n'
GIT_EXPECTATIONS = (
    (4, 5, BASE_SOURCES, "revision"),
    (2, 2, TARGET_SOURCES, "revision"),
    (0, 0, TARGET_SOURCES, "revision"),
    (0, 0, BASE_SOURCES, "revision"),
    (1, 1, INDEX_SOURCES, "index"),
    (1, 0, WORKTREE_SOURCES, "worktree"),
    (0, 0, RENAMED_SOURCES, "index"),
    (0, 0, RENAMED_SOURCES, "frozen-index"),
)


def git_content_inputs():
    """只准备实际 Git 状态，由正式 TestUnit 启动生产 snapshot 探针。"""
    with TemporaryDirectory(prefix="rqg-git-content-") as directory:
        root = Path(directory)
        project = root / "project"
        project.mkdir()
        environment = dict(
            os.environ,
            REPO_QUALITY_GUARD_CACHE_DIR=str(root / "cache"),
            PYTHONDONTWRITEBYTECODE="1",
        )
        prepare_git(project, "init", "-q")
        prepare_git(project, "config", "user.name", "RQG Case")
        prepare_git(project, "config", "user.email", "rqg-case@example.invalid")
        for path, source in BASE_SOURCES.items():
            (project / path).write_text(source, encoding="utf-8")
        (project / "pyproject.toml").write_text(PROJECT_CONFIG, encoding="utf-8")
        (project / "data.txt").write_text("不属于源码输入。\n", encoding="utf-8")
        prepare_git(project, "add", ".")
        prepare_git(project, "commit", "-qm", "固定基础输入")
        base = prepare_git(project, "rev-parse", "HEAD")
        command = [
            sys.executable,
            "-m",
            "test_support.python_content_probe",
            str(project),
        ]
        options = {"capture_output": True, "text": True, "env": environment}
        yield (([*command, "revision", base],), options)
        for path, source in TARGET_SOURCES.items():
            (project / path).write_text(source, encoding="utf-8")
        prepare_git(project, "add", ".")
        prepare_git(project, "commit", "-qm", "仅修改两份源码")
        for revision in ("HEAD", "HEAD", base):
            yield (([*command, "revision", revision],), options)
        (project / "a.py").write_text(INVALID_SOURCE, encoding="utf-8")
        prepare_git(project, "add", "a.py")
        (project / "a.py").write_text(WORKTREE_SOURCES["a.py"], encoding="utf-8")
        yield (([*command, "index"],), options)
        yield (([*command, "worktree"],), options)
        prepare_git(project, "mv", "space name.py", "renamed space.py")
        yield (([*command, "index"],), options)
        yield (([*command, "frozen-index"],), options)


def git_export_inputs():
    """导出属性只控制分发归档，提交及暂存源码仍按原始 blob 审计。"""
    with TemporaryDirectory(prefix="rqg-git-attributes-") as directory:
        root = Path(directory)
        project = root / "project"
        project.mkdir()
        prepare_git(project, "init", "-q")
        prepare_git(project, "config", "user.name", "RQG Case")
        prepare_git(project, "config", "user.email", "rqg-case@example.invalid")
        (project / ".gitattributes").write_text(
            "hidden.py export-ignore\nversion.py export-subst\n"
        )
        (project / "hidden.py").write_text("value = 1\n")
        (project / "version.py").write_text('revision = "$Format:%H$"\n')
        prepare_git(project, "add", ".")
        prepare_git(project, "commit", "-qm", "导出属性不改变源码身份")
        command = [
            sys.executable,
            "-m",
            "test_support.python_content_probe",
            str(project),
        ]
        options = {
            "capture_output": True,
            "text": True,
            "env": dict(
                os.environ,
                REPO_QUALITY_GUARD_CACHE_DIR=str(root / "cache"),
                PYTHONDONTWRITEBYTECODE="1",
            ),
        }
        yield (([*command, "revision", "HEAD"],), options)
        yield (([*command, "index"],), options)
