"""准备映射导入与公开审计输入，身份结论由真实扫描器及原生证据产生。"""

from contextlib import contextmanager
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from runtime.src.audit_target import build_parser
from tests.utils.async_usage_demand_fixture import graph_peer_input


@contextmanager
def mapping_import_audit_input(case_id: str):
    """准备独立编写的源码与真实 normal Git 基线，不调用受测审计入口。

    Args:
        case_id: 标准导入、真实遮蔽或词法作用域输入的稳定场景编号。

    Yields:
        公开 Audit 命令参数。原生 executable 沿用测试环境的真实二进制。
    """
    fixture = Path(__file__).resolve().parents[1] / "cases/mapping_import_contract/sources.json"
    sources = json.loads(fixture.read_text(encoding="utf-8"))[case_id]
    with TemporaryDirectory(prefix="rqg-mapping-import-") as directory:
        root = Path(directory)
        project = root / "project"
        project.mkdir()
        for name, source in sources.items():
            path = project / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                source.replace("return value.get()", "return value"), encoding="utf-8"
            )
        for arguments in (
            ("init", "-q"),
            ("add", "."),
            (
                "-c",
                "user.name=RQG Fixture",
                "-c",
                "user.email=rqg-fixture@example.invalid",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "-qm",
                "mapping contract source",
            ),
        ):
            subprocess.run(
                ("git", *arguments), cwd=project, check=True, capture_output=True
            )
        for name, source in sources.items():
            (project / name).write_text(source, encoding="utf-8")
        yield [
            sys.executable,
            str(Path(__file__).resolve().parents[2] / "scripts/quality_guard.py"),
            "audit",
            str(project),
            "--diff-base",
            "HEAD",
            "--json-output",
            str(root / "audit.json"),
            "--report-output",
            str(root / "audit.md"),
        ]


@contextmanager
def mapping_unused_import_input(source: str):
    """为无需导入身份的公开扫描准备不供应任何证据的 JSONL 对端。

    Args:
        source: 只依赖内置 dict 或不调用 get 的真实源码。

    Yields:
        scan_target 的正式参数。多余 native 请求会违反独立对端的零请求合同。
    """
    with TemporaryDirectory(prefix="rqg-mapping-unused-import-") as directory:
        root = Path(directory)
        project = root / "project"
        project.mkdir()
        (project / "sample.py").write_text(source, encoding="utf-8")
        arguments = build_parser().parse_args([str(project), "--mode", "ignore-diff"])
        with graph_peer_input(root, {}, expected_requests=()):
            yield arguments
