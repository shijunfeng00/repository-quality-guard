"""版本政策测试使用真实 Git 基线、工作树、索引和明确 Profile 输入。"""

import json
from contextlib import contextmanager

from test_support.native_schema_support import audit_workspace, prepare_git

RELEASE_POLICY_SCENARIOS = (
    (False, None, (), frozenset({"QG203", "QG205"})),
    (True, None, (), frozenset({"QG203", "QG205"})),
    (False, {"QG203": "BLOCKER"}, (), frozenset({"QG203", "QG205"})),
    (True, {"QG203": "BLOCKER"}, (), frozenset({"QG203", "QG205"})),
    (False, {"QG205": "SEMANTIC"}, (), frozenset({"QG203", "QG205"})),
    (True, {"QG205": "SEMANTIC"}, (), frozenset({"QG203", "QG205"})),
    (False, {"QG203": "BLOCKER", "QG205": "SEMANTIC"},
     ("QG203", "QG205"), frozenset()),
)


@contextmanager
def release_policy_project(staged, levels, disabled, *, syntax_error=False):
    """只准备固定质量输入；规则和审计由正式入口执行。"""
    with audit_workspace() as root:
        project = root / "project"
        project.mkdir()
        manifest = project / "deploy" / "cert-manager-v1.17.2.yaml"
        manifest.parent.mkdir()
        manifest.write_text("apiVersion: v1\nkind: ConfigMap\n", encoding="utf-8")
        (project / "requirements.txt").write_text("certifi==2026.10.6\n", encoding="utf-8")
        (project / "package-lock.json").write_text(
            json.dumps({"lockfileVersion": 3, "version": "1.2.3", "integrity": "a" * 64}),
            encoding="utf-8",
        )
        source = project / "sample.py"
        declaration = (
            "from typing import TypedDict\n"
            "class Payload(TypedDict):\n    identifier: int\n"
        )
        source.write_text(declaration + "def read(data: Payload):\n    return data['identifier']\n", encoding="utf-8")
        prepare_git(project, "init", "--quiet")
        prepare_git(project, "config", "user.name", "RQG Policy Corpus")
        prepare_git(project, "config", "user.email", "rqg-policy@example.invalid")
        prepare_git(project, "add", "-A")
        prepare_git(project, "commit", "--quiet", "-m", "baseline")
        prepare_git(project, "tag", "v1.2.3")
        source.write_text(
            declaration + "def read(data: dict):\n    return data.get()\n"
            "def required_field(data: Payload):\n    return data['identifier'] if 'identifier' in data else 0\n",
            encoding="utf-8",
        )
        if syntax_error:
            (project / "invalid.py").write_text("def invalid(:\n    pass\n", encoding="utf-8")
        if staged:
            prepare_git(project, "add", "-A")
        arguments = [
            "audit", str(project), "--diff-base", "HEAD", "--mode", "normal",
            "--json-output", str(root / "audit.json"),
            "--report-output", str(root / "audit.md"),
        ]
        if staged:
            arguments.append("--staged")
        if levels is not None:
            profile = root / "profile"
            profile.mkdir()
            (profile / "profile.json").write_text(json.dumps({
                "schema": "repository-quality-guard/profile-v1",
                "name": "explicit-release-policy", "version": "1",
                "rules": {"levels": levels, "disable": list(disabled)},
            }), encoding="utf-8")
            arguments.extend(["--profile", str(profile)])
        yield arguments


@contextmanager
def release_policy_cache_project():
    """固定源码与同长度 Ruff 配置；后续修改只改变真实工具输入。"""
    with audit_workspace() as root:
        project = root / "project"
        project.mkdir()
        (project / "sample.py").write_text(
            'def consume():\n    """返回固定结果。"""\n    unused = 1\n    return 2\n',
            encoding="utf-8",
        )
        (project / "ruff.toml").write_text('[lint]\nselect = ["F841"]\n', encoding="utf-8")
        prepare_git(project, "init", "--quiet")
        prepare_git(project, "config", "user.name", "RQG Policy Corpus")
        prepare_git(project, "config", "user.email", "rqg-policy@example.invalid")
        prepare_git(project, "add", "-A")
        prepare_git(project, "commit", "--quiet", "-m", "baseline")
        yield root, project, [
            "audit", str(project), "--diff-base", "HEAD", "--mode", "normal",
            "--json-output", str(root / "audit.json"),
            "--report-output", str(root / "audit.md"),
        ]
