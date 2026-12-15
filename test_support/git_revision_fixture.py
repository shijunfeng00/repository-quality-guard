"""Git 公共命令测试输入：真实提交、隔离缓存及进程边界中的 HEAD 移动。"""

from __future__ import annotations

import io
import json
import os
import shutil
import sys
from contextlib import redirect_stderr, redirect_stdout

from test_support.native_schema_support import (
    audit_workspace,
    audit_workspace_root,
    prepare_git,
)


def prepare_repository(root, source):
    repository = root / "project"
    repository.mkdir()
    prepare_git(repository, "init", "-q")
    prepare_git(repository, "config", "user.name", "RQG Revision Test")
    prepare_git(repository, "config", "user.email", "rqg-revision@example.invalid")
    (repository / "base.py").write_text(source, encoding="utf-8")
    prepare_git(repository, "add", "base.py")
    prepare_git(repository, "commit", "-q", "-m", "baseline A")
    commit_a = prepare_git(repository, "rev-parse", "HEAD")
    prepare_git(repository, "tag", "-a", "baseline-a", "-m", "annotated baseline A")
    return repository, commit_a


def audit_arguments(root, repository, revision, staged=False):
    arguments = [
        "audit",
        str(repository),
        "--diff-base",
        revision,
        "--mode",
        "normal",
        "--json-output",
        str(root / "findings.json"),
        "--report-output",
        str(root / "findings.md"),
    ]
    if staged:
        arguments.append("--staged")
    return arguments


def write_fixture_state(root, commit_a, commit_b, phase):
    (root / "fixture-state.json").write_text(
        json.dumps({"commit_a": commit_a, "commit_b": commit_b, "phase": phase}),
        encoding="utf-8",
    )


def revision_identity_inputs():
    """保留原源字节拒绝输入，再用明确新增的合法同范围输入验证 INDEX/WORKTREE。"""
    with audit_workspace() as root:
        repository, commit_a = prepare_repository(root, "value = 1\n")
        (repository / "later.py").write_text("value = 2\n", encoding="utf-8")
        write_fixture_state(root, commit_a, "", "alias")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            yield None, (audit_arguments(root, repository, "HEAD"),), {}
        prepare_git(repository, "add", "later.py")
        prepare_git(repository, "commit", "-q", "-m", "baseline B")
        commit_b = prepare_git(repository, "rev-parse", "HEAD")
        for phase, revision in (("full_sha", commit_a), ("tag", "baseline-a")):
            write_fixture_state(root, commit_a, commit_b, phase)
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                yield None, (audit_arguments(root, repository, revision),), {}
        (repository / "staged.py").write_text("staged = True\\n", encoding="utf-8")
        prepare_git(repository, "add", "staged.py")
        (repository / "worktree.py").write_text("worktree = True\\n", encoding="utf-8")
        (repository / "untracked.py").write_text(
            "untracked = True\\n", encoding="utf-8"
        )
        for phase, staged in (("index_malformed", True), ("worktree_malformed", False)):
            write_fixture_state(root, commit_a, commit_b, phase)
            (root / "findings.json").unlink(missing_ok=True)
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                yield None, (audit_arguments(root, repository, commit_a, staged),), {}
        for name in ("staged", "worktree", "untracked"):
            (repository / f"{name}.py").write_text(f"{name} = True\n", encoding="utf-8")
        prepare_git(repository, "add", "staged.py")
        for phase, staged in (("index", True), ("worktree", False)):
            write_fixture_state(root, commit_a, commit_b, phase)
            (root / "findings.json").unlink(missing_ok=True)
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                yield None, (audit_arguments(root, repository, commit_a, staged),), {}


def full_cli_revision_inputs():
    """真实冷启动、重复调用、HEAD 移动、旧 SHA/tag 以及无效修订。"""
    with audit_workspace() as root:
        repository, commit_a = prepare_repository(
            root, 'def base():\n    """Base."""\n    return 1\n'
        )
        (repository / "changed.py").write_text(
            'def changed():\n    """Changed."""\n    return 2\n', encoding="utf-8"
        )
        for phase in ("cold", "warm"):
            write_fixture_state(root, commit_a, "", phase)
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                yield None, (audit_arguments(root, repository, "HEAD"),), {}
        prepare_git(repository, "add", "changed.py")
        prepare_git(repository, "commit", "-q", "-m", "baseline B")
        commit_b = prepare_git(repository, "rev-parse", "HEAD")
        for phase, revision in (
            ("full_sha", commit_a),
            ("tag", "baseline-a"),
            ("invalid", "rqg-invalid-revision"),
        ):
            write_fixture_state(root, commit_a, commit_b, phase)
            (root / "findings.json").unlink(missing_ok=True)
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                yield None, (audit_arguments(root, repository, revision),), {}


