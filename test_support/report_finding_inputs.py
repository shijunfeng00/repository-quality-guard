"""准备报告协议输入与被审计源码，实际渲染和审计由 TestUnit 执行。"""

from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from runtime.src.model import Finding, ScanReport
from test_support.entrypoint_command_inputs import command_identity_project


@contextmanager
def report_finding_input(populated: bool):
    """提供同时含生产问题、测试未知理由与确定阻断的报告数据。"""
    with TemporaryDirectory(prefix="rqg-report-findings-") as directory:
        yield ScanReport(
            root=Path(directory), files_scanned=1, definitions=1,
            findings=[Finding(
                "QG001", "warning", "high", "app.py", 2, 0, "生产问题",
            )],
            git_repository=False,
            test_files_scanned=2 if populated else 0,
            test_definitions=2 if populated else 0,
            test_findings=[
                Finding(
                    "QG245", "info", "low", "tests/test_command.py", 12, 4,
                    "命令身份未知 | 保留观察\n下一行", "CommandCase.get_input_data",
                    "核对实际命令", {"kind": "UNRESOLVED_COMMAND_IDENTITY",
                        "absolute_blocker": False, "details": ["甲|乙", "换行\n理由"]},
                    "test-contract",
                ),
                Finding(
                    "QG245", "critical", "high", "tests/test_direct.py", 9, 8,
                    "提前执行被测入口", "DirectCase.get_input_data", "由 TestUnit 执行",
                    {"absolute_blocker": True}, "test-contract",
                ),
            ] if populated else [],
        )


@contextmanager
def command_report_project(dynamic: bool):
    """构造同一命令或未解析命令的源码，不运行样本里的进程调用。"""
    with command_identity_project("launcher_same_command") as root:
        if dynamic:
            path = root / "tests/test_command.py"
            text = path.read_text(encoding="utf-8")
            text = text.replace("import subprocess", "import subprocess\nimport sys")
            text = text.replace(
                '["python", "quality_guard.py", "audit", "sample"]', "sys.argv[1:]"
            )
            path.write_text(text, encoding="utf-8")
        yield root
