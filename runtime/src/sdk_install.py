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

from runtime.install_tools import python_package_installer


def sdk_ready(wheel_lock: dict) -> bool:
    """Verify the installed SDK matches the locked runtime source and protocol.

    Args:
        wheel_lock: Bundled rqgtest version and source file digests.

    Returns:
        True when the resolved Python package provides the locked code and protocol.
    """
    try:
        if importlib.metadata.version("rqgtest") != wheel_lock["version"]:
            return False
        spec = importlib.util.find_spec("rqgtest")
        if spec is None or spec.origin is None:
            return False
        package = Path(spec.origin).parent
        source = "src/rqgtest/"
        for name, expected in wheel_lock["files"].items():
            if name.startswith(source):
                installed = package / name.removeprefix(source)
                if hashlib.sha256(installed.read_bytes()).hexdigest() != expected:
                    return False
        from rqgtest.protocol import validate_result_v1
    except (ImportError, OSError):
        return False
    return callable(validate_result_v1)


def ensure_sdk(root, source_override=None, no_build_isolation=False):
    """校验 rqgtest 源码后构建 wheel 并安装到当前 Python 环境。
    Args:
        root: RQG 仓库根目录。
        source_override: 可选的 rqgtest 源码目录，用于指定源码版本。
        no_build_isolation: 为 True 时要求 pip 使用当前环境构建。

    Returns:
        安装完成后返回 None；已满足锁定版本时直接返回。

    Raises:
        ValueError: 源码项目名、版本或锁定摘要不匹配时抛出。
        subprocess.CalledProcessError: wheel 安装失败时抛出。
    """
    lock = json.loads(
        (root / "runtime/dependencies.lock.json").read_text(encoding="utf8")
    )
    wheel = lock["python_wheels"]["rqgtest"]
    version = wheel["version"]
    if not source_override and sdk_ready(wheel):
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
            for name, expected in wheel["files"].items():
                if hashlib.sha256((work / name).read_bytes()).hexdigest() != expected:
                    raise ValueError(f"rqgtest 源码摘要不匹配: {name}")
            actual = {
                p.relative_to(work).as_posix() for p in work.rglob("*") if p.is_file()
            }
            if actual != set(wheel["files"]):
                raise ValueError("rqgtest 源码清单不匹配")
        ready = all(
            importlib.util.find_spec(module) for module in ("setuptools", "wheel")
        )
        options = ["--no-build-isolation"] if no_build_isolation or ready else []
        command, env = python_package_installer()
        subprocess.run(
            [
                *command,
                "--no-deps",
                "--no-cache-dir",
                "--force-reinstall",
                *options,
                str(work),
            ],
            stdout=sys.stderr,
            env=env,
            check=True,
        )
