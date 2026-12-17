from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import asdict
from pathlib import Path

import tomllib

from .analysis_snapshot import RepositoryAnalysisSnapshot, store_content_bytes
from .config import private_cache_directory
from .local_material import unpack_findings
from .model import Finding
from .process_lifecycle import run_bounded_command
from .worktree_content import WorktreeReader


class RuffRunner:
    """
    负责调用 Ruff lint 与 formatter 并转换诊断结果。

    执行失败也会转换为显式发现，保证 Ruff 运行状态可审计。
    """

    def __init__(
        self,
        root: Path,
        cache_root: Path,
        environment: dict[str, str],
        exclude: tuple[str, ...] = (),
    ) -> None:
        """
        初始化 Ruff 执行器。

        Args:
            root: 目标仓库根目录。
            cache_root: uvx/ruff 可写缓存根目录。
            environment: 子进程基础环境变量。
            exclude: 生效的扫描排除模式。

        Returns:
            None。
        """
        self.root = root
        self.excludes = tuple(
            pattern.removesuffix("/**")
            for pattern in dict.fromkeys((".agents", ".git", *exclude))
        )
        self._install_error = ""
        self.subprocess_env = dict(environment)
        self.subprocess_env["UV_CACHE_DIR"] = str(cache_root / "uv-cache")
        self.subprocess_env["UV_TOOL_DIR"] = str(cache_root / "uv-tools")
        self.subprocess_env["UV_PYTHON_INSTALL_DIR"] = str(cache_root / "uv-python")
        self.subprocess_env["XDG_CACHE_HOME"] = str(cache_root / "xdg-cache")
        self.subprocess_env["XDG_CONFIG_HOME"] = str(cache_root / "xdg-config")
        self.subprocess_env["XDG_DATA_HOME"] = str(cache_root / "xdg-data")

    def run(
        self,
        check_format: bool = False,
        *,
        worktree: RepositoryAnalysisSnapshot | None = None,
    ) -> list[Finding]:
        """
        运行 Ruff lint，并按需检查代码格式。

        Args:
            check_format: 是否同时执行 Ruff formatter 检查。
            worktree: Git WORKTREE 的完整路径清单，用于安全复用 Ruff 诊断。

        Returns:
            Ruff 产生的统一发现列表。
        """
        command = self._resolve_ruff_command()
        if isinstance(command, Finding):
            raise RuntimeError(command.message)
        if worktree is not None and worktree.label == "WORKTREE" and len(command) == 1:
            incremental = self._run_worktree(command, check_format, worktree)
            if incremental is not None:
                return incremental
        return self._run_checked(command, check_format)

    def _run_checked(
        self,
        command: list[str],
        check_format: bool,
    ) -> list[Finding]:
        """Run full-scope lint and the requested formatting check."""
        findings = self._require_success(self._run_linter(command), "QG901")
        if check_format:
            findings.extend(
                self._require_success(self._run_formatter(command), "QG902")
            )
        return findings

    @staticmethod
    def _require_success(findings: list[Finding], code: str) -> list[Finding]:
        """Return completed diagnostics or surface a Ruff execution failure."""
        failure = next((item for item in findings if item.code == code), None)
        if failure is not None:
            raise RuntimeError(failure.message)
        return findings

    def _ruff_files(
        self, command: list[str], *, formatter: bool
    ) -> tuple[str, ...] | None:
        """Use Ruff's own resolver, preserving lint and format exclude flags."""
        result = run_bounded_command(
            [
                *command,
                "check",
                ".",
                "--show-files",
                "--no-cache",
                "--exclude" if formatter else "--extend-exclude",
                ",".join(self.excludes),
            ],
            cwd=self.root,
            env=self.subprocess_env,
            stall_timeout=60,
            heartbeat_interval=10,
        )
        if result.returncode != 0:
            return None
        root = self.root.resolve()
        paths = []
        for line in result.stdout.splitlines():
            path = Path(line)
            if (
                not path.is_absolute()
                or not path.is_relative_to(root)
                or not path.is_file()
            ):
                return None
            paths.append(path.relative_to(root).as_posix())
        if len(set(paths)) != len(paths):
            return None
        return tuple(sorted(paths))

    def _config_digest(
        self,
        command: list[str],
        paths: set[str],
        worktree: RepositoryAnalysisSnapshot,
    ) -> str:
        """Bind diagnostics to source namespaces, Ruff, and reachable configuration."""
        root = self.root.resolve()
        executable = Path(command[0]).resolve(strict=True)
        info = executable.stat()
        digest = hashlib.sha256(
            repr(
                (
                    str(executable),
                    info.st_dev,
                    info.st_ino,
                    info.st_size,
                    info.st_ctime_ns,
                    info.st_mtime_ns,
                    self.excludes,
                )
            ).encode()
        )
        directories = {root, *root.parents}
        for relative in paths:
            directories.update((root / relative).parents)
        config_names = (".ruff.toml", "ruff.toml", "pyproject.toml")
        pending = sorted(
            folder / name for folder in directories for name in config_names
        )
        pending.append(
            Path(self.subprocess_env["XDG_CONFIG_HOME"]) / "ruff" / "ruff.toml"
        )
        seen = set()
        for relative, item in sorted(worktree.inputs.items()):
            if item.role != "missing":
                digest.update(os.fsencode(relative) + b"\0")
        while pending:
            path = pending.pop().resolve()
            if path in seen or not path.is_file():
                continue
            seen.add(path)
            raw = path.read_bytes()
            digest.update(os.fsencode(path) + b"\0" + hashlib.sha256(raw).digest())
            config = tomllib.loads(raw.decode("utf-8"))
            if path.name == "pyproject.toml":
                config = config.get("tool", {}).get("ruff", {})
            extend = config.get("extend")
            if extend and not isinstance(extend, str):
                raise ValueError("Ruff extend 必须为配置文件路径。")
            if extend:
                pending.append(
                    path.parent / os.path.expandvars(os.path.expanduser(extend))
                )
        return digest.hexdigest()

    def _source_digests(self, paths: set[str]) -> dict[str, str] | None:
        """Capture current digests for the file set selected by Ruff."""
        with WorktreeReader(self.root, shared_reads=True) as reader:
            sources = {}
            for relative in sorted(paths):
                status = reader.inspect(relative)
                if status is None or not status.regular:
                    return None
                sources[relative], _ = reader.read(relative, status)
        return sources

    def _run_worktree(
        self,
        command: list[str],
        check_format: bool,
        worktree: RepositoryAnalysisSnapshot,
    ) -> list[Finding] | None:
        """Replace only dirty per-file diagnostics and retain clean partitions."""
        try:
            lint_paths = self._ruff_files(command, formatter=False)
            format_paths = (
                self._ruff_files(command, formatter=True) if check_format else ()
            )
            if lint_paths is None or format_paths is None:
                return None
            paths = set(lint_paths) | set(format_paths)
            config = self._config_digest(command, paths, worktree)
            sources = self._source_digests(paths)
        except (
            OSError,
            ValueError,
            RuntimeError,
            subprocess.TimeoutExpired,
        ):
            return None
        if sources is None:
            return None
        name = hashlib.sha256(os.fsencode(self.root.resolve())).hexdigest() + ".json"
        receipt = private_cache_directory("ruff-worktree-v1") / name
        prior = self._load_receipt(receipt, config, lint_paths, format_paths)
        if prior is None:
            dirty_lint = dirty_format = None
        else:
            dirty = {path for path in paths if sources[path] != prior["sources"][path]}
            dirty_lint = tuple(path for path in lint_paths if path in dirty)
            dirty_format = tuple(path for path in format_paths if path in dirty)
            if any(
                sum(len(os.fsencode(path)) + 1 for path in dirty_paths) > 12_000
                for dirty_paths in (dirty_lint, dirty_format)
            ):
                prior = None
                dirty_lint = dirty_format = None
        lint = self._require_success(self._run_linter(command, dirty_lint), "QG901")
        fmt = (
            self._require_success(self._run_formatter(command, dirty_format), "QG902")
            if check_format
            else []
        )
        # Some Ruff releases can return a directory-level formatter diagnostic.
        # Such a diagnostic has no reusable per-file partition.
        if any(Path(item.path).as_posix() not in paths for item in [*lint, *fmt]):
            return (
                self._run_checked(command, check_format)
                if prior is not None
                else lint + fmt
            )
        if prior is not None:
            lint += [
                Finding(**row)
                for row in prior["lint"]
                if Path(row["path"]).as_posix() not in dirty_lint
            ]
            fmt += [
                Finding(**row)
                for row in prior["format"]
                if Path(row["path"]).as_posix() not in dirty_format
            ]
        if self._source_digests(paths) != sources:
            raise RuntimeError("Ruff 源码在校验期间发生变化，请重新审计。")
        if self._config_digest(command, paths, worktree) != config:
            raise RuntimeError("Ruff 配置在校验期间发生变化，请重新审计。")

        def location(item):
            """Order diagnostics by source position and rule.

            Args:
                item: One lint or formatting diagnostic.

            Returns:
                A stable ordering key shared by both result streams.
            """
            return item.path, item.line, item.column, item.code

        lint.sort(key=location)
        fmt.sort(key=location)
        payload = {
            "config": config,
            "sources": sources,
            "lint_paths": list(lint_paths),
            "format_paths": list(format_paths),
            "lint": [asdict(item) for item in lint],
            "format": [asdict(item) for item in fmt],
        }
        if prior != payload:
            store_content_bytes(
                receipt, json.dumps(payload, ensure_ascii=True).encode()
            )
        return lint + fmt

    @staticmethod
    def _load_receipt(
        path: Path,
        config: str,
        lint: tuple[str, ...],
        formatter: tuple[str, ...],
    ) -> dict | None:
        """Verify the stored Ruff diagnostics and their exact input scope."""
        try:
            data = json.loads(path.read_bytes())
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        sources = data.get("sources")
        if (
            data.get("config") != config
            or data.get("lint_paths") != list(lint)
            or data.get("format_paths") != list(formatter)
            or not isinstance(sources, dict)
            or set(sources) != set(lint) | set(formatter)
            or unpack_findings(data.get("lint")) is None
            or unpack_findings(data.get("format")) is None
        ):
            return None
        return data

    @staticmethod
    def _path_arguments(paths: tuple[str, ...] | None) -> list[str]:
        """Select Ruff's full-tree entry or explicit files with exclusions applied."""
        if paths is None:
            return ["."]
        return ["--force-exclude", "--", *paths]

    def _resolve_ruff_command(self) -> list[str] | Finding:
        """
        解析可用 Ruff 命令，必要时只从随包离线 wheelhouse 安装。

        Returns:
            可执行 Ruff 命令前缀；失败时返回 QG900 发现。
        """
        executable = shutil.which("ruff")
        if executable is not None:
            return [executable]
        if importlib.util.find_spec("ruff") is not None:
            # 被审仓库是工具输入；同名包不参与 Python 工具的启动导入。
            return [sys.executable, "-P", "-m", "ruff"]
        directory = Path(__file__).resolve().parents[2] / "offline" / "wheelhouse"
        wheelhouse = (
            directory
            if directory.is_dir() and any(directory.glob("ruff*.whl"))
            else None
        )
        if wheelhouse is not None and self._install_ruff(
            ["--no-index", "--find-links", str(wheelhouse)]
        ):
            return [sys.executable, "-P", "-m", "ruff"]
        # The local installation is authoritative first. A missing/incompatible
        # local Wheel may be resolved online, but never with pip's default
        # multi-minute retry/connection waits.
        if self._online_registry_reachable() and self._install_ruff(
            ["--retries", "0", "--timeout", "3"]
        ):
            return [sys.executable, "-P", "-m", "ruff"]
        return Finding(
            code="QG900",
            severity="error",
            confidence="high",
            path=".",
            line=1,
            column=1,
            message=("Ruff 依赖安装失败，扫描未执行：" + self._install_error),
            suggestion="优先安装本地 Ruff Wheel；联网可用时允许从索引安装后重试。",
            source="integration",
        )

    def _online_registry_reachable(self) -> bool:
        """Check index reachability once before a potentially long pip invocation.

        Returns:
            True when an HTTP registry responds, including an authorization error.
        """
        index = self.subprocess_env.get("PIP_INDEX_URL", "https://pypi.org/simple/")
        if not index.startswith(("http://", "https://")):
            self._install_error = "unsupported HTTP package index; no online fallback"
            return False
        try:
            with urllib.request.urlopen(index, timeout=3) as response:
                response.read(1)
            return True
        except urllib.error.HTTPError:
            # HTTP 403/404 still demonstrates a working network; pip reports
            # authorization/package failures with its own exact diagnostics.
            return True
        except (OSError, urllib.error.URLError) as error:
            self._install_error = f"network probe failed: {type(error).__name__}"
            return False

    def _install_ruff(self, extra_args: list[str]) -> bool:
        """
        尝试把 Ruff 安装到当前 Python 环境。

        Args:
            extra_args: 传递给 pip install 的额外参数。

        Returns:
            安装后当前 Python 能 import ruff 时返回 True。
        """
        offline = "--no-index" in extra_args
        self._install_error = ""
        try:
            result = run_bounded_command(
                [
                    sys.executable,
                    "-P",
                    "-m",
                    "pip",
                    "install",
                    "--disable-pip-version-check",
                    "--no-input",
                    *extra_args,
                    "ruff==0.15.20",
                ],
                env=self.subprocess_env,
                timeout=12 if offline else 15,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            self._install_error = f"pip {'offline' if offline else 'online'}: {error}"
            return False
        if result.returncode != 0:
            self._install_error = (
                f"pip {'offline' if offline else 'online'} exit={result.returncode}: "
                f"{(result.stderr or result.stdout)[-1000:]}"
            )
            return False
        try:
            probe = run_bounded_command(
                [sys.executable, "-P", "-c", "import ruff"],
                env=self.subprocess_env,
                timeout=5,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            self._install_error = f"Ruff import probe: {error}"
            return False
        if probe.returncode != 0:
            self._install_error = (
                f"Ruff import probe exit={probe.returncode}: {probe.stderr[-1000:]}"
            )
        return probe.returncode == 0

    def _run_linter(
        self,
        command: list[str],
        paths: tuple[str, ...] | None = None,
    ) -> list[Finding]:
        """
        执行 Ruff lint 并转换 JSON 诊断。

        Args:
            command: Ruff 命令前缀。
            paths: 显式脏文件范围，None 使用既有整树入口。

        Returns:
            Ruff lint 诊断转换后的发现列表。
        """
        if paths == ():
            return []
        try:
            result = run_bounded_command(
                [
                    *command,
                    "check",
                    "--extend-exclude",
                    ",".join(self.excludes),
                    "--output-format",
                    "json",
                    "--no-cache",
                    *self._path_arguments(paths),
                ],
                cwd=self.root,
                env=self.subprocess_env,
                stall_timeout=60,
                heartbeat_interval=10,
            )
        except (OSError, subprocess.TimeoutExpired, RuntimeError) as error:
            return [self._command_failure("QG901", "Ruff lint 子进程失败", error)]
        if result.returncode not in {0, 1}:
            return [self._execution_failure("QG901", "Ruff lint 执行失败", result)]
        if result.returncode == 1 and not result.stdout.strip():
            return [self._execution_failure("QG901", "Ruff lint 执行失败", result)]
        try:
            diagnostics = json.loads(result.stdout or "[]")
        except json.JSONDecodeError:
            return [self._execution_failure("QG901", "Ruff JSON 输出无法解析", result)]
        findings: list[Finding] = []
        for diagnostic in diagnostics:
            location = diagnostic["location"]
            filename = Path(diagnostic["filename"])
            try:
                path = str(filename.resolve().relative_to(self.root.resolve()))
            except ValueError:
                path = str(filename)
            code = diagnostic["code"] or "RUFF"
            findings.append(
                Finding(
                    code=f"RUF:{code}",
                    severity="error" if code.startswith(("E", "F")) else "warning",
                    confidence="high",
                    path=path,
                    line=location["row"],
                    column=location["column"],
                    message=diagnostic["message"],
                    suggestion="运行 `ruff check . --fix` 处理可自动修复项，再人工审查剩余问题。",
                    source="ruff",
                    evidence={"url": diagnostic["url"]} if "url" in diagnostic else {},
                )
            )
        return findings

    def _run_formatter(
        self,
        command: list[str],
        paths: tuple[str, ...] | None = None,
    ) -> list[Finding]:
        """
        执行 Ruff formatter 检查并生成格式问题。

        Args:
            command: Ruff 命令前缀。
            paths: 显式脏文件范围，None 使用既有整树入口。

        Returns:
            格式检查问题列表。
        """
        if paths == ():
            return []
        try:
            result = run_bounded_command(
                [
                    *command,
                    "format",
                    "--check",
                    "--exclude",
                    ",".join(self.excludes),
                    "--no-cache",
                    *self._path_arguments(paths),
                ],
                cwd=self.root,
                env=self.subprocess_env,
                stall_timeout=60,
                heartbeat_interval=10,
            )
        except (OSError, subprocess.TimeoutExpired, RuntimeError) as error:
            return [self._command_failure("QG902", "Ruff format 子进程失败", error)]
        if result.returncode == 0:
            return []
        if result.returncode not in {1}:
            return [self._execution_failure("QG902", "Ruff format 执行失败", result)]
        candidates: list[str] = []
        output = result.stdout + "\n" + result.stderr
        for line in output.splitlines():
            marker = "Would reformat:"
            if marker in line:
                candidates.append(line.split(marker, 1)[1].strip())
        if not candidates:
            if "would be reformatted" not in output.lower():
                return [
                    self._execution_failure("QG902", "Ruff format 执行失败", result)
                ]
            candidates = ["."]
        return [
            Finding(
                code="RUF:FORMAT",
                severity="warning",
                confidence="high",
                path=path,
                line=1,
                column=1,
                message="文件不符合 Ruff formatter 输出。",
                suggestion="运行 `ruff format .`。",
                source="ruff",
            )
            for path in candidates
        ]

    @staticmethod
    def _command_failure(code: str, message: str, error: BaseException) -> Finding:
        """Report execution errors immediately, preserving their real exception."""
        return Finding(
            code=code,
            severity="error",
            confidence="high",
            path=".",
            line=1,
            column=1,
            message=f"{message}: {type(error).__name__}: {error}",
            source="integration",
        )

    def _execution_failure(
        self,
        code: str,
        message: str,
        result: subprocess.CompletedProcess[str],
    ) -> Finding:
        """
        把外部命令执行失败转换为统一发现。

        Args:
            code: 规则代码。
            message: 面向使用者的问题说明。
            result: 外部命令执行结果。

        Returns:
            表示执行失败的统一发现。
        """
        detail = (
            result.stderr.strip()
            or result.stdout.strip()
            or f"exit={result.returncode}"
        )
        return Finding(
            code=code,
            severity="error",
            confidence="high",
            path=".",
            line=1,
            column=1,
            message=f"{message}: {detail}",
            source="integration",
        )
