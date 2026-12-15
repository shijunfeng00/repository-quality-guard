"""构建准备只恢复同字节文件的 mtime，错误输入不得产生部分修改。"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import tempfile

from rqgtest import CaseConfig, Outcome, TestCase

from scripts.prepare_graph_build_source import prepare_build_source


class GraphBuildSourcePreparationCase(TestCase):
    """同字节输入避免缓存失效，真实修改与原 cache 保持原值。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return prepare_build_source

    def get_input_data(self):
        for apply in (False, True):
            with tempfile.TemporaryDirectory(prefix="rqg-build-source-") as directory:
                root = Path(directory)
                source, cache = root / "source", root / "cache"
                files = {
                    "runtime/rqggraph/Cargo.toml": b"manifest\n",
                    "runtime/rqggraph/Cargo.lock": b"lock\n",
                    "runtime/rqggraph/crates/workspace-hack/build.rs": b"fn main() {}\n",
                    "runtime/rqggraph/src/main.rs": b"changed native source\n",
                    "README.md": b"unchanged non-build source\n",
                }
                for relative, content in files.items():
                    current, cached = source / relative, cache / relative
                    current.parent.mkdir(parents=True, exist_ok=True)
                    cached.parent.mkdir(parents=True, exist_ok=True)
                    current.write_bytes(content)
                    cached.write_bytes(b"old native source\n" if relative.endswith("src/main.rs") else content)
                    os.utime(current, ns=(1_900_000_000_000_000_000, 1_900_000_000_000_000_000))
                    os.utime(cached, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
                manifest = root / "source.sha256"
                manifest.write_text("".join(
                    f"{hashlib.sha256(content).hexdigest()}  {relative}\n"
                    for relative, content in files.items()
                ), encoding="utf-8")
                yield ((source, cache, manifest), {"apply": apply})

    def get_output_data(self):
        yield ("dry-run", 1_900_000_000_000_000_000)
        yield ("applied", 1_700_000_000_000_000_000)

    def equals(self, expected, actual):
        mode, reusable_mtime = expected
        source, cache = Path(actual["source"]), Path(actual["cache_source"])
        for relative in (
            "runtime/rqggraph/Cargo.toml", "runtime/rqggraph/Cargo.lock",
            "runtime/rqggraph/crates/workspace-hack/build.rs",
        ):
            if (source / relative).stat().st_mtime_ns != reusable_mtime:
                return False
        return (
            actual["mode"] == mode
            and actual["verified_files"] == 5
            and actual["mtime_reuse_files"] == 3
            and actual["cargo_manifest_path"] == str(cache / "runtime/rqggraph/Cargo.toml")
            and (source / "runtime/rqggraph/src/main.rs").stat().st_mtime_ns == 1_900_000_000_000_000_000
            and (source / "runtime/rqggraph/src/main.rs").read_bytes() == b"changed native source\n"
            and (source / "README.md").stat().st_mtime_ns == 1_900_000_000_000_000_000
            and (cache / "runtime/rqggraph/src/main.rs").read_bytes() == b"old native source\n"
            and all(path.stat().st_mtime_ns == 1_700_000_000_000_000_000 for path in cache.rglob("*") if path.is_file())
        )


class GraphBuildSourceRejectionCase(TestCase):
    """清单末尾损坏或共享 inode 时，先拒绝再修改任何时间戳。"""

    def __init__(self):
        super().__init__(type=Outcome.EXCEPTION, config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return prepare_build_source

    def get_input_data(self):
        for failure in ("bad_manifest", "shared_inode"):
            root = Path(tempfile.gettempdir()) / f"rqg-build-source-reject-{os.getpid()}-{failure}"
            root.mkdir()
            try:
                source_root, cache_root = root / "source", root / "cache"
                paths = (
                    "runtime/rqggraph/Cargo.toml", "runtime/rqggraph/Cargo.lock",
                    "runtime/rqggraph/crates/workspace-hack/build.rs",
                )
                for relative in paths:
                    source, cached = source_root / relative, cache_root / relative
                    source.parent.mkdir(parents=True, exist_ok=True)
                    cached.parent.mkdir(parents=True, exist_ok=True)
                    source.write_bytes(b"same\n")
                    cached.write_bytes(b"same\n")
                    os.utime(source, ns=(1_900_000_000_000_000_000, 1_900_000_000_000_000_000))
                    os.utime(cached, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
                if failure == "shared_inode":
                    (cache_root / paths[-1]).unlink()
                    os.link(source_root / paths[-1], cache_root / paths[-1])
                digest = hashlib.sha256(b"same\n").hexdigest()
                manifest = root / "source.sha256"
                manifest.write_text("".join(
                    f"{'0' * 64 if failure == 'bad_manifest' and relative == paths[-1] else digest}  {relative}\n"
                    for relative in paths
                ), encoding="utf-8")
                yield ((source_root, cache_root, manifest), {"apply": True})
            finally:
                shutil.rmtree(root)

    def get_output_data(self):
        yield "bad_manifest"
        yield "shared_inode"

    def equals(self, expected, actual):
        source = Path(tempfile.gettempdir()) / f"rqg-build-source-reject-{os.getpid()}-{expected}" / "source"
        return isinstance(actual, ValueError) and source.is_dir() and all(
            path.stat().st_mtime_ns == 1_900_000_000_000_000_000
            for path in source.rglob("*") if path.is_file()
        )
