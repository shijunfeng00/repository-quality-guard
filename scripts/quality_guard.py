"""Repository Quality Guard Agent-facing 启动器。"""

from __future__ import annotations

import faulthandler
import os
import sys
import signal
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main(argv=None):
    """Resolve public commands before importing optional dependencies.

    Args:
        argv: Command arguments, defaulting to the current process arguments.

    Returns:
        The exit status from the selected public command.
    """
    from scripts.rqg import main as dispatch

    return dispatch(sys.argv[1:] if argv is None else argv, ROOT)


def run_workflow(
    argv: list[str] | None = None, *, test_repo: Path | None = None
) -> int:
    """检查安装、验证发布完整性并执行唯一 QG workflow。

    Args:
        argv: 可选的显式 CLI 参数；省略时使用进程命令行参数。
        test_repo: test 命令选择的目标项目，用于读取已声明的测试范围。

    Returns:
        QG workflow 的进程退出码。
    """
    try:
        from runtime.install_tools import ensure_supported_python

        ensure_supported_python(download=False)
        from runtime.install_dependencies import use_installed_runtime

        use_installed_runtime(ROOT)
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as error:
        print(
            f"[QG] 安装未就绪：{error}。请在 RQG 源码目录先运行 "
            "python3 scripts/quality_guard.py install。",
            file=sys.stderr,
        )
        return 2
    os.environ["REPO_QUALITY_GUARD_HOME"] = str(ROOT)
    seal = "d7121e445ce1116bc0fccbae26020f07f344dcc1c4266f98e1aa7d400eb48528"
    os.environ["REPO_QUALITY_GUARD_RELEASE_SEAL"] = seal
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    if argv and argv[0] == "test":
        from runtime.src.config import GuardConfig

        repo = test_repo if test_repo is not None else Path.cwd()
        config = GuardConfig.load(repo)
        command = [sys.executable, "-m", "rqgtest.run", *argv[1:]]
        for root in config.test_roots:
            command.extend(("--test-source-root", str((repo / root).resolve())))
        return subprocess.call(command)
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
