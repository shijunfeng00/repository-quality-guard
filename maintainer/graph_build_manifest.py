"""在既定构建前后记录真实 Graph 输入，生成安装器使用的构建清单。

本工具不启动 Cargo、不修改源码或缓存。capture 记录即将执行的命令及环境；
finish 接收该命令的真实退出码和日志，核对输入未变后才接受其二进制。
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

from runtime.src.integrity import verify_release_integrity
from scripts.build_graph_incremental import (
    EXPECTED_CARGO,
    EXPECTED_LOCK_SHA256,
    EXPECTED_RUSTC,
    git_output,
    sha256,
    verify_bifrost_tree,
)


def read_graph_source_identity(source: Path, build_head: str) -> dict[str, Any]:
    """读取指定构建提交的原生身份，并验证当前工作树仍是这些输入。

    Args:
        source: 含完整 Git 对象和固定还原配方的源码根目录。
        build_head: 原始构建提交的完整 SHA；允许当前 HEAD 有 Python-only 更新。

    Returns:
        原提交、Graph 子树、还原配方、lock 和实际 overlay 的身份。

    Raises:
        ValueError: 提交、工作树、lock 或 overlay 不符合当前构建合同。
        subprocess.CalledProcessError: Git 对象不可读取。
    """
    source = source.resolve(strict=True)
    if re.fullmatch(r"[0-9a-f]{40}", build_head) is None:
        raise ValueError("build_head 必须是原始构建提交的完整 SHA")
    if Path(git_output(source, "rev-parse", "--show-toplevel")).resolve() != source:
        raise ValueError("source 必须是 RQG 工作树根目录")
    overlay_relative = "maintainer/development/BIFROST-OVERLAY.json"
    identities = git_output(
        source,
        "rev-parse",
        f"{build_head}^{{tree}}",
        f"{build_head}:runtime/rqggraph",
        "HEAD:runtime/rqggraph",
        "HEAD:runtime/rqggraph/crates",
        f"{build_head}:{overlay_relative}",
        f"HEAD:{overlay_relative}",
    ).splitlines()
    if len(identities) != 6 or identities[1] != identities[2] or identities[4] != identities[5]:
        raise ValueError("当前 Graph 子树或 Bifrost 清单与原始构建提交不同")
    overlay_files = verify_bifrost_tree(source)
    if git_output(
        source,
        "diff",
        "--name-only",
        "--ignore-submodules=all",
        "HEAD",
        "--",
        "runtime/rqggraph",
    ):
        raise ValueError("Graph 源码存在未提交修改；先保存实际构建提交")
    if git_output(
        source, "ls-files", "--others", "--exclude-standard", "--", "runtime/rqggraph"
    ):
        raise ValueError("Graph 目录存在未跟踪输入；不能把 HEAD 声称为完整构建来源")
    graph = source / "runtime/rqggraph"
    lock_digest = sha256(graph / "Cargo.lock")
    if lock_digest != EXPECTED_LOCK_SHA256:
        raise ValueError("Cargo.lock 与固定版本不同")
    overlay_path = source / overlay_relative
    return {
        "source_head": build_head,
        "source_tree": identities[0],
        "graph_subtree_tree": identities[1],
        "bifrost_gitlink": identities[3],
        "bifrost_source_tree": json.loads(overlay_path.read_bytes())["restored_tree"],
        "bifrost_overlay_manifest": str(overlay_path),
        "bifrost_overlay_manifest_sha256": sha256(overlay_path),
        "bifrost_overlay_files": overlay_files,
        "cargo_lock_sha256": lock_digest,
    }


def verify_staged_graph(source: Path, manifest: Path) -> None:
    """核实 Cargo 真正读取的源码、锁和上游文件，拒绝未声明的额外输入。"""
    stage = manifest.resolve(strict=True).parent
    graph = source / "runtime/rqggraph"
    if manifest.name != "Cargo.toml" or stage.is_relative_to(source):
        raise ValueError("请使用工作树外的还原工程")
    inventory = json.loads((source / "maintainer/development/BIFROST-OVERLAY.json").read_bytes())
    expected = {"Cargo.toml", "Cargo.lock", "rust-toolchain.toml"}
    for folder in ("src", "tests"):
        expected.update(p.relative_to(graph).as_posix() for p in (graph / folder).rglob("*") if p.is_file())
    actual = set()
    crates = hashlib.sha256()
    for path in sorted(stage.rglob("*"), key=lambda item: item.as_posix()):
        if path.is_symlink():
            raise ValueError("还原工程不可含符号链接")
        if path.is_dir():
            continue
        name = path.relative_to(stage).as_posix()
        if name.startswith("crates/"):
            crates.update(name.encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
        else:
            actual.add(name)
            if name not in expected or sha256(path) != sha256(graph / name):
                raise ValueError(f"Graph 构建输入不同: {name}")
    if actual != expected or crates.hexdigest() != inventory["restored_sha256"]:
        raise ValueError("还原工程与已验证的 Graph 输入不同")


def read_build_environment(working_directory: Path) -> dict[str, Any]:
    """读取影响编译的显式环境和 Cargo 配置摘要，不读取凭据文件。

    Args:
        working_directory: 实际 Cargo 命令的工作目录；不根据 manifest 路径猜配置范围。

    Returns:
        白名单环境、有效配置摘要及按高到低优先级排列的 build.target 来源。

    Raises:
        ValueError: 配置无法解析、类型无效或包含尚不支持的 include。
    """
    exact = {
        "RUSTC",
        "RUSTUP_TOOLCHAIN",
        "RUSTFLAGS",
        "CARGO_ENCODED_RUSTFLAGS",
        "RUSTC_WRAPPER",
        "RUSTC_WORKSPACE_WRAPPER",
        "CARGO_HOME",
        "RUSTUP_HOME",
        "CARGO_BUILD_TARGET",
        "CARGO_BUILD_JOBS",
        "CARGO_TARGET_DIR",
        "CARGO_INCREMENTAL",
        "CC",
        "CXX",
        "AR",
        "CFLAGS",
        "CXXFLAGS",
        "CPPFLAGS",
        "LDFLAGS",
        "BINDGEN_EXTRA_CLANG_ARGS",
    }
    environment = {
        key: value
        for key, value in os.environ.items()
        if key in exact
        or key.startswith(
            (
                "CARGO_PROFILE_",
                "CARGO_TARGET_",
                "CFLAGS_",
                "CXXFLAGS_",
                "CC_",
                "CXX_",
                "AR_",
            )
        )
    }
    working_directory = working_directory.resolve(strict=True)
    config_roots = [
        ancestor / ".cargo"
        for ancestor in (working_directory, *working_directory.parents)
    ]
    cargo_home = Path(
        os.environ.get("CARGO_HOME", str(Path.home() / ".cargo"))
    ).expanduser()
    if not cargo_home.is_absolute():
        cargo_home = working_directory / cargo_home
    config_roots.append(cargo_home)
    configurations = {}
    configuration_flags = {}
    configured_targets = []
    for directory in config_roots:
        path = directory / "config"
        if not path.is_file():
            path = directory / "config.toml"
        if not path.is_file() or str(path.resolve()) in configurations:
            continue
        path = path.resolve()
        configurations[str(path)] = sha256(path)
        configuration = tomllib.loads(path.read_text(encoding="utf-8"))
        if "include" in configuration:
            raise ValueError(
                f"尚不支持 Cargo 配置 include；不能猜测实际 target：{path}"
            )
        if "build" in configuration:
            build = configuration["build"]
            if not isinstance(build, dict):
                raise ValueError(f"Cargo build 配置必须是 table：{path}")
            if "target" in build:
                target = build["target"]
                if not isinstance(target, str) and not (
                    isinstance(target, list)
                    and all(isinstance(value, str) for value in target)
                ):
                    raise ValueError(
                        f"Cargo build.target 必须是字符串或字符串数组：{path}"
                    )
                configured_targets.append({"path": str(path), "value": target})
        tables = [configuration]
        flags = []
        while tables:
            for key, value in tables.pop().items():
                if key == "rustflags":
                    if isinstance(value, str):
                        flags.append(value)
                    elif isinstance(value, list) and all(
                        isinstance(flag, str) for flag in value
                    ):
                        flags.extend(value)
                    else:
                        raise ValueError(f"Cargo rustflags 格式无效：{path}")
                elif isinstance(value, dict):
                    tables.append(value)
        configuration_flags[str(path)] = flags
    return {
        "environment": environment,
        "cargo_config_sha256": configurations,
        "cargo_rustflags": configuration_flags,
        "cargo_build_targets": configured_targets,
    }


def resolve_build_target(
    target_triple: str,
    command_targets: list[str],
    build_environment: dict[str, Any],
) -> dict[str, Any]:
    """按 Cargo 命令、环境、层级配置选择单个目标及其产物布局。

    Args:
        target_triple: 必须最终与 rustc host 相同的平台声明。
        command_targets: 原命令实际给出的所有 --target 参数。
        build_environment: read_build_environment 返回的真实环境与配置记录。

    Returns:
        是否显式指定目标、目标三元组及命令/环境/配置文件的准确来源。

    Raises:
        ValueError: 实际目标为多目标、自定义目标、类型冲突或不匹配平台。
    """
    environment = build_environment["environment"]
    configured = build_environment["cargo_build_targets"]
    if command_targets:
        targets = command_targets
        source = {"kind": "command", "locations": ["--target"]}
    elif "CARGO_BUILD_TARGET" in environment:
        targets = [environment["CARGO_BUILD_TARGET"]]
        source = {"kind": "environment", "locations": ["CARGO_BUILD_TARGET"]}
    elif configured:
        values = [entry["value"] for entry in configured]
        if all(isinstance(value, str) for value in values):
            targets = [values[0]]
            locations = [configured[0]["path"]]
        elif all(isinstance(value, list) for value in values):
            targets = [target for value in reversed(values) for target in value]
            locations = [entry["path"] for entry in reversed(configured)]
        else:
            raise ValueError("Cargo build.target 跨层类型冲突，不能猜测单平台布局")
        source = {"kind": "configuration", "locations": locations}
    else:
        targets = [target_triple]
        source = {"kind": "implicit_host", "locations": []}
    if len(targets) != 1 or targets[0] != target_triple:
        raise ValueError(
            "实际 Cargo target 必须是声明的单一本机平台；多目标/自定义目标不受支持"
        )
    return {
        "has_explicit_target": source["kind"] != "implicit_host",
        "target_triple": target_triple,
        "source": source,
    }


def capture_build_inputs(
    source: Path,
    target_dir: Path,
    profile: str,
    target_triple: str,
    cpu_isa_variant: str,
    command: list[str],
) -> dict[str, Any]:
    """在构建前捕获原生输入和工具链，返回不可代签验收的输入记录。

    Args:
        source: 将要执行 Cargo 的源码根目录。
        target_dir: 本次既定构建使用的 target；不会创建或清理。
        profile: dev 或 release，与实际命令一致。
        target_triple: 本机原生目标，必须等于 rustc 报告的 host；不会据此新增 --target。
        cpu_isa_variant: 构建方明确声明的 CPU 目标，如 generic 或 portable-v3。
        command: 原样记录的实际命令参数列表；本函数不执行它。

    Returns:
        rqg.graph-build-inputs.v1 记录，状态为 CAPTURED_NOT_BUILT。

    Raises:
        ValueError: 身份、工具链、命令或环境与声明冲突。
    """
    source = source.resolve(strict=True)
    target_dir = target_dir.expanduser().resolve()
    if profile not in {"dev", "release"} or not command:
        raise ValueError("必须提供 dev/release profile 和实际构建命令")
    if not cpu_isa_variant.strip() or not target_triple.strip():
        raise ValueError("必须明确 target triple 与 CPU ISA variant")
    head = git_output(source, "rev-parse", "HEAD")
    identity = read_graph_source_identity(source, head)
    working_directory = Path.cwd().resolve()
    environment = read_build_environment(working_directory)
    if (
        "CARGO_TARGET_DIR" not in os.environ
        or Path(os.environ["CARGO_TARGET_DIR"]).expanduser().resolve() != target_dir
    ):
        raise ValueError(
            f"请先将 CARGO_TARGET_DIR 设为 {target_dir}，并在实际构建中保持一致"
        )
    if (
        len(command) < 2
        or Path(command[0]).name not in {"cargo", "cargo.exe"}
        or command[1] != "build"
    ):
        raise ValueError(
            "请记录既定的 cargo build 参数列表，不记录 shell 字符串或包装命令"
        )
    if any(token.split("=", 1)[0] == "--config" for token in command):
        raise ValueError("尚不支持命令行 --config 覆盖；不能猜测实际构建配置")
    feature_options = [
        command[index + 1]
        for index, token in enumerate(command[:-1])
        if token == "--features"
    ]
    feature_options.extend(
        token.split("=", 1)[1] for token in command if token.startswith("--features=")
    )
    if (
        feature_options != ["flow"]
        or "--all-features" in command
        or "--locked" not in command
    ):
        raise ValueError("构建命令必须显式使用 --locked 和唯一 --features flow")
    if (
        ("--release" in command) != (profile == "release")
        or "--profile" in command
        or any(token.startswith("--profile=") for token in command)
    ):
        raise ValueError("dev/release 声明与实际命令 profile 不同")
    selectors = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    selectors.add_argument("--target", action="append", default=[])
    selectors.add_argument("--target-dir", type=Path)
    selectors.add_argument("--manifest-path", type=Path, default=Path("Cargo.toml"))
    selectors.add_argument("--package", "-p")
    selectors.add_argument("--bin")
    selected, _remaining = selectors.parse_known_args(command[2:])
    target_selection = resolve_build_target(target_triple, selected.target, environment)
    if (
        selected.target_dir is not None
        and selected.target_dir.expanduser().resolve() != target_dir
    ):
        raise ValueError("命令 --target-dir 覆盖了捕获的构建目录")
    verify_staged_graph(source, selected.manifest_path)
    if selected.package not in (None, "rqg-graph") or selected.bin not in (
        None,
        "rqg-graph",
    ):
        raise ValueError("构建命令必须生成 rqg-graph 可执行文件")
    if any(
        token.split("=", 1)[0]
        in {
            "--lib",
            "--example",
            "--examples",
            "--test",
            "--tests",
            "--bench",
            "--benches",
        }
        for token in command
    ):
        raise ValueError("不能用仅构建库、示例或测试的命令登记 CLI")
    flags = " ".join((*environment["environment"].values(), *command)).replace(
        "\x1f", " "
    )
    for config_flags in environment["cargo_rustflags"].values():
        flags += " " + " ".join(config_flags)
    cpu_flags = re.findall(
        r"(?:target-cpu\s*=\s*|-(?:march|mcpu)=)([^\s\"'\],}]+)", flags
    )
    if cpu_isa_variant == "generic" and any(
        cpu not in {"generic", "x86-64"} for cpu in cpu_flags
    ):
        raise ValueError("generic 声明与显式 CPU 编译参数冲突")
    versions = {}
    for name, arguments, expected in (
        ("rustc", ["-vV"], EXPECTED_RUSTC),
        ("cargo", ["--version"], EXPECTED_CARGO),
    ):
        requested = os.environ.get("RUSTC", "rustc") if name == "rustc" else "cargo"
        executable = shutil.which(requested)
        if executable is None:
            raise ValueError(f"缺少实际构建工具：{requested}")
        completed = subprocess.run(
            [executable, *arguments],
            cwd=source / "runtime/rqggraph",
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
        version = completed.stdout.strip()
        if not version or version.splitlines()[0] != expected:
            raise ValueError(f"{name} 版本不符：{version}")
        versions[name] = {"executable": os.path.abspath(executable), "version": version}
    rustc_fields = dict(
        line.split(": ", 1)
        for line in versions["rustc"]["version"].splitlines()[1:]
        if ": " in line
    )
    if "host" not in rustc_fields or rustc_fields["host"] != target_triple:
        raise ValueError("当前工具只登记本机原生目标；交叉编译不得代签平台运行验收")
    return {
        "schema": "rqg.graph-build-inputs.v1",
        "status": "CAPTURED_NOT_BUILT",
        "captured_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "build_source_absolute_path": str(source),
        "source": identity,
        "tracked_dirty_at_build": bool(
            git_output(source, "status", "--porcelain=v1", "--untracked-files=no")
        ),
        "cargo_target_dir": str(target_dir),
        "profile": profile,
        "host_and_target_triple": target_triple,
        "has_explicit_target": target_selection["has_explicit_target"],
        "target_selection": target_selection,
        "cpu_isa_variant": cpu_isa_variant,
        "build_command": command,
        "build_command_working_directory": str(working_directory),
        "command_record_source": "caller_command_to_execute_after_capture",
        "profile_environment_and_cargo_config": environment,
        "toolchain": versions,
        "features": ["flow"],
    }


def finish_build_manifest(
    inputs: Path,
    binary: Path,
    bundle: Path,
    build_log: Path,
    build_exit_code: int,
) -> dict[str, Any]:
    """复核构建前后身份，将成功构建的产物登记为尚未验收的安装资产。

    Args:
        inputs: capture 输出的原始 JSON；原始构建身份不会改写成验收 HEAD。
        binary: 本次构建产生的可执行文件。
        bundle: 已独立封存的同源候选，版本从其 RELEASE.lock 读取。
        build_log: 实际构建完整日志，必须含 Cargo 成功结束记录。
        build_exit_code: shell 保存的真实 Cargo/pipeline 退出码。

    Returns:
        既有 rqg.local-codex-build-record.v1 安装清单；功能验收为 NOT_RUN。

    Raises:
        ValueError: 构建失败、缺少证据或任一原生输入发生变化。
    """
    if build_exit_code != 0:
        raise ValueError(f"实际构建退出码为 {build_exit_code}，不能生成可安装清单")
    receipt = json.loads(inputs.read_text(encoding="utf-8"))
    required = {
        "schema",
        "status",
        "captured_at_utc",
        "build_source_absolute_path",
        "source",
        "tracked_dirty_at_build",
        "cargo_target_dir",
        "profile",
        "host_and_target_triple",
        "has_explicit_target",
        "target_selection",
        "cpu_isa_variant",
        "build_command",
        "build_command_working_directory",
        "profile_environment_and_cargo_config",
        "toolchain",
        "features",
    }
    if not isinstance(receipt, dict) or not required <= receipt.keys():
        raise ValueError("构建前记录缺少必填字段")
    if (
        receipt["schema"] != "rqg.graph-build-inputs.v1"
        or receipt["status"] != "CAPTURED_NOT_BUILT"
    ):
        raise ValueError("构建前记录 schema/status 不符")
    if not isinstance(receipt["has_explicit_target"], bool):
        raise ValueError("构建前记录必须明确是否使用显式 target")
    source = Path(receipt["build_source_absolute_path"]).resolve(strict=True)
    identity = read_graph_source_identity(source, receipt["source"]["source_head"])
    selector = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    selector.add_argument("--manifest-path", type=Path, required=True)
    options, _ = selector.parse_known_args(receipt["build_command"][2:])
    verify_staged_graph(source, Path(receipt["build_command_working_directory"]) / options.manifest_path)
    if (
        identity != receipt["source"]
        or read_build_environment(Path(receipt["build_command_working_directory"]))
        != receipt["profile_environment_and_cargo_config"]
    ):
        raise ValueError("构建前后原生输入或编译环境变化；不能登记同源产物")
    if (
        receipt["target_selection"]["has_explicit_target"]
        != receipt["has_explicit_target"]
        or receipt["target_selection"]["target_triple"]
        != receipt["host_and_target_triple"]
    ):
        raise ValueError("构建前目标来源与实际产物布局记录冲突")
    if receipt["features"] != ["flow"]:
        raise ValueError("构建前记录不符合 flow feature 合同")
    for name, arguments in (("rustc", ["-vV"]), ("cargo", ["--version"])):
        current = subprocess.run(
            [receipt["toolchain"][name]["executable"], *arguments],
            cwd=source / "runtime/rqggraph",
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
        if current.stdout.strip() != receipt["toolchain"][name]["version"]:
            raise ValueError(f"构建前后 {name} 版本变化")
    binary = binary.resolve(strict=True)
    output_directory = Path(receipt["cargo_target_dir"])
    if receipt["has_explicit_target"]:
        output_directory /= receipt["host_and_target_triple"]
    expected_binary = (
        output_directory
        / ("debug" if receipt["profile"] == "dev" else "release")
        / (
            "rqg-graph.exe"
            if "windows" in receipt["host_and_target_triple"]
            else "rqg-graph"
        )
    )
    if binary != expected_binary.resolve() or not binary.is_file():
        raise ValueError("binary 不属于捕获的 target/triple/profile 输出位置")
    log_text = build_log.read_text(encoding="utf-8", errors="replace")
    if not re.search(
        r"Finished\s+`?" + re.escape(receipt["profile"]) + r"`?\s", log_text
    ):
        raise ValueError("构建日志没有相应 profile 的 Cargo Finished 记录")
    bundle = bundle.resolve(strict=True)
    candidate_identity = read_graph_source_identity(bundle, identity["source_head"])
    for field in identity:
        if (
            field != "bifrost_overlay_manifest"
            and candidate_identity[field] != identity[field]
        ):
            raise ValueError(f"候选与构建原生身份不同：{field}")
    release_lock = dict(
        line.split("=", 1)
        for line in (bundle / "metadata/RELEASE.lock")
        .read_text(encoding="utf-8")
        .splitlines()
        if "=" in line
    )
    integrity = verify_release_integrity(
        {
            "REPO_QUALITY_GUARD_HOME": str(bundle),
            "REPO_QUALITY_GUARD_RELEASE_SEAL": release_lock["manifest_sha256"],
        }
    )
    if not integrity.passed:
        raise ValueError("候选完整性失败：" + "; ".join(integrity.issues))
    glibc_version = None
    dependency_check = {"status": "NOT_RUN", "stdout": "", "stderr": ""}
    if receipt["host_and_target_triple"].endswith("linux-gnu"):
        symbols = subprocess.run(
            ["readelf", "--version-info", str(binary)],
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
        versions = {
            match
            for match in re.findall(r"\bGLIBC_([0-9]+(?:\.[0-9]+)+)\b", symbols.stdout)
        }
        if not versions:
            raise ValueError("ELF 没有可确认的 GLIBC 符号要求")
        glibc_version = max(
            versions, key=lambda value: tuple(map(int, value.split(".")))
        )
        dependencies = subprocess.run(
            ["ldd", str(binary)], capture_output=True, text=True, check=True, timeout=30
        )
        if "not found" in dependencies.stdout or "not found" in dependencies.stderr:
            raise ValueError(
                "ELF 运行依赖缺失：" + dependencies.stdout + dependencies.stderr
            )
        dependency_check = {
            "status": "PASS",
            "stdout": dependencies.stdout,
            "stderr": dependencies.stderr,
        }
    fresh = sorted(set(re.findall(r"^\s*Fresh\s+(\S+)", log_text, re.MULTILINE)))
    compiled = sorted(set(re.findall(r"^\s*Compiling\s+(\S+)", log_text, re.MULTILINE)))
    store_result = (
        "Compiling"
        if "brokk-bifrost-store" in compiled
        else ("Fresh" if "brokk-bifrost-store" in fresh else "not reported")
    )
    return {
        "schema": "rqg.local-codex-build-record.v1",
        "status": "BUILD_SUCCEEDED_ACCEPTANCE_NOT_RUN",
        "release_version": release_lock["version"],
        **identity,
        "input_head": identity["source_head"],
        "tracked_dirty_at_build": receipt["tracked_dirty_at_build"],
        "build_source_absolute_path": str(source),
        "build_inputs_record": str(inputs.resolve()),
        "build_inputs_record_sha256": sha256(inputs),
        "rustc_version_verbose": receipt["toolchain"]["rustc"]["version"],
        "cargo_version": receipt["toolchain"]["cargo"]["version"],
        "host_and_target_triple": receipt["host_and_target_triple"],
        "has_explicit_target": receipt["has_explicit_target"],
        "target_selection": receipt["target_selection"],
        "cpu_isa_variant": receipt["cpu_isa_variant"],
        "cargo_target_dir": receipt["cargo_target_dir"],
        "profile": receipt["profile"],
        "build_command": receipt["build_command"],
        "build_command_working_directory": receipt["build_command_working_directory"],
        "profile_environment_and_cargo_config": receipt[
            "profile_environment_and_cargo_config"
        ],
        "features": receipt["features"],
        "store_result": store_result,
        "fresh_crates": fresh,
        "compiled_crates": compiled,
        "build_exit_code": build_exit_code,
        "build_exit_code_source": "caller_saved_pipeline_status",
        "build_log": str(build_log.resolve()),
        "build_log_sha256": sha256(build_log),
        "binary_sha256": sha256(binary),
        "binary_size_bytes": binary.stat().st_size,
        "glibc_max_symbol_version": glibc_version,
        "runtime_dependency_check": dependency_check,
        "acceptance_source_head": git_output(bundle, "rev-parse", "HEAD"),
        "acceptance_source_tree": git_output(bundle, "rev-parse", "HEAD^{tree}"),
        "candidate_seal": release_lock["manifest_sha256"],
        "acceptance_binary_sha256": None,
        "evidence": [],
    }


def main(argv: list[str] | None = None) -> int:
    """执行 capture 或 finish；失败不生成可安装的成功清单。

    Args:
        argv: 显式 CLI 参数；未提供时读取命令行。

    Returns:
        成功为 0，输入或执行失败为 1；argparse 参数错误为 2。
    """
    parser = argparse.ArgumentParser(description=__doc__)
    operations = parser.add_subparsers(dest="operation", required=True)
    capture = operations.add_parser(
        "capture", help="构建前捕获真实身份；末尾 -- 后的命令只记录、不执行"
    )
    capture.add_argument("--source", type=Path, required=True)
    capture.add_argument("--target-dir", type=Path, required=True)
    capture.add_argument("--profile", choices=("dev", "release"), required=True)
    capture.add_argument("--target-triple", required=True)
    capture.add_argument("--cpu-isa-variant", required=True)
    capture.add_argument("--output", type=Path, required=True)
    capture.add_argument("command", nargs=argparse.REMAINDER)
    finish = operations.add_parser(
        "finish", help="核对成功构建及同源候选，生成现有安装 schema"
    )
    finish.add_argument("--inputs", type=Path, required=True)
    finish.add_argument("--binary", type=Path, required=True)
    finish.add_argument("--bundle", type=Path, required=True)
    finish.add_argument("--build-log", type=Path, required=True)
    finish.add_argument("--build-exit-code", type=int, required=True)
    finish.add_argument("--output", type=Path, required=True)
    options = parser.parse_args(argv)
    try:
        if options.output.exists():
            raise ValueError("输出已存在；保留原始构建身份，请使用新的输出路径")
        if options.operation == "capture":
            command = (
                options.command[1:]
                if options.command[:1] == ["--"]
                else options.command
            )
            record = capture_build_inputs(
                options.source,
                options.target_dir,
                options.profile,
                options.target_triple,
                options.cpu_isa_variant,
                command,
            )
        else:
            record = finish_build_manifest(
                options.inputs,
                options.binary,
                options.bundle,
                options.build_log,
                options.build_exit_code,
            )
        options.output.parent.mkdir(parents=True, exist_ok=True)
        with options.output.open("x", encoding="utf-8") as stream:
            json.dump(record, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        print(
            json.dumps(
                {
                    "path": str(options.output.resolve()),
                    "sha256": sha256(options.output),
                    "status": record["status"],
                },
                ensure_ascii=False,
            )
        )
        return 0
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
    ) as error:
        print(f"Graph 构建清单失败：{error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
