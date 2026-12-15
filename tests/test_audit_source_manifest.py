"""公开 Audit 的唯一输入职责、生产反例与 Git 快照隔离。"""

import hashlib
from contextlib import redirect_stderr
import io
import json
import os
from pathlib import Path
import shutil
import sys

from rqgtest import CaseConfig, TestCase

from scripts.quality_guard import main
from test_support.native_schema_support import audit_workspace_root
from test_support.source_manifest_inputs import (
    SOURCE_MANIFEST_SCENARIOS,
    source_manifest_input,
    gitlink_identity_inputs,
    config_identity_inputs,
    unmerged_index_input,
)


class AuditSourceManifestCase(TestCase):
    """真实辅助进入测试分账，业务入口和混合消费者仍接受生产门禁。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """调用正式 Audit，不访问内部角色判定函数。"""
        return main

    def get_input_data(self):
        """同一独立源码组合覆盖准备、调用、别名与快照边界。"""
        for scenario, _role in SOURCE_MANIFEST_SCENARIOS:
            with source_manifest_input(scenario) as arguments:
                yield ((arguments,), {})

    def get_output_data(self):
        """角色预期由固定真实职责给定，不从被测清单派生。"""
        yield from SOURCE_MANIFEST_SCENARIOS

    def equals(self, expected, actual):
        """检查完整公开清单、源身份、测试错误和生产补丁门禁。"""
        if actual not in {0, 3}:
            return False
        scenario, role = expected
        root = audit_workspace_root()
        report = json.loads((root / "audit.json").read_text(encoding="utf-8"))
        scan = report["scan"]
        manifest = scan["source_manifest"]
        files = manifest["files"]
        helper = files["support/plumbing.py"]
        if scenario in {"removed_support", "non_regular"}:
            markdown = (root / "audit.md").read_text(encoding="utf-8")
            test_changes = markdown.split("RQG:AUTO:BEGIN test_changed_files", 1)[
                1
            ].split("RQG:AUTO:END test_changed_files", 1)[0]
            return (
                helper["role"] == role
                and helper["sha256"] is None
                and "support/plumbing.py" not in manifest["source_paths"]
                and manifest["base"]["files"]["support/plumbing.py"]["role"] == "test"
                and scan["test_summary"]["baseline"]["files_scanned"] == 2
                and scan["baseline"]["files_scanned"] == 1
                and "support/plumbing.py" in test_changes
                and not any(
                    row["path"] == "support/plumbing.py" for row in scan["findings"]
                )
            )
        production_patch = any(
            item["code"] == "QG186" and item["path"] == "support/plumbing.py"
            for item in scan["findings"]
        )
        quality = scan["test_findings"] if role == "test" else scan["findings"]
        fixture_error = any(
            item["path"] == "support/plumbing.py" and item["code"] == "RUF:F821"
            for item in quality
        )
        markdown = (root / "audit.md").read_text(encoding="utf-8")
        valid = (
            manifest["schema"] == "rqg.source-inputs.v1"
            and manifest["root"] == str(root / "project")
            and helper["role"] == role
            and helper["sha256"]
            == hashlib.sha256(
                (root / "project/support/plumbing.py").read_bytes()
            ).hexdigest()
            and files["service.py"]["role"] == "production"
            and files["checks/test_contract.py"]["role"] == "test"
            and all(
                files[path]["role"] == "project_config"
                and len(files[path]["sha256"]) == 64
                for path in manifest["project_config_paths"]
            )
            and ("support" in manifest["selection_policy"]["test_roots"])
            == (role == "test")
            and files["fork/src/lib.rs"]["role"] == "production"
            and files["fork/src/lib.rs"]["language"] == "rust"
            and "fork/src/lib.rs" in manifest["syntax_candidate_paths"]
            and "fork/src/lib.rs" in manifest["unsupported_paths"]
            and "vendor/third_party.py" not in manifest["source_paths"]
            and production_patch
            == (role == "production" and scenario != "resource_api")
            and (fixture_error or scenario == "resource_api")
            and "RQG:AUTO:BEGIN source_inputs" in markdown
            and "`support/plumbing.py`" in markdown
            and helper["sha256"] in markdown
        )
        if scenario in {
            "normal_diff",
            "staged",
            "staged_pytest_ini",
            "staged_setup_cfg",
            "staged_tox_ini",
        }:
            valid = valid and (
                report["audit"]["mode"] == "normal"
                and scan["baseline"] is not None
                and manifest["base"]["files"]["support/plumbing.py"]["role"] == "test"
                and scan["test_summary"]["baseline"]["files_scanned"] == 2
                and files["vendor/graph"]["role"] == "gitlink"
                and len(files["vendor/graph"]["git_object"]) == 40
            )
        if scenario.startswith("staged"):
            valid = (
                valid
                and manifest["snapshot"] == "INDEX"
                and "worktree_only.py" not in files
            )
        return valid


class AuditGitlinkInputIdentityCase(TestCase):
    """公开清单的依赖身份变化不能被相同源码的完整报告缓存掩盖。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """执行真实 normal Audit 与其已有完整报告缓存。"""
        return main

    def get_input_data(self):
        """同源、同 HEAD、同 base，只改变已暂存的依赖指针。"""
        yield from gitlink_identity_inputs()

    def get_output_data(self):
        """两个独立 Git 对象身份必须依次公开。"""
        yield "initial"
        yield "updated"

    def equals(self, expected, actual):
        """用输入 Git 对象核清单；不以实现的缓存状态字符串作为预期。"""
        if actual not in {0, 3}:
            return False
        root = audit_workspace_root()
        identities = json.loads((root / "expected-gitlink.json").read_text())
        report = json.loads((root / "audit.json").read_text())
        evidence = os.getenv("RQG_SCOPE_ARTIFACT_DIR")
        if evidence:
            destination = Path(evidence) / f"gitlink_{expected}"
            destination.mkdir(parents=True, exist_ok=True)
            for filename in ("audit.json", "audit.md", "expected-gitlink.json"):
                shutil.copy2(root / filename, destination / filename)
        manifest = report["scan"]["source_manifest"]
        return (
            report["audit"]["mode"] == "normal"
            and manifest["files"]["vendor/graph"]["git_object"] == identities[expected]
            and manifest["base"]["snapshot"] == identities["initial"]
        )


