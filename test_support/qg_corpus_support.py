"""Shared source-project setup and QG-code-only comparison for language cases."""

from __future__ import annotations

import atexit
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path


def output_root(language: str) -> Path:
    return Path(tempfile.gettempdir()) / f"rqg-qg-{language}-{os.getpid()}"


def _git(root: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()


def _prepare_git_delta(baseline: Path, target: Path, destination: Path) -> str:
    destination.mkdir(parents=True, exist_ok=True)
    shutil.copytree(baseline, destination, dirs_exist_ok=True)
    subprocess.run(["git", "init", "--quiet", str(destination)], check=True)
    _git(destination, "config", "user.name", "RQG Corpus")
    _git(destination, "config", "user.email", "rqg-corpus@example.invalid")
    _git(destination, "add", "-A")
    _git(destination, "commit", "--quiet", "-m", "baseline")
    baseline_revision = _git(destination, "rev-parse", "HEAD")
    for child in destination.iterdir():
        if child.name == ".git":
            continue
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()
    shutil.copytree(target, destination, dirs_exist_ok=True)
    return baseline_revision


def _prepare_cpp_delta(source: Path, destination: Path) -> str:
    destination.mkdir(parents=True, exist_ok=True)
    source_file = destination / "src" / "sample.cpp"
    source_file.parent.mkdir(parents=True, exist_ok=True)
    source_file.write_text(
        (source / "baseline.cpp").read_text(encoding="utf-8"), encoding="utf-8"
    )
    subprocess.run(["git", "init", "--quiet", str(destination)], check=True)
    _git(destination, "config", "user.name", "RQG Corpus")
    _git(destination, "config", "user.email", "rqg-corpus@example.invalid")
    _git(destination, "add", "src/sample.cpp")
    _git(destination, "commit", "--quiet", "-m", "baseline")
    baseline = _git(destination, "rev-parse", "HEAD")
    source_file.write_text(
        (source / "current.cpp").read_text(encoding="utf-8"), encoding="utf-8"
    )
    return baseline


def _verify_project_source_identity(corpus_dir: Path, project: dict) -> None:
    """Require each corpus Oracle to be bound to the exact source bytes it describes.

    Args:
        corpus_dir: Root directory of one language corpus.
        project: One manifest project record.

    Raises:
        ValueError: The source inventory is incomplete, unexpected, or modified.
    """
    declared = project.get("source_sha256")
    if not isinstance(declared, dict) or not declared:
        raise ValueError(f"{project.get('case_id')}: missing source_sha256 inventory")
    roots = (
        [corpus_dir / project["root"]]
        if "root" in project
        else [corpus_dir / project[key] for key in ("baseline", "target")]
    )
    actual_paths = {}
    corpus_root = corpus_dir.resolve()
    for source_root in roots:
        resolved_root = source_root.resolve()
        if not resolved_root.is_relative_to(corpus_root) or not resolved_root.is_dir():
            raise ValueError(
                f"{project.get('case_id')}: invalid source root {source_root}"
            )
        for path in sorted(item for item in resolved_root.rglob("*") if item.is_file()):
            if path.is_symlink():
                raise ValueError(
                    f"{project.get('case_id')}: symlink source is unsupported: {path}"
                )
            relative = path.relative_to(corpus_root).as_posix()
            actual_paths[relative] = path
    if set(actual_paths) != set(declared):
        missing = sorted(set(actual_paths) - set(declared))
        extra = sorted(set(declared) - set(actual_paths))
        raise ValueError(
            f"{project.get('case_id')}: source inventory mismatch; "
            f"unhashed={missing[:5]}, missing={extra[:5]}"
        )
    for relative, path in actual_paths.items():
        expected = declared[relative]
        if not isinstance(expected, str) or len(expected) != 64:
            raise ValueError(f"{project.get('case_id')}: invalid SHA256 for {relative}")
        observed = hashlib.sha256(path.read_bytes()).hexdigest()
        if observed != expected:
            raise ValueError(
                f"{project.get('case_id')}: source SHA256 mismatch: {relative}"
            )


def get_input_data(language: str, corpus_dir: Path):
    manifest = json.loads((corpus_dir / "manifest.json").read_text(encoding="utf-8"))
    for project in manifest["projects"]:
        _verify_project_source_identity(corpus_dir, project)
    root = output_root(language)
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir(parents=True, exist_ok=True)
    atexit.register(shutil.rmtree, root, ignore_errors=True)
    targets = []
    for project in manifest["projects"]:
        destination = root / project["case_id"]
        target = {"id": project["case_id"], "path": str(destination)}
        if language == "cpp":
            source = corpus_dir / project["root"]
            target["diff_base"] = _prepare_cpp_delta(source, destination)
        elif "baseline" in project and "target" in project:
            target["diff_base"] = _prepare_git_delta(
                corpus_dir / project["baseline"],
                corpus_dir / project["target"],
                destination,
            )
        else:
            shutil.copytree(corpus_dir / project["root"], destination)
        targets.append(target)
    targets_file = root / "targets.json"
    targets_file.write_text(
        json.dumps(
            {
                "schema": "repository-quality-guard/audit-targets-v1",
                "targets": targets,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    yield (
        (
            [
                "audit",
                "--targets-manifest",
                str(targets_file),
                "--json-output",
                str(root / "findings.json"),
                "--report-output",
                str(root / "findings.md"),
            ],
        ),
        {},
    )


def get_output_data(language: str, corpus_dir: Path):
    manifest = json.loads((corpus_dir / "manifest.json").read_text(encoding="utf-8"))
    projects = []
    for project in manifest["projects"]:
        oracle = json.loads(
            (corpus_dir / project["oracle"]).read_text(encoding="utf-8")
        )
        projects.append(
            {
                "case_id": project["case_id"],
                "present": oracle["present"],
                "absent": oracle["absent"],
            }
        )
    yield {"projects": projects, "report": str(output_root(language) / "findings.json")}


def equals(expected, actual):
    if actual not in {0, 3}:
        return False
    report_path = Path(expected["report"])
    if not report_path.is_file():
        return False
    report = json.loads(report_path.read_text(encoding="utf-8"))
    results = report.get("results")
    if not isinstance(results, list) or len(results) != len(expected["projects"]):
        return False
    observed = {}
    for result in results:
        case_id = result.get("id")
        findings = result.get("scan", {}).get("findings")
        if (
            not isinstance(case_id, str)
            or case_id in observed
            or not isinstance(findings, list)
        ):
            return False
        observed[case_id] = {
            item.get("code") for item in findings if isinstance(item, dict)
        }
    if set(observed) != {item["case_id"] for item in expected["projects"]}:
        return False
    return all(
        set(item["present"]).issubset(observed[item["case_id"]])
        and not (set(item["absent"]) & observed[item["case_id"]])
        for item in expected["projects"]
    )
