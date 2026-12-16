"""在当前虚拟环境准备 RQG，复用已安装的工具，缺项从源码构建。"""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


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


def ensure_graph(rebuild, *, build_type=None):
    """Serialize explicit installation and first-use builds in the same environment."""
    from runtime.install_dependencies import (
        _bootstrap_single_flight,
        load_bootstrap_settings,
    )

    with _bootstrap_single_flight(load_bootstrap_settings()):
        _build_graph(rebuild, build_type=build_type)


def _build_graph(rebuild, *, build_type=None):
    """Check existing Graph after acquiring the bootstrap lock."""
    binary = (
        Path(sys.prefix) / "bin" / ("rqg-graph.exe" if os.name == "nt" else "rqg-graph")
    )
    debug = build_type == "debug"
    if not (rebuild or build_type):
        existing = existing_graph(binary)
        if existing:
            print(f"复用 Graph {existing}")
            return
    with tempfile.TemporaryDirectory() as output:
        graph = Path(output) / "graph"
        subprocess.run(
            [
                sys.executable,
                str(ROOT / "runtime/rqggraph/crates/restore.py"),
                str(graph),
            ],
            stdout=sys.stderr,
            check=True,
        )
        env = dict(os.environ)
        env.setdefault("CARGO_TARGET_DIR", output)
        if build_type and not debug:
            env["CARGO_PROFILE_RELEASE_LTO"] = build_type.removesuffix("-lto")
        subprocess.run(
            [
                "cargo",
                "install",
                "--locked",
                "--profile",
                "dev" if debug else "release",
                "--features",
                "flow",
                "--path",
                str(graph),
                "--root",
                sys.prefix,
                "--force",
            ],
            env=env,
            stdout=sys.stderr,
            check=True,
            cwd=graph,
        )
    subprocess.run([str(binary), "--help"], check=True, stdout=subprocess.DEVNULL)
    print(f"RQG_GRAPH_CLI={binary}", file=sys.stderr)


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
    group.add_argument(
        "--debug-graph", action="store_true", help="用开发配置强制重建 Graph，默认构建使用 Release + Fat LTO"
    )
    group.add_argument(
        "--build_type", choices=("fat-lto", "thin-lto", "debug"),
        help="显式指定 Graph 编译方式并强制重建，默认新构建使用 fat-lto",
    )
    args = parser.parse_args()
    if sys.prefix == sys.base_prefix:
        parser.error("请在虚拟环境中运行")
    sys.path.insert(0, str(ROOT))
    from runtime.src.sdk_install import ensure_sdk

    ensure_sdk(ROOT, args.rqgtest_source, args.no_build_isolation)
    subprocess.run(
        [sys.executable, str(ROOT / "runtime/install_dependencies.py"), str(ROOT)],
        check=True,
    )
    if not args.skip_graph:
        ensure_graph(args.rebuild_graph, build_type="debug" if args.debug_graph else args.build_type)

    from scripts.rqg import install

    install(ROOT)


if __name__ == "__main__":
    main()
