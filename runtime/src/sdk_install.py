"""从同仓库的锁定源码构建并安装 rqgtest。"""

import hashlib
import importlib.metadata
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib


def sdk_ready(version):
    """检查已安装包的版本和运行协议。"""
    try:
        if importlib.metadata.version("rqgtest") != version:
            return False
        from rqgtest.protocol import validate_result_v1
    except (ImportError, importlib.metadata.PackageNotFoundError):
        return False
    return callable(validate_result_v1)


def ensure_sdk(root, source_override=None, no_build_isolation=False):
    """仅在缺失、版本不对或指定源目录时构建临时 wheel。"""
    lock = json.loads(
        (root / "runtime/dependencies.lock.json").read_text(encoding="utf8")
    )
    version = lock["python_wheels"]["rqgtest"]["version"]
    if not source_override and sdk_ready(version):
        print(f"复用 rqgtest {version}", flush=True)
        return
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        source = source_override or root / "runtime/rqgtest"
        project = tomllib.loads((source / "pyproject.toml").read_text(encoding="utf8"))[
            "project"
        ]
        if project["name"] != "rqgtest" or project["version"] != version:
            raise ValueError(f"{source} 与 rqgtest {version} 不匹配")
        work = directory / "rqgtest"
        work.mkdir()
        for name in ("pyproject.toml", "README.md", "LICENSE"):
            shutil.copyfile(source / name, work / name)
        shutil.copytree(
            source / "src" / "rqgtest",
            work / "src" / "rqgtest",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        if not source_override:
            for name, expected in lock["python_wheels"]["rqgtest"]["files"].items():
                if hashlib.sha256((work / name).read_bytes()).hexdigest() != expected:
                    raise ValueError(f"rqgtest 源码摘要不匹配: {name}")
            actual = {
                p.relative_to(work).as_posix() for p in work.rglob("*") if p.is_file()
            }
            if actual != set(lock["python_wheels"]["rqgtest"]["files"]):
                raise ValueError("rqgtest 源码清单不匹配")
        ready = all(
            importlib.util.find_spec(module) for module in ("setuptools", "wheel")
        )
        options = ["--no-build-isolation"] if no_build_isolation or ready else []
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "install",
                "--no-deps",
                "--no-cache-dir",
                "--force-reinstall",
                *options,
                str(work),
            ],
            stdout=sys.stderr,
            check=True,
        )