def inflight_revision_inputs():
    """外部 git archive 进程触发实际提交；没有生产函数补丁或伪造查询结果。"""
    with audit_workspace() as root:
        repository, commit_a = prepare_repository(
            root, 'def base():\n    """Base."""\n    return 1\n'
        )
        (repository / "changed.py").write_text(
            'def changed():\n    """Changed."""\n    return 2\n', encoding="utf-8"
        )
        real_git = shutil.which("git")
        if real_git is None:
            raise FileNotFoundError("Git fixture requires git")
        commands = root / "commands"
        commands.mkdir()
        wrapper = commands / "git"
        wrapper.write_text(
            f"#!{sys.executable}\n"
            "import json, os, pathlib, subprocess, sys\n"
            f"repository = pathlib.Path({str(repository)!r})\n"
            f"real_git = {real_git!r}\n"
            f"trigger = pathlib.Path({str(root / 'head-move.json')!r})\n"
            f"commit_a = {commit_a!r}\n"
            "args = sys.argv[1:]\n"
            "if 'archive' in args and commit_a in args and pathlib.Path.cwd() == repository:\n"
            " try:\n"
            "  descriptor = os.open(str(trigger), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)\n"
            " except FileExistsError:\n"
            "  pass\n"
            " else:\n"
            '  (repository / \'moved.py\').write_text(\'def moved():\\n    """Moved."""\\n    return 3\\n\')\n'
            "  subprocess.run([real_git,'-C',str(repository),'add','moved.py'],check=True)\n"
            "  subprocess.run([real_git,'-C',str(repository),'commit','-q','-m','baseline B during audit'],check=True)\n"
            "  commit_b = subprocess.check_output([real_git,'-C',str(repository),'rev-parse','HEAD'],text=True).strip()\n"
            "  with os.fdopen(descriptor, 'w') as stream: json.dump({'commit_a':commit_a,'commit_b':commit_b},stream)\n"
            "os.execv(real_git, [real_git, *args])\n",
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
        previous_path = os.environ.get("PATH", "")
        os.environ["PATH"] = str(commands) + os.pathsep + previous_path
        write_fixture_state(root, commit_a, "", "moving")
        try:
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                yield None, (audit_arguments(root, repository, "HEAD"),), {}
        finally:
            os.environ["PATH"] = previous_path
        moved = json.loads((root / "head-move.json").read_text(encoding="utf-8"))
        write_fixture_state(root, commit_a, moved["commit_b"], "retry")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            yield None, (audit_arguments(root, repository, commit_a),), {}


def git_audit_observation(return_code):
    """只读取公开报告、退出状态和独立 Git 事实，供 Case 比较。"""
    root = audit_workspace_root()
    path = root / "findings.json"
    return {
        "return_code": return_code,
        "report": json.loads(path.read_text(encoding="utf-8"))
        if path.is_file()
        else None,
        "stderr": sys.stderr.getvalue(),
        "stdout": sys.stdout.getvalue(),
        "fixture": json.loads(
            (root / "fixture-state.json").read_text(encoding="utf-8")
        ),
        "movement": json.loads((root / "head-move.json").read_text(encoding="utf-8"))
        if (root / "head-move.json").is_file()
        else None,
    }


def revision_report_matches(observation, *, target, files, changed):
    """以事先固定的范围和提交 A 检查公开 JSON，不依赖缓存结构或私有调用次数。"""
    if observation["return_code"] not in {0, 3} or observation["report"] is None:
        return False
    document = observation["report"]
    scan = document["scan"]
    fixture = observation["fixture"]
    interface = scan["interface_diff"]
    return (
        document["schema"] == "repository-quality-guard/scan-report-v1"
        and scan["baseline_error"] == ""
        and isinstance(scan["baseline"], dict)
        and scan["baseline"]["revision"] == fixture["commit_a"]
        and scan["baseline"]["files_scanned"] == 1
        and interface["base"] == fixture["commit_a"]
        and scan["comparison_target"] == ("STAGED" if target == "INDEX" else target)
        and interface["target"] == target
        and scan["files_scanned"] == files
        and set(row["path"] for row in interface["changes"]) == changed
        and (
            fixture["phase"] in {"alias", "cold", "warm"}
            or fixture["commit_a"] != fixture["commit_b"]
        )
    )
