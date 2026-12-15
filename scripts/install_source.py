"""在当前虚拟环境准备 RQG，复用已安装的工具，缺项从源码构建。"""

import argparse
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]
SDK_REV = "5d2ef08abc7aedecedfcd6e7d27934f5daa1ba93"


def sdk_ready(version):
    """检查已安装包的版本和运行协议。"""
    try:
        if importlib.metadata.version("rqgtest") != version:
            return False
        from rqgtest.protocol import validate_result_v1
    except (ImportError, importlib.metadata.PackageNotFoundError):
        return False
    return callable(validate_result_v1)


def locate_sdk(directory, version):
    """自动查找独立 SDK，克隆来源固定到已验证的发布提交。"""
    for source in (ROOT / "packages/rqgtest", ROOT.parent / "rqgtest"):
        if (source / "pyproject.toml").is_file():
            return source
    bundle = ROOT.parent / f"rqgtest-{version}-docs.bundle"
    remote = (
        str(bundle)
        if bundle.is_file()
        else "https://github.com/shijunfeng00/rqgtest.git"
    )
    checkout = directory / "checkout"
    subprocess.run(
        ["git", "clone", "--quiet", "--no-checkout", remote, str(checkout)], check=True
    )
    subprocess.run(
        ["git", "-C", str(checkout), "checkout", "--quiet", "--detach", SDK_REV],
        check=True,
    )
    return checkout


def ensure_sdk(args):
    """仅在缺失、版本不对或指定源目录时构建临时 wheel。"""
    lock = json.loads(
        (ROOT / "runtime/dependencies.lock.json").read_text(encoding="utf8")
    )
    version = lock["python_wheels"]["rqgtest"]["version"]
    if not args.rqgtest_source and sdk_ready(version):
        print(f"复用 rqgtest {version}", flush=True)
        return
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        source = args.rqgtest_source or locate_sdk(directory, version)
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
        ready = all(
            importlib.util.find_spec(module) for module in ("setuptools", "wheel")
        )
        options = ["--no-build-isolation"] if args.no_build_isolation or ready else []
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
            check=True,
        )


def existing_graph(binary):
    """核对已配置、环境内或 PATH 上的 Graph 是否提供当前查询入口。"""
    explicit = os.getenv("RQG_GRAPH_CLI")
    candidates = [explicit] if explicit else [binary, shutil.which("rqg-graph")]
    for candidate in candidates:
        if not candidate:
            continue
        try:
            result = subprocess.run(
                [str(candidate), "--help"], capture_output=True, text=True, timeout=15
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode == 0 and all(
            op in result.stdout + result.stderr
            for op in (
                "declarations",
                "references",
                "calls",
                "flow-state",
                "contract-evidence",
            )
        ):
            return candidate
    if explicit:
        raise ValueError("RQG_GRAPH_CLI 无效，请修正或取消该覆盖后重新安装")
    return None


def ensure_graph(rebuild):
    """只在缺少原生 CLI 或显式要求时使用 Cargo 构建。"""
    binary = (
        Path(sys.prefix) / "bin" / ("rqg-graph.exe" if os.name == "nt" else "rqg-graph")
    )
    if not rebuild:
        existing = existing_graph(binary)
        if existing:
            print(f"复用 Graph {existing}")
            return
    with tempfile.TemporaryDirectory() as output:
        graph = Path(output) / "graph"
        subprocess.run(
            [sys.executable, str(ROOT / "rqg/graph/crates/restore.py"), str(graph)],
            check=True,
        )
        env = dict(os.environ)
        env.setdefault("CARGO_TARGET_DIR", output)
        subprocess.run(
            [
                "cargo",
                "install",
                "--locked",
                "--debug",
                "--features",
                "flow",
                "--path",
                str(graph),
                "--root",
                sys.prefix,
                "--force",
            ],
            env=env,
            check=True,
            cwd=graph,
        )
    subprocess.run([str(binary), "--help"], check=True)
    print(f"RQG_GRAPH_CLI={binary}")


def main():
    """准备 SDK、锁定依赖和 Graph。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--rqgtest-source", type=Path, help="显式指定可信 SDK，强制重装"
    )
    parser.add_argument(
        "--no-build-isolation", action="store_true", help="使用环境内的构建依赖"
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--skip-graph", action="store_true", help="只安装 SDK 和运行依赖"
    )
    group.add_argument(
        "--rebuild-graph", action="store_true", help="强制重建当前源码的 Graph"
    )
    args = parser.parse_args()
    if sys.prefix == sys.base_prefix:
        parser.error("请在虚拟环境中运行")
    ensure_sdk(args)
    subprocess.run(
        [sys.executable, str(ROOT / "runtime/install_dependencies.py"), str(ROOT)],
        check=True,
    )
    if not args.skip_graph:
        ensure_graph(args.rebuild_graph)


if __name__ == "__main__":
    main()