class AuditRoleConfigIdentityCase(TestCase):
    """配置正文等长变化仍必须刷新公开职责与真实质量分账。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """调用真实 normal Audit。"""
        return main

    def get_input_data(self):
        """真实项目声明在两次审计之间改变，源码保持相同。"""
        yield from config_identity_inputs()

    def get_output_data(self):
        """先声明测试目录，随后从项目角色声明中撤回该目录。"""
        yield "test"
        yield "production"

    def equals(self, expected, actual):
        """比较公开角色、内容身份及补丁门禁，不读取缓存实现。"""
        if actual not in {0, 3}:
            return False
        root = audit_workspace_root()
        document = json.loads((root / "audit.json").read_text())
        scan = document["scan"]
        files = scan["source_manifest"]["files"]
        evidence = os.getenv("RQG_SCOPE_ARTIFACT_DIR")
        if evidence:
            destination = Path(evidence) / f"config_{expected}"
            destination.mkdir(parents=True, exist_ok=True)
            for filename in ("audit.json", "audit.md"):
                shutil.copy2(root / filename, destination / filename)
        return (
            files["support/plumbing.py"]["role"] == expected
            and files["pytest.ini"]["sha256"]
            == hashlib.sha256((root / "project/pytest.ini").read_bytes()).hexdigest()
            and any(
                row["path"] == "support/plumbing.py" and row["code"] == "QG186"
                for row in scan["findings"]
            )
            == (expected == "production")
        )


class AuditUnmergedInputCase(TestCase):
    """无法确定唯一 INDEX 输入时失败，不发布缺文件的清单。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """通过公开 Audit 请求真实未合并索引。"""
        return main

    def get_input_data(self):
        """保持正常工作树源码，只有 INDEX 存在三阶段冲突。"""
        with unmerged_index_input() as arguments, redirect_stderr(io.StringIO()):
            yield ((arguments,), {})

    def get_output_data(self):
        """明确失败且不生成部分报告。"""
        yield 2

    def equals(self, expected, actual):
        """同时核失败退出、真实冲突原因和没有伪装完成的输出。"""
        root = audit_workspace_root()
        message = sys.stderr.getvalue()
        evidence = os.getenv("RQG_SCOPE_ARTIFACT_DIR")
        if evidence:
            destination = Path(evidence) / "unmerged_index"
            destination.mkdir(parents=True, exist_ok=True)
            (destination / "stderr.txt").write_text(message, encoding="utf-8")
        return (
            actual == expected
            and "Git INDEX 输入尚未解决合并" in message
            and not (root / "audit.json").exists()
            and not (root / "audit.md").exists()
        )
