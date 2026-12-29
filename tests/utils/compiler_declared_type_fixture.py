"""真实编译器调用合同语料及独立的工具身份回执。"""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

from tests.utils.native_schema_support import prepare_git


SCENARIOS = json.loads((
    Path(__file__).resolve().parents[1] / "cases/compiler_declared_type/sources.json"
).read_text(encoding="utf-8"))


def prepare_sources(project: Path, sources: dict[str, str]) -> None:
    """准备真实 normal Git 差分，最终源码由固定语料提供。"""
    project.mkdir()
    for name, source in sources.items():
        baseline = "def baseline() -> int:\n    return 0\n" if name == "caller.py" else source
        (project / name).write_text(baseline, encoding="utf-8")
    prepare_git(project, "init", "-q")
    prepare_git(project, "add", ".")
    prepare_git(project, "-c", "user.name=RQG compiler contract", "-c",
                "user.email=rqg-test@example.invalid", "-c", "commit.gpgsign=false",
                "commit", "-qm", "Independent compiler contract baseline")
    for name, source in sources.items():
        (project / name).write_text(source, encoding="utf-8")


def actual_provider_identity() -> dict[str, str]:
    """从显式选择的真实发行文件读取版本和哈希，缺失时让验收失败。"""
    entry = Path(os.environ["RQG_PYRIGHT_ENTRY"]).resolve(strict=True)
    node = Path(shutil.which("node")).resolve(strict=True)
    pyrefly = Path(shutil.which("pyrefly")).resolve(strict=True)
    versions = {}
    for name, command in (
        ("pyright", [str(node), str(entry), "--version"]),
        ("node", [str(node), "--version"]),
        ("pyrefly", [str(pyrefly), "--version"]),
    ):
        versions[f"{name}_version"] = subprocess.check_output(
            command, text=True, timeout=10,
        ).strip()
    for name, path in (
        ("pyright", entry), ("node", node), ("pyrefly", pyrefly),
        ("typeshed", entry.parent / "typeshed-fallback/stdlib/builtins.pyi"),
    ):
        versions[f"{name}_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    return versions


def source_text(source: str, span: dict[str, int]) -> str:
    """按公开报告的一基 UTF-8 字节列还原完整源码片段。"""
    lines = source.splitlines(keepends=True)
    first, last = span["line"] - 1, span["end_line"] - 1
    start = sum(len(line.encode()) for line in lines[:first]) + span["column"] - 1
    end = sum(len(line.encode()) for line in lines[:last]) + span["end_column"] - 1
    return source.encode()[start:end].decode()


def keep_public_reports(root: Path, name: str, identity: dict[str, str]) -> None:
    """按显式验收目录保留完整公开报告、最终输入与真实基线差分。"""
    destination = os.environ.get("RQG_COMPILER_TEST_ARTIFACTS")
    if not destination:
        return
    target = Path(destination) / name
    target.mkdir(parents=True, exist_ok=True)
    source = target / "source"
    source.mkdir(exist_ok=True)
    for path in (root / "project").glob("*.py"):
        shutil.copy2(path, source / path.name)
    for filename in ("audit.json", "audit.md"):
        if (root / filename).is_file():
            shutil.copy2(root / filename, target / filename)
    manifest = {
        "case": name,
        "original_root": str(root / "project"),
        "provider_identity": identity,
        "git_baseline": prepare_git(root / "project", "rev-parse", "HEAD"),
        "git_diff": prepare_git(root / "project", "diff"),
        "source_sha256": {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                          for path in source.glob("*.py")},
    }
    (target / "source-receipt.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
