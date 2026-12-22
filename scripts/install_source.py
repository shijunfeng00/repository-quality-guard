"""在当前虚拟环境准备 RQG，复用已安装的工具，缺项从源码构建。"""

import argparse
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def main():
    """准备 SDK、锁定依赖和 Graph。

    Returns:
        无返回值。完成源码环境依赖准备和命令绑定。
    """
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
        "--debug-graph",
        action="store_true",
        help="用开发配置强制重建 Graph，默认构建使用 Release + Thin LTO",
    )
    parser.add_argument(
        "--build_type",
        choices=("fat-lto", "thin-lto", "debug"),
        help="选择 Graph 编译方式，默认新构建使用 thin-lto",
    )
    args = parser.parse_args()
    if args.build_type and (args.skip_graph or args.debug_graph):
        parser.error("--build_type 不能与 --skip-graph 或 --debug-graph 一起使用")
    if sys.version_info < (3, 11):
        parser.error("需要 Python 3.11 或更高版本，请用受支持的 Python 创建虚拟环境")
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
        from runtime.install_dependencies import ensure_graph

        ensure_graph(
            args.rebuild_graph or args.debug_graph,
            build_type="debug" if args.debug_graph else args.build_type,
        )

    from scripts.rqg import install

    install(ROOT)


if __name__ == "__main__":
    main()
