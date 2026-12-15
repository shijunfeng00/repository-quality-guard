"""显式 Bifrost 补丁清单必须覆盖全部且仅覆盖已审阅的工作树差异。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import tempfile

from rqgtest import CaseConfig, Outcome, TestCase

from scripts.build_graph_incremental import verify_bifrost_overlay


class GraphBuildOverlayCase(TestCase):
    """已编译四文件与新增已审阅路径均要求逐文件身份一致。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return verify_bifrost_overlay

    def get_input_data(self):
        for count in (4, 5):
            with tempfile.TemporaryDirectory(prefix="rqg-overlay-") as directory:
                root = Path(directory)
                bifrost = root / "bifrost"
                paths = (
                    "bifrost-analysis/src/analyzer/semantic/icfg.rs",
                    "bifrost-analysis/src/analyzer/semantic/workspace_oracle/value_flow.rs",
                    "bifrost-python-analysis/src/analyzer/python/semantic.rs",
                    "bifrost-semantic/src/analyzer/semantic/icfg.rs",
                    "bifrost-js-ts/src/tsconfig.rs",
                )[:count]
                for relative in paths:
                    path = bifrost / relative
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(b"baseline\n")
                subprocess.run(["git", "init", "--quiet", str(bifrost)], check=True)
                subprocess.run(["git", "-C", str(bifrost), "add", "."], check=True)
                subprocess.run([
                    "git", "-C", str(bifrost), "-c", "user.name=shijunfeng",
                    "-c", "user.email=1195885687@qq.com", "commit", "--quiet", "-m", "fixture",
                ], check=True)
                for relative in paths:
                    (bifrost / relative).write_bytes(b"changed\n")
                manifest = root / "overlay.json"
                manifest.write_text(json.dumps({
                    "schema": "rqg-bifrost-overlay-v1",
                    "base_commit": "01277c6b61357f2196e1dfd4a7e36c8c4c14fbf1",
                    "validation_status": "BUILT" if count == 4 else "SOURCE_UNBUILT",
                    "files": {relative: hashlib.sha256(b"changed\n").hexdigest() for relative in paths},
                }), encoding="utf-8")
                yield ((bifrost, manifest), {})

    def get_output_data(self):
        yield 4
        yield 5

    def equals(self, expected, actual):
        return len(actual) == expected and all(
            digest == hashlib.sha256(b"changed\n").hexdigest() for digest in actual.values()
        )


class GraphBuildOverlayRejectionCase(TestCase):
    """错误摘要、未列出的变更、未审阅文件与缺少清单均应拒绝。"""

    def __init__(self):
        super().__init__(type=Outcome.EXCEPTION, config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return verify_bifrost_overlay

    def get_input_data(self):
        for failure in ("wrong_hash", "missing_path", "unreviewed_path", "no_manifest"):
            with tempfile.TemporaryDirectory(prefix="rqg-overlay-reject-") as directory:
                root = Path(directory)
                bifrost = root / "bifrost"
                relative = "bifrost-semantic/src/analyzer/semantic/icfg.rs"
                path = bifrost / relative
                path.parent.mkdir(parents=True)
                path.write_bytes(b"baseline\n")
                subprocess.run(["git", "init", "--quiet", str(bifrost)], check=True)
                subprocess.run(["git", "-C", str(bifrost), "add", "."], check=True)
                subprocess.run([
                    "git", "-C", str(bifrost), "-c", "user.name=shijunfeng",
                    "-c", "user.email=1195885687@qq.com", "commit", "--quiet", "-m", "fixture",
                ], check=True)
                path.write_bytes(b"changed\n")
                files = {relative: hashlib.sha256(b"changed\n").hexdigest()}
                if failure == "wrong_hash":
                    files[relative] = "0" * 64
                if failure in {"missing_path", "unreviewed_path"}:
                    extra = "bifrost-js-ts/src/tsconfig.rs" if failure == "missing_path" else "bifrost-store/src/lib.rs"
                    extra_path = bifrost / extra
                    extra_path.parent.mkdir(parents=True)
                    extra_path.write_bytes(b"unexpected\n")
                    if failure == "unreviewed_path":
                        files[extra] = hashlib.sha256(b"unexpected\n").hexdigest()
                manifest = root / "overlay.json"
                manifest.write_text(json.dumps({
                    "schema": "rqg-bifrost-overlay-v1",
                    "base_commit": "01277c6b61357f2196e1dfd4a7e36c8c4c14fbf1",
                    "files": files,
                }), encoding="utf-8")
                yield ((bifrost, None if failure == "no_manifest" else manifest), {})

    def get_output_data(self):
        yield ValueError
        yield ValueError
        yield ValueError
        yield ValueError

    def equals(self, expected, actual):
        return isinstance(actual, expected)
