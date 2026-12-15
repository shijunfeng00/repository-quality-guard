"""统一 Audit 输入清单和职责分账的独立项目输入，不执行被测审计。"""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import subprocess

from test_support.native_schema_support import audit_workspace, prepare_git


SOURCE_MANIFEST_SCENARIOS = (
    ("support", "test"),
    ("resource_api", "production"),
    ("shared", "production"),
    ("factory", "production"),
    ("normal_diff", "test"),
    ("staged", "test"),
    ("removed_support", "missing"),
    ("non_regular", "non_regular"),
    ("staged_pytest_ini", "test"),
    ("staged_setup_cfg", "test"),
    ("staged_tox_ini", "test"),
)


_PRODUCTION = '''"""有真实公开入口的业务模块。"""

def execute(value: int) -> int:
    """返回调用方给定的值。"""
    return value
'''

_SUPPORT = '''"""给测试提供固定传输上下文；模块名没有测试含义。"""

from contextlib import contextmanager
from unittest.mock import patch

import service


@contextmanager
def fixed_input():
    """构造独立输入并在离开上下文时恢复测试补丁。"""
    with patch.object(service, "execute", return_value=7):
        yield 7


def broken_fixture():
    """故意保留真实测试代码错误，证明辅助模块仍接受检查。"""
    return MISSING_FIXTURE_VALUE


def create_entrypoint():
    """合法返回可调用对象的生产工厂。"""
    return service.execute
'''

_CASE = '''"""通过独立准备上下文测试真实业务入口。"""

from rqgtest import TestCase as Case

from support.plumbing import fixed_input
from service import execute


class ContractCase(Case):
    """独立给定业务输入与预期。"""

    def get_enterpoint(self):
        """由 TestUnit 调用真实入口。"""
        return execute

    def get_input_data(self):
        """把已声明的上下文生命周期交给测试输入。"""
        with fixed_input() as value:
            yield (value,)

    def get_output_data(self):
        """固定独立预期。"""
        yield 7
'''


@contextmanager
def source_manifest_input(scenario: str, artifact_name: str | None = None):
    """准备有真实项目配置、源码、vendor 排除和 Git 边界的公开 Audit 输入。

    Args:
        scenario: 独立固定的角色和快照情形。
        artifact_name: 仅用于独立验证输出归档的名称。

    Yields:
        正式 CLI 参数；源码与 JSON/Markdown 输出在断言期间保持存活。
    """
    with audit_workspace() as root:
        project = root / "project"
        project.mkdir()
        case = _CASE
        sources = {
            "pyproject.toml": (
                "[tool.repo_quality_guard]\n"
                'test_roots = ["checks"]\n'
                'exclude = [".git/**", "vendor/**"]\n'
            ),
            "service.py": _PRODUCTION,
            "support/plumbing.py": _SUPPORT,
            "checks/test_contract.py": case,
            "fork/src/lib.rs": "pub fn value() -> i32 { 1 }\n",
            "vendor/third_party.py": "value = 1\n",
            "notes.txt": "固定非源码资源，不应被当作业务源码。\n",
        }
        if scenario == "shared":
            sources["application.py"] = (
                "from support.plumbing import fixed_input\n"
                "def execute():\n    return fixed_input()\n"
            )
        elif scenario == "factory":
            case = case.replace(
                "from support.plumbing import fixed_input",
                "from support.plumbing import fixed_input, create_entrypoint",
            ).replace("return execute", "return create_entrypoint()")
        elif scenario == "resource_api":
            sources["support/plumbing.py"] = (
                '"""生产资源接口；测试准备调用不改变其业务职责。"""\n'
                "from contextlib import contextmanager\n"
                "@contextmanager\ndef fixed_input():\n    yield 7\n"
            )
        declared = scenario not in {"resource_api", "shared", "factory"}
        sources["pyproject.toml"] = sources["pyproject.toml"].replace(
            'test_roots = ["checks"]',
            'test_roots = ["checks", "support"]'
            if declared
            else 'test_roots = ["checks"]',
        )
        ini_configs = {
            "staged_pytest_ini": ("pytest.ini", "pytest"),
            "staged_setup_cfg": ("setup.cfg", "tool:pytest"),
            "staged_tox_ini": ("tox.ini", "pytest"),
        }
        if scenario in ini_configs:
            filename, section = ini_configs[scenario]
            sources.pop("pyproject.toml")
            sources[filename] = f"[{section}]\ntestpaths = checks support\n"
            sources.pop("vendor/third_party.py")
        sources["checks/test_contract.py"] = case
        for path, source in sources.items():
            target = project / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(source, encoding="utf-8")
        arguments = [
            "audit",
            str(project),
            "--json-output",
            str(root / "audit.json"),
            "--report-output",
            str(root / "audit.md"),
        ]
        if scenario in {
            "normal_diff",
            "staged",
            "removed_support",
            "non_regular",
            *ini_configs,
        }:
            prepare_git(project, "init", "-q")
            prepare_git(project, "config", "user.email", "scope@example.invalid")
            prepare_git(project, "config", "user.name", "Scope Fixture")
            test_file = project / "checks/test_contract.py"
            test_file.write_text(
                case
                if scenario in {"removed_support", "non_regular"}
                else case.replace(
                    "with fixed_input() as value:\n            yield (value,)",
                    "yield (7,)",
                ),
                encoding="utf-8",
            )
            prepare_git(project, "add", ".")
            prepare_git(project, "commit", "-qm", "fixed scope baseline")
            base = prepare_git(project, "rev-parse", "HEAD")
            test_file.write_text(case, encoding="utf-8")
            prepare_git(
                project,
                "update-index",
                "--add",
                "--cacheinfo",
                f"160000,{base},vendor/graph",
            )
            arguments.extend(["--diff-base", base])
            if scenario == "staged" or scenario in ini_configs:
                prepare_git(project, "add", "checks/test_contract.py")
                (project / "worktree_only.py").write_text(
                    "from support.plumbing import fixed_input\n", encoding="utf-8"
                )
                if scenario == "staged":
                    (project / "pyproject.toml").write_text(
                        sources["pyproject.toml"].replace(
                            '["checks", "support"]', '["checks"]'
                        ),
                        encoding="utf-8",
                    )
                else:
                    filename, section = ini_configs[scenario]
                    (project / filename).write_text(
                        f"[{section}]\ntestpaths = checks product\n", encoding="utf-8"
                    )
                arguments.append("--staged")
            elif scenario in {"removed_support", "non_regular"}:
                (project / "support/plumbing.py").unlink()
                if scenario == "non_regular":
                    (project / "support/plumbing.py").mkdir()
                test_file.write_text(
                    case.replace(
                        "from support.plumbing import fixed_input\n", ""
                    ).replace(
                        "with fixed_input() as value:\n            yield (value,)",
                        "yield (7,)",
                    ),
                    encoding="utf-8",
                )
        try:
            yield arguments
        finally:
            evidence = os.getenv("RQG_SCOPE_ARTIFACT_DIR")
            if evidence:
                destination = Path(evidence) / (artifact_name or scenario)
                destination.mkdir(parents=True, exist_ok=True)
                for filename in ("audit.json", "audit.md"):
                    output = root / filename
                    if output.is_file():
                        shutil.copy2(output, destination / filename)


