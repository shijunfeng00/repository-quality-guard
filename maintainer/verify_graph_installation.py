"""隔离安装真实 Graph 资产，验证显式路径、安装目录和 PATH 三种定位。

复用现有 bootstrap/deploy、完整性、query_graph 与 graph_session；每种定位
由新的解释器进程执行。工作目录必须尚不存在，失败时保留全部现场和日志。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any


def read_installation_asset(
    binary: Path, manifest: Path, manifest_sha256: str
) -> dict[str, Any]:
    """在启动安装前验证外部可信摘要与实际二进制，返回现有构建记录。

    Args:
        binary: 要实际安装和查询的 Graph 可执行文件。
        manifest: 构建清单原始文件，安装时保留原字节。
        manifest_sha256: 独立提供的清单 SHA256，不从待验文件自行取得。

    Returns:
        已验证 schema、平台声明和二进制摘要的外部构建记录。

    Raises:
        ValueError: 可信摘要、schema 或资产身份无效。
    """
    if re.fullmatch(r"[0-9a-f]{64}", manifest_sha256) is None:
        raise ValueError("manifest-sha256 必须为独立提供的 64 位小写 SHA256")
    raw = manifest.read_bytes()
    if hashlib.sha256(raw).hexdigest() != manifest_sha256:
        raise ValueError("manifest SHA256 与可信摘要不同")
    record = json.loads(raw)
    if (
        not isinstance(record, dict)
        or not {"schema", "binary_sha256", "host_and_target_triple"} <= record.keys()
    ):
        raise ValueError("构建清单缺少 schema、binary_sha256 或平台字段")
    if record["schema"] != "rqg.local-codex-build-record.v1":
        raise ValueError("构建清单 schema 不符")
    if record["host_and_target_triple"] not in {
        "x86_64-unknown-linux-gnu",
        "aarch64-unknown-linux-gnu",
        "x86_64-apple-darwin",
        "aarch64-apple-darwin",
        "x86_64-pc-windows-msvc",
    }:
        raise ValueError("构建清单目标不属于现有安装器平台")
    with binary.open("rb") as stream:
        binary_digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if binary_digest != record["binary_sha256"]:
        raise ValueError("binary SHA256 与原构建清单不同")
    return record


def _clean_environment() -> dict[str, str]:
    """隔离定位/发布/Git/Python 覆盖，同时保留真实依赖缓存位置。"""
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("GIT_", "PYTHON", "REPO_QUALITY_GUARD_"))
        and key
        not in {
            "RQG_GRAPH_CLI",
            "RQG_RELEASE_TEST_SOURCE",
            "RQG_SOURCE_ROOT",
            "RQG_CANDIDATE",
        }
    }
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    return environment


def _run_logged(
    command: list[str],
    cwd: Path,
    environment: dict[str, str],
    log: Path,
    timeout: float,
) -> subprocess.CompletedProcess[str]:
    """保留子进程完整输出，超时/非零退出不允许被当成成功。"""
    try:
        completed = subprocess.run(
            command,
            cwd=cwd,
            env=environment,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as error:
        stdout = error.stdout or ""
        stderr = error.stderr or ""
        Path(str(log) + ".stdout.txt").write_text(
            stdout.decode("utf-8", errors="replace")
            if isinstance(stdout, bytes)
            else stdout,
            encoding="utf-8",
        )
        Path(str(log) + ".stderr.txt").write_text(
            stderr.decode("utf-8", errors="replace")
            if isinstance(stderr, bytes)
            else stderr,
            encoding="utf-8",
        )
        raise
    Path(str(log) + ".stdout.txt").write_text(completed.stdout, encoding="utf-8")
    Path(str(log) + ".stderr.txt").write_text(completed.stderr, encoding="utf-8")
    if completed.returncode != 0:
        raise RuntimeError(
            f"子进程退出 {completed.returncode}：{command[0]}；详见 {log}.stderr.txt"
        )
    return completed


def _probe_installed(options: argparse.Namespace) -> dict[str, Any]:
    """仅在新进程加载所选安装树，执行真实查询与 Session 状态转换。"""
    installed = options.installed.resolve(strict=True)
    sys.path.insert(0, str(installed))
    from runtime.src import config, evidence_lookup, integrity

    for module in (config, evidence_lookup, integrity):
        if not Path(module.__file__).resolve().is_relative_to(installed):
            raise RuntimeError("查询模块未从本次隔离安装树加载")
    filename = "rqg-graph.exe" if os.name == "nt" else "rqg-graph"
    if options.mode == "path":
        (installed / "runtime/bin" / filename).unlink()
        integrity.seal_release_tree(installed, "agents")
    lock = dict(
        line.split("=", 1)
        for line in (installed / "metadata/RELEASE.lock")
        .read_text(encoding="utf-8")
        .splitlines()
        if "=" in line
    )
    checked = integrity.verify_release_integrity(
        {
            "REPO_QUALITY_GUARD_HOME": str(installed),
            "REPO_QUALITY_GUARD_RELEASE_SEAL": lock["manifest_sha256"],
        }
    )
    if not checked.passed:
        raise RuntimeError("安装态完整性失败：" + "; ".join(checked.issues))
    selected = config.get_graph_cli_executable()
    expected = str(options.expected_binary.resolve(strict=True))
    if options.mode == "path":
        if selected != "rqg-graph" or "RQG_GRAPH_CLI" in os.environ:
            raise RuntimeError("PATH 分支被显式变量或安装路径遮蔽")
    elif selected != expected:
        raise RuntimeError(f"实际定位路径与 {options.mode} 分支不符：{selected}")
    resolved = shutil.which(selected)
    if resolved is None or str(Path(resolved).resolve()) != expected:
        raise RuntimeError("实际将执行的 Graph 不属于本次安装资产")
    if config.graph_runtime_identity() != options.expected_sha256:
        raise RuntimeError("实际 Graph 可执行文件摘要与构建资产不同")
    report = {
        "mode": options.mode,
        "status": "RUNNING",
        "installed": str(installed),
        "selected": selected,
        "resolved_binary": expected,
        "binary_sha256": options.expected_sha256,
        "seal": lock["manifest_sha256"],
        "timeout_seconds": options.timeout_seconds,
        "source_mutation_rejected": False,
        "queries": [],
    }
    repository = options.query_root.resolve(strict=True)
    source_path = repository / "sample.py"
    original_source = source_path.read_bytes()
    baseline = evidence_lookup.query_graph(
        repository,
        "declarations",
        language="python",
        timeout_seconds=options.timeout_seconds,
    )
    functions = {
        row["qualified_name"] for row in baseline.records if row["kind"] == "function"
    }
    if baseline.status != "COMPLETE" or functions != {"sample.leaf", "sample.caller"}:
        raise RuntimeError("真实 declarations 未完整返回固定输入的两个函数")
    if not baseline.snapshot or not baseline.provider_run:
        raise RuntimeError("真实查询未返回 SourceSnapshot/ProviderRun")
    snapshot = baseline.snapshot["sha256"]
    # 原生 ProviderRun 在没有模型目录时合法省略这个 Option；None 与实际摘要分别保持。
    model = baseline.provider_run.get("semantic_model_sha256")
    if not isinstance(snapshot, str) or re.fullmatch(r"[0-9a-f]{64}", snapshot) is None:
        raise RuntimeError("真实查询的源码身份无效")
    if model is not None and (
        not isinstance(model, str) or re.fullmatch(r"[0-9a-f]{64}", model) is None
    ):
        raise RuntimeError("真实查询的模型身份无效")
    report["queries"].append({"phase": "one_shot", "result": asdict(baseline)})
    with evidence_lookup.graph_session(
        repository, timeout_seconds=options.timeout_seconds
    ):
        for phase in ("session_cold", "session_warm", "session_restored"):
            if phase == "session_restored":
                source_path.write_bytes(
                    original_source.replace(b"return 1", b"return 2")
                )
                try:
                    evidence_lookup.query_graph(
                        repository,
                        "declarations",
                        language="python",
                        timeout_seconds=options.timeout_seconds,
                    )
                except RuntimeError as error:
                    if "source snapshot changed" not in str(error):
                        raise
                    report["source_mutation_rejected"] = True
                    report["mutation_diagnostic"] = str(error)
                finally:
                    source_path.write_bytes(original_source)
                if not report["source_mutation_rejected"]:
                    raise RuntimeError("同长度源码变更未被原生 Session 拒绝")
            result = evidence_lookup.query_graph(
                repository,
                "declarations",
                language="python",
                timeout_seconds=options.timeout_seconds,
            )
            if (
                result.status != "COMPLETE"
                or result.records != baseline.records
                or result.snapshot["sha256"] != snapshot
                or result.provider_run.get("semantic_model_sha256") != model
            ):
                raise RuntimeError(f"{phase} 与单次查询的源码、模型或声明不同")
            report["queries"].append({"phase": phase, "result": asdict(result)})
    evidence_command = [
        sys.executable,
        "-B",
        str(installed / "scripts/quality_guard.py"),
        "evidence",
        "--repo",
        str(repository),
        "--symbol",
        "sample.caller",
        "--direction",
        "callees",
        "--depth",
        "1",
    ]
    public = _run_logged(
        evidence_command,
        installed,
        os.environ.copy(),
        options.output.with_suffix(".evidence"),
        options.timeout_seconds * 6,
    )
    if not public.stdout.strip() or "leaf" not in public.stdout:
        raise RuntimeError("公开 Evidence 未包含固定输入的 leaf 调用")
    report["public_evidence_exit_code"] = public.returncode
    report["status"] = "PASS"
    return report


def verify_graph_installation(
    bundle: Path,
    binary: Path,
    manifest: Path,
    manifest_sha256: str,
    work_root: Path,
    python: str,
    node: str,
    timeout_seconds: float,
) -> dict[str, Any]:
    """在全新目录安装资产并完成三个独立定位分支的真实查询。

    Args:
        bundle: 已封存的完整源码候选，不会更改其 seal 或 Profile。
        binary: 当前构建的原生 CLI。
        manifest: 原始 BUILD-MANIFEST 文件。
        manifest_sha256: 独立可信的 manifest 摘要。
        work_root: 尚不存在的隔离目录；运行后保留安装、输入与原始日志。
        python: 具备锁定依赖的解释器命令或绝对路径。
        node: 运行现有 bootstrap 的 Node 命令或绝对路径。
        timeout_seconds: 每次 Graph 查询等待时间；不改变原生证明合同。

    Returns:
        仅全部真实调用成功时返回 PASS，包含三个分支回执。

    Raises:
        ValueError: 输入身份或隔离目录无效。
        RuntimeError: 安装、定位、完整性或真实查询失败。
    """
    if timeout_seconds <= 0:
        raise ValueError("timeout-seconds 必须大于零")
    record = read_installation_asset(binary, manifest, manifest_sha256)
    bundle = bundle.resolve(strict=True)
    binary = binary.resolve(strict=True)
    manifest = manifest.resolve(strict=True)
    work_root = work_root.expanduser().resolve()
    if (
        work_root.exists()
        or work_root.is_relative_to(bundle)
        or bundle.is_relative_to(work_root)
    ):
        raise ValueError("work-root 必须是候选树外尚不存在的隔离目录")
    python_path, node_path = shutil.which(python), shutil.which(node)
    if python_path is None or node_path is None:
        raise ValueError("缺少指定的 Python 或 Node 可执行文件")
    python_path, node_path = os.path.abspath(python_path), os.path.abspath(node_path)
    protected = (
        "metadata/MANIFEST.sha256",
        "metadata/RELEASE.lock",
        "scripts/quality_guard.py",
    )
    original = {name: (bundle / name).read_bytes() for name in protected}
    work_root.mkdir(parents=True)
    logs = work_root / "logs"
    logs.mkdir()
    filename = "rqg-graph.exe" if os.name == "nt" else "rqg-graph"
    assets = work_root / "assets"
    asset = assets / record["host_and_target_triple"] / filename
    asset.parent.mkdir(parents=True)
    shutil.copy2(binary, asset)
    if os.name != "nt":
        asset.chmod(0o755)
    host = work_root / "host"
    host.mkdir()
    installed = host / ".agents/skills/repository-quality-guard"
    environment = _clean_environment()
    command = [
        node_path,
        str(bundle / "bootstrap/install.cjs"),
        "--bundle",
        str(bundle),
        "--destination",
        str(installed),
        "--asset-root",
        str(assets),
        "--manifest",
        str(manifest),
        "--manifest-sha256",
        manifest_sha256,
        "--python",
        python_path,
    ]
    _run_logged(
        command,
        work_root,
        environment,
        logs / "install",
        max(300, timeout_seconds * 10),
    )
    if (
        installed / "runtime/bin/BUILD-MANIFEST.json"
    ).read_bytes() != manifest.read_bytes():
        raise RuntimeError("安装未保留原始 BUILD-MANIFEST 字节")
    query_root = work_root / "query-input"
    query_root.mkdir()
    (query_root / "sample.py").write_text(
        "def leaf():\n    return 1\n\ndef caller():\n    return leaf()\n",
        encoding="utf-8",
    )
    report = {
        "schema": "rqg.graph-installation-smoke.v1",
        "status": "RUNNING",
        "scope": "current_binary_local_installation_and_queries",
        "remote_release_acceptance": "NOT_RUN",
        "platform_matrix_acceptance": "NOT_RUN",
        "bundle": str(bundle),
        "work_root": str(work_root),
        "binary_sha256": record["binary_sha256"],
        "manifest_sha256": manifest_sha256,
        "timeout_seconds": timeout_seconds,
        "modes": [],
    }
    for mode in ("explicit", "installed", "path"):
        selected_root = installed
        expected_binary = (
            asset if mode != "installed" else installed / "runtime/bin" / filename
        )
        if mode == "path":
            selected_root = work_root / "path-installation"
            shutil.copytree(installed, selected_root)
        probe_environment = _clean_environment()
        if mode == "explicit":
            probe_environment["RQG_GRAPH_CLI"] = str(asset)
        elif mode == "path":
            probe_environment["PATH"] = (
                str(asset.parent) + os.pathsep + probe_environment["PATH"]
            )
        output = logs / f"{mode}.json"
        probe_command = [
            python_path,
            "-I",
            "-B",
            str(Path(__file__).resolve()),
            "_probe",
            "--installed",
            str(selected_root),
            "--query-root",
            str(query_root),
            "--mode",
            mode,
            "--expected-binary",
            str(expected_binary),
            "--expected-sha256",
            record["binary_sha256"],
            "--timeout-seconds",
            str(timeout_seconds),
            "--output",
            str(output),
        ]
        _run_logged(
            probe_command,
            work_root,
            probe_environment,
            logs / mode,
            timeout_seconds * 16,
        )
        observation = json.loads(output.read_text(encoding="utf-8"))
        if observation["status"] != "PASS" or observation["mode"] != mode:
            raise RuntimeError(f"{mode} 子进程没有返回匹配的成功回执")
        report["modes"].append(observation)
    if any(
        (bundle / name).read_bytes() != content for name, content in original.items()
    ):
        raise RuntimeError("安装验收修改了输入候选的 seal 或启动器")
    read_installation_asset(binary, manifest, manifest_sha256)
    report["status"] = "PASS"
    return report


def main(argv: list[str] | None = None) -> int:
    """保留成功或失败报告，失败返回非零且不写 PASS。

    Args:
        argv: 显式命令行参数，未给出时使用进程参数。

    Returns:
        所有要求通过为 0，实际失败为 1；参数错误由 argparse 返回 2。
    """
    arguments = sys.argv[1:] if argv is None else argv
    is_probe = arguments[:1] == ["_probe"]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, required=True, help="新的 JSON 回执路径，失败也写明原因"
    )
    parser.add_argument(
        "--timeout-seconds", type=float, default=30, help="每请求超时秒数，默认 30"
    )
    if is_probe:
        parser.add_argument("--installed", type=Path, required=True)
        parser.add_argument("--query-root", type=Path, required=True)
        parser.add_argument(
            "--mode", choices=("explicit", "installed", "path"), required=True
        )
        parser.add_argument("--expected-binary", type=Path, required=True)
        parser.add_argument("--expected-sha256", required=True)
    else:
        parser.add_argument(
            "--bundle", type=Path, required=True, help="现有独立封存候选"
        )
        parser.add_argument(
            "--binary", type=Path, required=True, help="本次真实构建 CLI"
        )
        parser.add_argument(
            "--manifest", type=Path, required=True, help="原始 BUILD-MANIFEST"
        )
        parser.add_argument(
            "--manifest-sha256", required=True, help="独立可信清单 SHA256"
        )
        parser.add_argument(
            "--work-root", type=Path, required=True, help="尚不存在的隔离目录"
        )
        parser.add_argument(
            "--python", default=sys.executable, help="已安装正式依赖的 Python"
        )
        parser.add_argument("--node", default="node", help="现有 Node 命令或绝对路径")
    options = parser.parse_args(arguments[1:] if is_probe else arguments)
    if options.output.exists():
        parser.error("output 已存在，请保留原始结果并使用新的输出路径")
    try:
        if is_probe:
            report = _probe_installed(options)
        else:
            report = verify_graph_installation(
                options.bundle,
                options.binary,
                options.manifest,
                options.manifest_sha256,
                options.work_root,
                options.python,
                options.node,
                options.timeout_seconds,
            )
        status = 0
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        RuntimeError,
        subprocess.SubprocessError,
    ) as error:
        report = {
            "schema": "rqg.graph-installation-smoke.v1",
            "status": "FAIL",
            "error": {"type": type(error).__name__, "message": str(error)},
        }
        print(f"Graph 安装验收失败：{error}", file=sys.stderr)
        status = 1
    options.output.parent.mkdir(parents=True, exist_ok=True)
    with options.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    return status


if __name__ == "__main__":
    raise SystemExit(main())
