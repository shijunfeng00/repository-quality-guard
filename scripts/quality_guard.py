"""Repository Quality Guard Agent-facing 启动器。"""

from __future__ import annotations

import faulthandler
import importlib.util
import os
import sys
import signal
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _prepare_dependencies() -> None:
    """验证锁定依赖；fresh clone 缺依赖时在线安装，离线包安装时可用本地介质。"""
    module_path = ROOT / "runtime" / "install_dependencies.py"
    spec = importlib.util.spec_from_file_location(
        "_rqg_dependency_installer", module_path
    )
    from runtime.install_tools import ensure_supported_python

    ensure_supported_python()
    if spec is None or spec.loader is None:
        raise RuntimeError("无法加载 runtime/install_dependencies.py。")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
        module.select_python_environment(ROOT)
        try:
            node_modules = module.prepare_runtime_dependencies(ROOT)
        except module.PythonDependencyError as error:
            if module.using_managed_python():
                raise
            print(f"[QG] {error} 正在切换到专用环境重试。", file=sys.stderr)
            module.enter_skill_environment()
    finally:
        del sys.modules[spec.name]
    if node_modules is not None:
        os.environ["RQG_NODE_MODULES"] = str(node_modules)


def main(argv=None):
    """Resolve public commands before importing optional dependencies.

    Args:
        argv: Command arguments, defaulting to the current process arguments.

    Returns:
        The exit status from the selected public command.
    """
    from scripts.rqg import main as dispatch

    return dispatch(sys.argv[1:] if argv is None else argv, ROOT)


def run_workflow(argv: list[str] | None = None) -> int:
    """准备依赖、验证发布完整性并执行唯一 QG workflow。

    Args:
        argv: 可选的显式 CLI 参数；省略时使用进程命令行参数。

    Returns:
        QG workflow 的进程退出码。
    """
    try:
        _prepare_dependencies()
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as error:
        print(f"[QG] 环境准备失败：{error}", file=sys.stderr, flush=True)
        return 2
    os.environ["REPO_QUALITY_GUARD_HOME"] = str(ROOT)
    seal = "9601930bde5bee5b748cbfc81d290e98c518a6cf1b11047dcad61d3c48daf064"
    os.environ["REPO_QUALITY_GUARD_RELEASE_SEAL"] = seal
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    if argv and argv[0] == "test":
        return subprocess.call([sys.executable, "-m", "rqgtest.run", *argv[1:]])
    from runtime.src import workflow

    return int(workflow.main(sys.argv[1:] if argv is None else argv))


if __name__ == "__main__":
    import runpy

    install_parent_death_guard = runpy.run_path(
        str(ROOT / "runtime/src/process_lifecycle.py")
    )["install_parent_death_guard"]

    signal.signal(signal.SIGTERM, signal.default_int_handler)
    install_parent_death_guard()
    if os.environ.get("RQG_GRAPH_BACKTRACE") == "1":
        faulthandler.dump_traceback_later(60, repeat=True, file=sys.stderr)
    try:
        exit_code = main()
    except KeyboardInterrupt:
        print(
            "[QG] 审计被终止；已请求清理本次运行拥有的子进程。",
            file=sys.stderr,
            flush=True,
        )
        exit_code = 143
    print(
        f"[QG] command finished rc={exit_code}; runtime cleanup complete.",
        file=sys.stderr,
        flush=True,
    )
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(int(exit_code))