def gitlink_identity_inputs():
    """同一 HEAD 和源码两次 Audit，仅改变父仓暂存的 Gitlink 指针。"""
    with source_manifest_input(
        "normal_diff", artifact_name="gitlink_identity"
    ) as arguments:
        project = Path(arguments[1])
        base = prepare_git(project, "rev-parse", "HEAD")
        expected = {"initial": base}
        identity = project.parent / "expected-gitlink.json"
        identity.write_text(json.dumps(expected), encoding="utf-8")
        yield ((arguments,), {})

        tree = prepare_git(project, "rev-parse", "HEAD^{tree}")
        second = prepare_git(
            project, "commit-tree", tree, "-p", base, "-m", "second dependency identity"
        )
        assert second != base and prepare_git(project, "rev-parse", "HEAD") == base
        prepare_git(
            project, "update-index", "--cacheinfo", f"160000,{second},vendor/graph"
        )
        expected["updated"] = second
        identity.write_text(json.dumps(expected), encoding="utf-8")
        yield ((arguments,), {})


def config_identity_inputs():
    """同一 HEAD 两次 normal Audit，只改变等长 pytest testpaths 声明。"""
    with source_manifest_input(
        "staged_pytest_ini", artifact_name="config_identity"
    ) as arguments:
        arguments.remove("--staged")
        config = Path(arguments[1]) / "pytest.ini"
        config.write_text("[pytest]\ntestpaths = checks support\n", encoding="utf-8")
        yield ((arguments,), {})
        config.write_text("[pytest]\ntestpaths = checks product\n", encoding="utf-8")
        yield ((arguments,), {})


@contextmanager
def unmerged_index_input():
    """准备仍有 stage 1/2/3 的真实 Git INDEX，不运行审计。"""
    with source_manifest_input(
        "normal_diff", artifact_name="unmerged_index"
    ) as arguments:
        project = Path(arguments[1])
        blob = prepare_git(project, "hash-object", "-w", "support/plumbing.py")
        prepare_git(project, "update-index", "--force-remove", "support/plumbing.py")
        unresolved = "".join(
            f"100644 {blob} {stage}\tsupport/plumbing.py\n" for stage in (1, 2, 3)
        )
        subprocess.run(
            ["git", "-C", str(project), "update-index", "--index-info"],
            input=unresolved,
            text=True,
            check=True,
            capture_output=True,
        )
        arguments.append("--staged")
        yield arguments
