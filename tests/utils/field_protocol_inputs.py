"""为 QG065 的序列和字段协议边界准备一份真实 Git 差分。"""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


FIELD_PROTOCOL_CASES = json.loads(
    (Path(__file__).resolve().parents[1] / "cases/field_protocol/cases.json").read_text(
        encoding="utf-8"
    )
)


@contextmanager
def field_protocol_audit_input():
    """一次审计十二份独立输入，原生提供者保持真实公开调用路径。"""
    with TemporaryDirectory(prefix="rqg-field-protocol-") as directory:
        root = Path(directory)
        project = root / "project"
        project.mkdir()
        after = {}
        for case in FIELD_PROTOCOL_CASES:
            source = (
                '"""序列操作与字段访问采用各自声明的协议。"""\n\n'
                + case["declarations"]
                + f"def consume({case['signature']}):\n"
                + '    """按当前接收者的声明读取数据。"""\n'
            )
            (project / case["file"]).write_text(
                source + "    return None\n", encoding="utf-8"
            )
            after[case["file"]] = source + case["body"]
        for command in (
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
                "声明字段协议基线",
            ),
        ):
            subprocess.run(
                ["git", *command], cwd=project, capture_output=True, check=True
            )
        for filename, source in after.items():
            (project / filename).write_text(source, encoding="utf-8")
        runtime = Path(__file__).resolve().parents[2]
        environment = dict(os.environ)
        environment["REPO_QUALITY_GUARD_CACHE_DIR"] = str(root / "cache")
        arguments = [
            sys.executable,
            "-B",
            str(runtime / "scripts/quality_guard.py"),
            "audit",
            str(project),
            "--diff-base",
            "HEAD",
            "--report-output",
            str(root / "audit.md"),
            "--json-output",
            str(root / "audit.json"),
        ]
        yield (
            (arguments,),
            {
                "cwd": str(runtime),
                "env": environment,
                "capture_output": True,
                "text": True,
            },
        )
