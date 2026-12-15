"""正式 ZIP 排除可再生 Graph 数据库，保留配置、源码、依赖和 Git 历史。"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import zipfile

from rqgtest import CaseConfig, TestCase

from maintainer.build_release import build
from runtime.src.integrity import seal_release_tree, verify_release_integrity


class ReleaseGraphCacheBoundaryCase(TestCase):
    """用完整封存候选验证实际 ZIP；RQG_RELEASE_TEST_SOURCE 可指定候选目录。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return build

    def get_input_data(self):
        source = Path(
            os.environ.get(
                "RQG_RELEASE_TEST_SOURCE", str(Path(__file__).resolve().parents[1])
            )
        )
        with tempfile.TemporaryDirectory(prefix="rqg-release-cache-case-") as directory:
            root = Path(directory)
            fixture = root / "source"
            # Replace potentially multi-GB local cache inputs with small,
            # controlled files. The production builder performs the exclusion.
            shutil.copytree(
                source,
                fixture,
                ignore=shutil.ignore_patterns(".bifrost", "__pycache__"),
                symlinks=True,
            )
            for relative in (
                ".bifrost/cache/bifrost_cache.v311.db",
                ".bifrost/cache/bifrost_cache.v311.db-wal",
                ".bifrost/cache/bifrost_cache.v311.db-shm",
                ".bifrost/cache/bifrost_cache.v311.db.initial-build.lock",
                "packaging-case/.bifrost/cache/future-format.bin",
            ):
                path = fixture / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"regenerable graph cache\n")
            for relative, content in (
                (".bifrost/project.toml", b'project = "preserved"\n'),
                ("packaging-case/.bifrost/project.toml", b'project = "nested"\n'),
                ("packaging-case/cache/source.py", b"ANSWER = 42\n"),
                ("packaging-case/source.db", b"required source data\n"),
                (
                    "runtime/rqggraph/crates/bifrost-core/migrations/cache/packaging-case.sql",
                    b"CREATE TABLE required_source (id INTEGER);\n",
                ),
            ):
                path = fixture / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
            seal_release_tree(fixture, "skill")
            yield ((fixture, root / "candidate.zip"), {})

    def get_output_data(self):
        yield {
            "excluded_prefixes": (
                "offline/",
                ".bifrost/cache/",
                "packaging-case/.bifrost/cache/",
            ),
            "preserved": {
                ".bifrost/project.toml": b'project = "preserved"\n',
                "packaging-case/.bifrost/project.toml": b'project = "nested"\n',
                "packaging-case/cache/source.py": b"ANSWER = 42\n",
                "packaging-case/source.db": b"required source data\n",
                "runtime/rqggraph/crates/bifrost-core/migrations/cache/packaging-case.sql": (
                    b"CREATE TABLE required_source (id INTEGER);\n"
                ),
            },
            "required": (
                "SKILL.md",
                "metadata/MANIFEST.sha256",
                "metadata/RELEASE.lock",
                "profiles/qg-example-profile/profile.json",
                "runtime/rqggraph/Cargo.lock",
                "runtime/rqggraph/crates/bifrost-core/Cargo.toml",
                ".git/HEAD",
            ),
        }

    def equals(self, expected, actual):
        if not actual.is_file() or not zipfile.is_zipfile(actual):
            return False
        source = actual.parent / "source"
        prefix = "repository-quality-guard/"
        with zipfile.ZipFile(actual) as archive:
            paths = {name.removeprefix(prefix) for name in archive.namelist()}
            if any(
                any(path.startswith(excluded) for path in paths)
                for excluded in expected["excluded_prefixes"]
            ):
                return False
            if not set(expected["preserved"]).union(expected["required"]) <= paths:
                return False
            for relative, content in expected["preserved"].items():
                if archive.read(prefix + relative) != content:
                    return False
            for relative in expected["required"]:
                if archive.read(prefix + relative) != (source / relative).read_bytes():
                    return False
            restored_root = actual.parent / "restored"
            archive.extractall(restored_root)
        restored = restored_root / "repository-quality-guard"
        for arguments in (("rev-parse", "HEAD"), ("show-ref",)):
            original = subprocess.check_output(["git", "-C", str(source), *arguments])
            recovered = subprocess.run(
                ["git", "-C", str(restored), *arguments],
                capture_output=True,
                check=False,
            )
            if recovered.returncode or recovered.stdout != original:
                return False
        history = subprocess.run(
            ["git", "-C", str(restored), "fsck", "--full", "--no-reflogs"],
            capture_output=True,
            check=False,
        )
        if history.returncode:
            return False
        values = {}
        for line in (restored / "metadata/RELEASE.lock").read_text().splitlines():
            key, value = line.split("=", 1)
            values[key] = value
        result = verify_release_integrity(
            {
                "REPO_QUALITY_GUARD_HOME": str(restored),
                "REPO_QUALITY_GUARD_RELEASE_SEAL": values["manifest_sha256"],
            }
        )
        return result.passed
