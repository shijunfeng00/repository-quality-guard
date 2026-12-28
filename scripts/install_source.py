"""安装 RQG 源码，复用当前工具，按需补齐依赖。"""

import argparse
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def main(argv=None):
    """Parse source installation modes and invoke the selected installer.

    Args:
        argv: Installer arguments without the subcommand. Defaults to the process arguments.

    Returns:
        None on success. Invalid options and install failures exit with a diagnostic.
    """
    parser = argparse.ArgumentParser(prog="rqg install", description=__doc__)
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
        "--debug-graph", action="store_true", help="用开发配置强制重建 Graph"
    )
    parser.add_argument(
        "--build_type",
        choices=("fat-lto", "thin-lto", "debug"),
        help="选择 Graph 编译方式，默认新构建使用 fat-lto",
    )
    parser.add_argument("--destination", type=Path, help="安装后部署到目标 Skill 目录")
    parser.add_argument("--profile", help="部署使用的可信 Profile")
    args = parser.parse_args(argv)
    if args.build_type and (args.skip_graph or args.debug_graph):
        parser.error("--build_type 不能与 --skip-graph 或 --debug-graph 一起使用")
    if args.profile and not args.destination:
        parser.error("--profile 需要 --destination")

    try:
        install(args)
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(2, f"[RQG] 安装失败：{error}\n")


def install(args):
    """Prepare the locked runtime and optional deployment from one source tree.

    Args:
        args: Parsed SDK, Graph build and deployment options.

    Returns:
        None after installation or deployment. Dependency and build failures propagate.
    """
    sys.path.insert(0, str(ROOT))
    from runtime.install_tools import ensure_supported_python

    ensure_supported_python()
    from runtime import install_dependencies as dependencies

    dependencies.select_python_environment(ROOT)
    try:
        dependencies.prepare_runtime_dependencies(
            ROOT,
            rqgtest_source=args.rqgtest_source,
            no_build_isolation=args.no_build_isolation,
        )
    except dependencies.PythonDependencyError as error:
        if dependencies.using_managed_python():
            raise
        print(f"[RQG] {error} 正在切换到专用环境重试。", file=sys.stderr)
        dependencies.enter_skill_environment()

    if not args.skip_graph:
        dependencies.ensure_graph(
            args.rebuild_graph or args.debug_graph,
            build_type="debug" if args.debug_graph else args.build_type,
        )

    if args.destination:
        command = [
            sys.executable,
            str(ROOT / "runtime/deploy.py"),
            str(ROOT),
            str(args.destination),
        ]
        if args.profile:
            command.extend(["--profile", args.profile])
        subprocess.run(command, check=True)

    from scripts.rqg import install as install_command

    install_command(ROOT)


if __name__ == "__main__":
    main()
