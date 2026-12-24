"""验证锁定依赖，按需在线安装；离线缓存由使用者自行提供。"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import importlib.util
import json
import os
import signal
import shutil
import subprocess
import sys
import tomllib
import time
import tempfile
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Mapping

# Allow the documented standalone file entrypoint as well as `python -m runtime...`.
# The installed Skill may live under `.agents`; anchor imports to this file,
# never to the caller's current working directory.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from runtime.install_tools import (
    ensure_node,
    find_uv,
    pep668_managed,
    prepare_linux_compiler,
    prepare_rust,
    python_package_installer,
)
from runtime.src.bootstrap_settings import BootstrapSettings, load_bootstrap_settings
from runtime.src.config import graph_cli_override
from runtime.src.process_lifecycle import process_alive

_LOCK_FILE = "runtime/dependencies.lock.json"
_OFFLINE_WHEELS = "offline/wheelhouse"
_OFFLINE_NODE_ARCHIVE = "offline/node_modules.zip"
_NETWORK_INSTALL_TIMEOUT_SECONDS = 180
_EXTERNAL_WHEEL_MAX_BYTES = 5 * 1024 * 1024
_EXTERNAL_WHEEL_TIMEOUT_SECONDS = 15


def _log(message: str) -> None:
    """Write bootstrap decisions to the agent-visible error stream."""
    sys.stderr.write(f"[QG] {message}\n")
    sys.stderr.flush()


def _read_lock(bundle: Path) -> dict[str, object]:
    """读取发布内依赖锁并验证固定 schema。"""
    path = bundle / _LOCK_FILE
    if not path.is_file():
        raise RuntimeError(f"缺少 {_LOCK_FILE}。")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if type(payload) is not dict or not {
        "schema",
        "registry",
        "python",
        "python_wheels",
        "node",
    }.issubset(payload):
        raise RuntimeError("runtime dependencies lock 缺少必需字段。")
    if payload["schema"] != "repository-quality-guard/dependencies-v1":
        raise RuntimeError("runtime dependencies lock schema 非法。")
    registry = payload["registry"]
    if type(registry) is not dict or set(registry) != {"python", "node"}:
        raise RuntimeError("runtime dependencies lock 缺少 registry 地址。")
    sdk = payload["python_wheels"]["rqgtest"]
    if not sdk["files"] or not sdk["version"]:
        raise RuntimeError("缺少 rqgtest 的版本或源码清单。")
    return payload


def _registry_url(
    lock: dict[str, object], kind: str, settings: BootstrapSettings
) -> str:
    """Return the configured registry for one dependency ecosystem."""
    override = settings.python_index_url if kind == "python" else settings.npm_registry
    if override:
        return override.strip()
    registry = lock["registry"]
    if type(registry) is not dict or type(registry[kind]) is not str:
        raise RuntimeError(f"依赖锁缺少 {kind} registry 地址。")
    return registry[kind]


def _cache_root(settings: BootstrapSettings) -> Path:
    """Return the normalized repository-external dependency cache root."""
    return settings.cache_root


def _bootstrap_owner_pid(owner_file: Path) -> int | None:
    """Read a bootstrap-lock owner PID from the canonical lock envelope.

    Missing owner files are treated as an incomplete lock publication so the
    caller can use lock age to distinguish a concurrent creator from stale state.
    Malformed published envelopes are contract failures and are not downgraded to
    an anonymous lock.
    """
    try:
        raw = owner_file.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as error:
        raise RuntimeError(f"无法读取依赖安装锁 owner: {owner_file}") from error
    try:
        owner = json.loads(raw)
    except ValueError as error:
        raise RuntimeError(f"依赖安装锁 owner JSON 非法: {owner_file}") from error
    if type(owner) is not dict or "pid" not in owner or type(owner["pid"]) is not int:
        raise RuntimeError(f"依赖安装锁 owner 协议非法: {owner_file}")
    return owner["pid"] if owner["pid"] > 0 else None


@contextmanager
def _bootstrap_single_flight(settings: BootstrapSettings):
    """Serialize dependency preparation for one user cache to avoid concurrent pip/npm writes.

    Args:
        settings: 指定依赖缓存目录的安装配置。

    Yields:
        持锁期间交由调用方执行的安装区间。
    """
    root = _cache_root(settings)
    root.mkdir(parents=True, exist_ok=True)
    lock = root / "bootstrap.lock"
    started = time.monotonic()
    last_log = 0.0
    while True:
        try:
            lock.mkdir()
        except FileExistsError:
            acquired = False
        else:
            acquired = True
        if acquired:
            (lock / "owner.json").write_text(
                json.dumps({"pid": os.getpid(), "started_at": time.time()}),
                encoding="utf-8",
            )
            break
        owner_file = lock / "owner.json"
        pid = _bootstrap_owner_pid(owner_file)
        if pid is None:
            try:
                lock_age = time.time() - lock.stat().st_mtime
            except FileNotFoundError:
                continue
            if lock_age > 5:
                shutil.rmtree(lock, ignore_errors=True)
                _log("清理无 owner 的失效依赖安装锁。")
                continue
        elif not process_alive(pid):
            shutil.rmtree(lock, ignore_errors=True)
            _log(f"清理失效依赖安装锁：owner pid={pid} 已退出。")
            continue
        now = time.monotonic()
        if last_log == 0.0 or now - last_log >= 5:
            detail = f" pid={pid}" if pid is not None else ""
            _log(
                "另一个 Repository Quality Guard 正在准备运行环境；"
                f"正在等待{detail} elapsed={now - started:.1f}s。"
            )
            last_log = now
        time.sleep(0.25)
    try:
        yield
    finally:
        shutil.rmtree(lock, ignore_errors=True)


def _managed_wheelhouse(settings: BootstrapSettings) -> Path:
    """Return the managed user cache used to persist verified Python wheels."""
    return _cache_root(settings) / "python" / "wheelhouse"


def _seed_wheel_cache(bundle: Path, settings: BootstrapSettings) -> Path | None:
    """Copy release-provided wheels into the managed cache when media exists."""
    source = bundle / _OFFLINE_WHEELS
    if not source.is_dir() or not any(source.glob("*.whl")):
        return None
    target = _managed_wheelhouse(settings)
    target.mkdir(parents=True, exist_ok=True)
    for wheel in source.glob("*.whl"):
        destination = target / wheel.name
        if (
            not destination.is_file()
            or destination.stat().st_size != wheel.stat().st_size
        ):
            shutil.copy2(wheel, destination)
    return target


def _local_wheelhouses(bundle: Path, settings: BootstrapSettings) -> tuple[Path, ...]:
    """Return unique usable local wheelhouses in deterministic preference order."""
    candidates = (bundle / _OFFLINE_WHEELS, _managed_wheelhouse(settings))
    result: list[Path] = []
    seen: set[Path] = set()
    for candidate in candidates:
        resolved = candidate.expanduser().resolve()
        if resolved in seen or not resolved.is_dir() or not any(resolved.glob("*.whl")):
            continue
        seen.add(resolved)
        result.append(resolved)
    return tuple(result)


def _python_ready(lock: dict[str, object]) -> bool:
    """验证锁定 Python 包及 Tree-sitter Python parser 可实际加载。"""
    packages = lock["python"]
    if not isinstance(packages, dict):
        raise RuntimeError("dependencies.lock.json python 字段非法。")
    for name, version in packages.items():
        try:
            installed_version = importlib.metadata.version(str(name))
        except importlib.metadata.PackageNotFoundError:
            return False
        if installed_version != str(version):
            return False
    if importlib.util.find_spec("ruff") is None:
        return False
    try:
        from apted import APTED, Config
        from tree_sitter import Language, Parser
        import tree_sitter_python
    except ImportError:
        return False
    parser = Parser(Language(tree_sitter_python.language()))
    return APTED is not None and Config is not None and parser is not None


_REQUIRED_TREE_SITTER_GRAMMARS = (
    "css",
    "javascript",
    "typescript",
    "tsx",
    "java",
    "c",
    "cpp",
    "go",
    "rust",
)


def _tree_sitter_grammar_cache_ready() -> bool:
    """Check the exact native grammar files consumed by the offline syntax projection."""
    try:
        from tree_sitter_language_pack import cache_dir
    except ImportError:
        return False
    suffix = (
        ".dll" if os.name == "nt" else (".dylib" if sys.platform == "darwin" else ".so")
    )
    cache = Path(cache_dir())
    return all(
        (cache / f"libtree_sitter_{language}{suffix}").is_file()
        for language in _REQUIRED_TREE_SITTER_GRAMMARS
    )


def _ensure_tree_sitter_grammars(settings: BootstrapSettings) -> None:
    """Prepare grammars at installation time; never download them during an audit."""
    if _tree_sitter_grammar_cache_ready():
        _log("Tree-sitter language grammar cache is ready.")
        return
    if settings.offline_only:
        raise RuntimeError(
            "缺少离线 Tree-sitter grammar payload；离线安装包必须包含 "
            "javascript/typescript/tsx/java/c/cpp/go/rust grammar cache。"
        )
    _log(
        f"正在按官方摘要安装 {len(_REQUIRED_TREE_SITTER_GRAMMARS)} 个 Tree-sitter 语法库。"
    )
    if (
        not _run(
            [
                sys.executable,
                str(Path(__file__).resolve().parent / "src" / "grammar_install.py"),
                *_REQUIRED_TREE_SITTER_GRAMMARS,
            ],
            environment=settings.environment,
            timeout=_NETWORK_INSTALL_TIMEOUT_SECONDS,
        )
        or not _tree_sitter_grammar_cache_ready()
    ):
        raise RuntimeError(
            "Tree-sitter grammar 预下载失败或缓存不完整；拒绝启动多语言 QG 扫描。"
        )
    _log("Tree-sitter grammar cache preparation completed.")


def _run(
    command: list[str],
    environment: Mapping[str, str],
    timeout: float | None = None,
) -> bool:
    """执行安装命令；超时或中断时清理整个安装进程树。"""
    process: subprocess.Popen[bytes] | None = None
    try:
        process = subprocess.Popen(
            command,
            env=dict(environment),
            stdout=sys.stderr,
            start_new_session=os.name != "nt",
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
        )
        exit_code = process.wait(timeout=timeout)
        if exit_code:
            _log(f"依赖命令 {Path(command[0]).name} 失败，exit={exit_code}；不再等待。")
        return exit_code == 0
    except subprocess.TimeoutExpired:
        executable = Path(command[0]).name if command else "dependency command"
        _log(f"依赖安装超时：{executable} 超过 {timeout:g}s，正在清理安装进程树。")
        return False
    finally:
        if process is not None and process.poll() is None:
            if os.name == "nt":
                try:
                    subprocess.run(
                        ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        check=False,
                        timeout=5,
                    )
                except (OSError, subprocess.TimeoutExpired):
                    process.kill()
            else:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pass
            if os.name != "nt":
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            if process.poll() is None:
                process.kill()
                process.wait(timeout=3)


class PythonDependencyError(RuntimeError):
    """Report failed installation of a locked Python dependency.

    This exception tells the entrypoint that the operation can be retried in an
    isolated interpreter before continuing with native dependencies.
    """


def _install_python(
    bundle: Path, lock: dict[str, object], settings: BootstrapSettings
) -> None:
    """优先使用随包 wheelhouse；仅缺少/失效时才尝试有界联网安装。"""
    if _python_ready(lock):
        _log("Python 锁定依赖已就绪。")
        return
    base, installer_env = python_package_installer()
    installer_env.update(settings.environment)
    if base[1:2] == ["pip"]:
        installer_env.update(UV_HTTP_TIMEOUT="30", UV_HTTP_RETRIES="2")
        network_options = []
    else:
        base.append("--disable-pip-version-check")
        network_options = ["--retries", "2", "--timeout", "30"]
    packages = lock["python"]
    if not isinstance(packages, dict):
        raise RuntimeError("dependencies.lock.json python 字段非法。")
    requirements = [f"{name}=={version}" for name, version in sorted(packages.items())]
    _seed_wheel_cache(bundle, settings)
    wheelhouses = _local_wheelhouses(bundle, settings)
    if wheelhouses:
        for wheelhouse in wheelhouses:
            _log(f"发现本地 Python wheelhouse，优先离线安装: {wheelhouse}")
            if _run(
                [*base, "--no-index", "--find-links", str(wheelhouse), *requirements],
                environment=installer_env,
                timeout=30,
            ):
                importlib.invalidate_caches()
                if _python_ready(lock):
                    _log("离线 Python 依赖安装完成。")
                    return
        _log("本地 wheel 不适用于当前 Python/操作系统，准备检查网络。")
    else:
        _log("未找到可用的本地 Python wheelhouse。")
    if settings.offline_only:
        raise RuntimeError("缺少可用的锁定 Python 依赖；离线模式禁止联网。")
    _log("正在从 PyPI 在线安装锁定 Python 依赖。")
    if _run(
        [
            *base,
            "--index-url",
            _registry_url(lock, "python", settings),
            *network_options,
            *requirements,
        ],
        environment=installer_env,
        timeout=_NETWORK_INSTALL_TIMEOUT_SECONDS,
    ):
        importlib.invalidate_caches()
        if _python_ready(lock):
            _log("在线 Python 依赖安装完成。")
            return
    raise PythonDependencyError(
        "锁定 Python 依赖在线安装失败。发行包不含离线介质，请检查依赖源、网络与本地缓存。"
    )


def _node_packages(lock: dict[str, object]) -> dict[str, str]:
    """返回 node package -> version 映射。"""
    packages = lock["node"]
    if not isinstance(packages, dict):
        raise RuntimeError("dependencies.lock.json node 字段非法。")
    return {str(name): str(version) for name, version in packages.items()}


def _node_probe(
    node_modules: Path, lock: dict[str, object], settings: BootstrapSettings
) -> bool:
    """用 Node 实际加载 TypeScript/PostCSS 并校验版本。"""
    node = shutil.which("node")
    if node is None or not node_modules.is_dir():
        return False
    packages = _node_packages(lock)
    script = r"""
const path = require('path');
const fs = require('fs');
const root = process.argv[1];
const expected = JSON.parse(process.argv[2]);
const ts = require(path.join(root, 'typescript', 'lib', 'typescript.js'));
if (String(ts.version) !== String(expected.typescript)) process.exit(3);
const postcssPkg = require(path.join(root, 'postcss', 'package.json'));
if (String(postcssPkg.version) !== String(expected.postcss)) process.exit(4);
for (const name of ['nanoid', 'picocolors', 'source-map-js']) {
  let packagePath = path.join(root, name, 'package.json');
  if (!fs.existsSync(packagePath)) packagePath = path.join(root, 'postcss', 'node_modules', name, 'package.json');
  const pkg = require(packagePath);
  if (String(pkg.version) !== String(expected[name])) process.exit(5);
}
"""
    try:
        result = subprocess.run(
            [
                node,
                "-e",
                script,
                str(node_modules),
                json.dumps(packages, sort_keys=True),
            ],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=settings.environment,
            timeout=10,
        )
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _copy_offline_node_modules(bundle: Path, node_modules: Path) -> bool:
    """把 `.skill` 的离线 Node archive 解到仓库外 cache。"""
    archive = bundle / _OFFLINE_NODE_ARCHIVE
    if not archive.is_file():
        return False
    target_root = node_modules.parent
    temporary = target_root.with_name(target_root.name + ".offline-new")
    shutil.rmtree(temporary, ignore_errors=True)
    temporary.mkdir(parents=True, exist_ok=True)
    try:
        shutil.unpack_archive(str(archive), str(temporary / "node_modules"), "zip")
    except (OSError, ValueError):
        shutil.rmtree(temporary, ignore_errors=True)
        _log("离线 Node payload 解包失败，将检查在线安装条件。")
        return False
    target_root.parent.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(target_root, ignore_errors=True)
    os.replace(temporary, target_root)
    return True


def _managed_node_modules(lock: dict[str, object], settings: BootstrapSettings) -> Path:
    """Locate the dependency cache generation matching the current Node lock."""
    packages = _node_packages(lock)
    identity = "-".join(f"{name}-{packages[name]}" for name in sorted(packages))
    return _cache_root(settings) / "node" / identity / "node_modules"


def _existing_node_modules(
    lock: dict[str, object], settings: BootstrapSettings
) -> Path | None:
    """优先复用宿主已有且版本完全匹配的 Node packages。"""
    candidates: list[Path] = []
    if settings.node_modules:
        candidates.append(Path(settings.node_modules).expanduser())
    if os.name != "nt":
        node = shutil.which("node")
        if node is not None:
            candidates.append(
                Path(node).resolve().parent.parent / "lib" / "node_modules"
            )
    candidates.append(_managed_node_modules(lock, settings))
    seen: set[Path] = set()
    for candidate in candidates:
        resolved = candidate.expanduser().resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        if _node_probe(resolved, lock, settings):
            return resolved
    npm = shutil.which("npm")
    if npm is not None:
        try:
            result = subprocess.run(
                [npm, "root", "-g"],
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="surrogateescape",
                env=settings.environment,
                timeout=10,
            )
            if result.returncode == 0 and result.stdout.strip():
                resolved = Path(result.stdout.strip()).expanduser().resolve()
                if resolved not in seen and _node_probe(resolved, lock, settings):
                    return resolved
        except (OSError, subprocess.TimeoutExpired):
            _log("宿主 npm 全局依赖探测失败，继续检查离线介质。")
    return None


def _install_node_offline(
    bundle: Path,
    node_modules: Path,
    lock: dict[str, object],
    settings: BootstrapSettings,
) -> Path | None:
    """Install the locked Node payload from bundled offline media when present."""
    if (bundle / _OFFLINE_NODE_ARCHIVE).is_file():
        _log("发现离线 Node payload，优先离线安装。")
    else:
        _log("未找到离线 Node payload。")
        return None
    if not _copy_offline_node_modules(bundle, node_modules):
        return None
    if not _node_probe(node_modules, lock, settings):
        return None
    _log("离线 Node parser 依赖安装完成。")
    return node_modules


def _install_node_online(
    node_modules: Path,
    packages: dict[str, str],
    lock: dict[str, object],
    settings: BootstrapSettings,
) -> Path:
    """Install the locked Node payload from npm with bounded network execution."""
    environment = settings.environment.copy()
    ensure_node(environment, require_npm=True)
    node_path = environment.get("PATH", os.defpath)
    os.environ["PATH"] = node_path
    settings = replace(settings, environment=environment)
    npm = shutil.which("npm", path=node_path)
    if npm is None:
        raise RuntimeError(
            "缺少 npm，且没有可用的离线 Node payload；请安装 npm 或提供离线介质。"
        )
    _log("正在从 npm registry 在线安装锁定 Node parser 依赖。")
    prefix = node_modules.parent
    prefix.mkdir(parents=True, exist_ok=True)
    specs = [f"{name}@{version}" for name, version in sorted(packages.items())]
    command = [
        npm,
        "install",
        "--prefix",
        str(prefix),
        "--ignore-scripts",
        "--no-audit",
        "--no-fund",
        "--no-save",
        "--registry",
        _registry_url(lock, "node", settings),
        "--fetch-retries=2",
        "--fetch-timeout=30000",
        *specs,
    ]
    installed = _run(
        command,
        environment=settings.environment,
        timeout=_NETWORK_INSTALL_TIMEOUT_SECONDS,
    )
    if installed and _node_probe(node_modules, lock, settings):
        _log("在线 Node parser 依赖安装完成。")
        return node_modules
    raise RuntimeError(
        "锁定 Node parser 依赖在线安装失败。发行包不含离线介质，请检查依赖源、网络与本地缓存。"
    )


def _install_node(
    bundle: Path, lock: dict[str, object], settings: BootstrapSettings
) -> Path | None:
    """优先复用缓存/离线 payload；仅在允许时执行有界 npm 安装。"""
    if shutil.which("node") is None:
        raise RuntimeError("缺少 Node.js 运行环境；请安装 Node.js 后重新执行安装器。")
    existing = _existing_node_modules(lock, settings)
    if existing is not None:
        _log(f"Node 锁定依赖已就绪: {existing}")
        return existing
    packages = _node_packages(lock)
    node_modules = _managed_node_modules(lock, settings)
    offline = _install_node_offline(bundle, node_modules, lock, settings)
    if offline is not None:
        return offline
    if settings.offline_only:
        raise RuntimeError("缺少可用的锁定 Node parser 依赖；离线模式禁止联网。")
    return _install_node_online(node_modules, packages, lock, settings)


def _prune_managed_node_cache(
    keep_root: Path | None, settings: BootstrapSettings
) -> None:
    """删除 QG 自己管理的旧 Node 依赖版本；宿主 npm/pip cache 不归 Guard 管理。"""
    node_root = _cache_root(settings) / "node"
    if not node_root.is_dir():
        return
    keep = keep_root.resolve() if keep_root is not None else None
    for candidate in node_root.iterdir():
        if not candidate.is_dir():
            continue
        if keep is not None and candidate.resolve() == keep:
            continue
        shutil.rmtree(candidate)
    if not any(node_root.iterdir()):
        node_root.rmdir()


def _system_install_command() -> list[str] | None:
    """返回显式 opt-in 时可使用的常见系统包管理器命令。"""
    if shutil.which("apt-get"):
        return ["apt-get", "install", "-y", "nodejs", "npm", "clang"]
    if shutil.which("dnf"):
        return ["dnf", "install", "-y", "nodejs", "npm", "clang"]
    if shutil.which("yum"):
        return ["yum", "install", "-y", "nodejs", "npm", "clang"]
    if shutil.which("pacman"):
        return ["pacman", "-S", "--noconfirm", "nodejs", "npm", "clang"]
    if shutil.which("brew"):
        return ["brew", "install", "node", "llvm"]
    return None


def _maybe_install_system(settings: BootstrapSettings) -> None:
    """仅在显式 opt-in 时尝试补齐 Node/Clang 系统可执行文件。"""
    if not settings.install_system_dependencies:
        return
    if shutil.which("node") and (shutil.which("clang++") or shutil.which("clang")):
        return
    command = _system_install_command()
    if command is None:
        raise RuntimeError("未发现支持的系统包管理器，无法自动安装 Node/Clang。")
    if os.name != "nt" and os.geteuid() != 0:
        sudo = shutil.which("sudo")
        if sudo is None:
            raise RuntimeError("系统依赖缺失且当前非 root；请安装 Node.js/npm/Clang。")
        command = [sudo, "-n", *command]
    if not _run(command, environment=settings.environment):
        raise RuntimeError("系统 Node/Clang 自动安装失败。")


def _managed_venv() -> Path:
    """Identify the cached fallback environment for this Python ABI.

    The path is scoped to the configured dependency cache.
    """
    return load_bootstrap_settings().cache_root / "venvs" / sys.implementation.cache_tag


def using_managed_python() -> bool:
    """Identify whether this process already uses the fallback environment.

    Returns:
        True when the current interpreter prefix resolves to the managed environment.
    """
    return Path(sys.prefix).resolve() == _managed_venv().resolve()


def enter_skill_environment(*, create: bool = True) -> None:
    """Resume the same command in the managed Python environment.

    Args:
        create: Permit preparing a missing virtual environment during installation.

    Returns:
        A successful switch replaces this process. Missing or failed setup raises.
    """
    settings = load_bootstrap_settings()
    home = _managed_venv()
    scripts = home / ("Scripts" if os.name == "nt" else "bin")
    python = scripts / ("python.exe" if os.name == "nt" else "python")
    if not create and (not python.is_file() or not (home / "pyvenv.cfg").is_file()):
        raise RuntimeError("找不到已准备好的 RQG 专用 Python 环境")
    if create:
        with _bootstrap_single_flight(settings):
            if not python.is_file() or not (home / "pyvenv.cfg").is_file():
                _log(f"准备 RQG 专用 Python 环境 {home}")
                result = subprocess.run([sys.executable, "-m", "venv", str(home)])
                if result.returncode:
                    if settings.offline_only:
                        result.check_returncode()
                    subprocess.run(
                        [
                            find_uv(),
                            "venv",
                            "--no-config",
                            "--seed",
                            "--clear",
                            "--python",
                            sys.executable,
                            str(home),
                        ],
                        check=True,
                    )
    env = dict(os.environ, VIRTUAL_ENV=str(home))
    env["PATH"] = str(scripts) + os.pathsep + os.environ.get("PATH", "")
    _log(f"使用 RQG 专用 Python 环境 {python}")
    os.execve(python, [str(python), *sys.argv], env)


def select_python_environment(bundle: Path) -> None:
    """Prefer the current interpreter when its locked packages are usable.

    Args:
        bundle: RQG source or installed Skill containing the dependency lock.

    Returns:
        None when the current Python can be used. A required fallback re-executes the
        original entrypoint in the managed environment.
    """
    if using_managed_python():
        return
    from runtime.src.sdk_install import sdk_ready

    lock = _read_lock(bundle)
    sdk_version = lock["python_wheels"]["rqgtest"]["version"]
    if _python_ready(lock) and sdk_ready(sdk_version):
        return
    for name, expected in {**lock["python"], "rqgtest": sdk_version}.items():
        try:
            actual = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            continue
        if actual != expected:
            _log(f"当前 Python 环境中 {name} {actual} 与锁定版本 {expected} 冲突。")
            enter_skill_environment()
    if (sys.prefix == sys.base_prefix and pep668_managed()) or (
        importlib.util.find_spec("pip") is None and not find_uv(download=False)
    ):
        _log("当前 Python 无法直接安装锁定依赖。")
        enter_skill_environment()


def graph_source_identity(bundle: Path) -> str:
    """Identify the native inputs used by the source installer.

    Args:
        bundle: RQG source checkout containing Rust inputs and the overlay recipe.

    Returns:
        SHA-256 of the named build inputs and their contents.
    """
    graph = bundle / "runtime" / "rqggraph"
    inventory = bundle / "maintainer" / "development" / "BIFROST-OVERLAY.json"
    digest = hashlib.sha256()
    digest.update(b"rqg-graph-source-v1\0")
    names = ("Cargo.toml", "Cargo.lock", "rust-toolchain.toml")
    files = [graph / name for name in names]
    files.extend(sorted(file for file in (graph / "src").rglob("*") if file.is_file()))
    recipe = json.loads(inventory.read_bytes())
    files.extend(graph / "crates" / name for name in sorted(recipe["recipe"]))
    for file in [inventory, *files]:
        digest.update(file.relative_to(bundle).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(file.read_bytes()).digest())
    return digest.hexdigest()


def _graph_receipt_path(binary: Path) -> Path:
    """Return the receipt path adjacent to this native executable."""
    return binary.with_name(binary.name + ".rqg-source.json")


def _graph_hash(binary: Path) -> str:
    """Read the native executable and return its SHA-256 digest."""
    with binary.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _graph_stat(binary: Path) -> list[int]:
    """Capture device, inode, size and timestamps for receipt validation."""
    stat = binary.stat()
    return [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns]


def _graph_commit(bundle: Path) -> str | None:
    """Read the checkout HEAD, or return None when Git identity is unavailable."""
    if not (bundle / ".git").exists() or not shutil.which("git"):
        return None
    try:
        result = subprocess.run(
            ["git", "-C", str(bundle), "rev-parse", "--verify", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip()


def _record_graph_install(
    binary: Path, source: str, mode: str, commit: str | None
) -> None:
    """Publish the build's receipt after the native executable is ready."""
    receipt = _graph_receipt_path(binary)
    start = _graph_stat(binary)
    digest = _graph_hash(binary)
    if start != _graph_stat(binary):
        raise RuntimeError("Graph 在写入构建回执时发生变化")
    payload = dict(
        source=source, build_commit=commit, mode=mode, sha256=digest, stat=start
    )
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=binary.parent, delete=False
    ) as stream:
        staging = Path(stream.name)
        json.dump(payload, stream)
    try:
        staging.replace(receipt)
    finally:
        staging.unlink(missing_ok=True)


def _graph_supports_cli(candidate: str | Path) -> bool:
    """Check that the executable advertises the required native commands."""
    try:
        result = subprocess.run(
            [str(candidate), "--help"],
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return all(
        op in result.stdout + result.stderr
        for op in (
            "declarations",
            "references",
            "calls",
            "flow-state",
            "contract-evidence",
        )
    )


def existing_graph(
    binary: Path, source: str, *, verify_digest: bool = True, mode: str | None = None
) -> tuple[Path, dict] | None:
    """Select a reusable Graph executable using its installation receipt.

    Args:
        binary: Managed Graph path to check before looking on PATH.
        source: Expected SHA-256 of the native build inputs.
        verify_digest: Validate executable bytes and advertised commands at installation.
        mode: Require the requested build mode when provided.

    Returns:
        Executable path and its receipt, or None if no candidate matches.
    """
    candidates = [binary]
    for directory in os.get_exec_path():
        path = shutil.which(binary.name, path=directory)
        if path:
            candidates.append(Path(path).resolve())
    for candidate in dict.fromkeys(candidates):
        try:
            record = json.loads(_graph_receipt_path(candidate).read_bytes())
            if record["source"] != source or record["stat"] != _graph_stat(candidate):
                continue
            if mode is not None and record["mode"] != mode:
                continue
            if verify_digest and (
                record["sha256"] != _graph_hash(candidate)
                or not _graph_supports_cli(candidate)
            ):
                continue
            if isinstance(record["mode"], str):
                return candidate, record
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return None


def _managed_graph_binary() -> Path:
    """Locate the Graph executable under Cargo's current installation prefix."""
    filename = "rqg-graph.exe" if os.name == "nt" else "rqg-graph"
    prefix = (
        load_bootstrap_settings().cache_root / "graph"
        if sys.prefix == sys.base_prefix
        else Path(sys.prefix)
    )
    return prefix / "bin" / filename


def _copy_verified_graph(
    executable: Path, binary: Path, source: str, receipt: dict
) -> None:
    """Stage and verify a matching Graph before replacing the managed executable."""
    binary.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=binary.parent, delete=False) as stream:
        staging = Path(stream.name)
    try:
        shutil.copy2(executable, staging)
        if _graph_hash(staging) != receipt["sha256"]:
            raise RuntimeError("Graph 在复用过程中发生变化")
        staging.replace(binary)
    finally:
        staging.unlink(missing_ok=True)
    _record_graph_install(binary, source, receipt["mode"], receipt.get("build_commit"))


def ensure_graph(rebuild, *, build_type=None):
    """Serialize explicit installation and first-use builds in the same environment.

    Args:
        rebuild: 是否强制重建。
        build_type: 可选的 Cargo 构建模式。

    Returns:
        无返回值。准备工作在独占锁内完成。
    """
    with _bootstrap_single_flight(load_bootstrap_settings()):
        build_graph(rebuild, build_type=build_type)


def build_graph(rebuild, *, build_type=None):
    """在已持有安装锁的环境中验证并按需构建 Graph。

    Args:
        rebuild: 是否跳过已安装程序检查。
        build_type: 构建模式，省略时遵循安装默认值。

    Returns:
        无返回值。构建失败会中断安装。
    """
    binary = _managed_graph_binary()
    bundle = Path(__file__).resolve().parents[1]
    source = graph_source_identity(bundle)
    debug = build_type == "debug"
    environment = load_bootstrap_settings().environment
    release_lto = environment.get("CARGO_PROFILE_RELEASE_LTO")
    requested_mode = build_type or (f"{release_lto}-lto" if release_lto else None)
    if not rebuild:
        explicit = graph_cli_override() if requested_mode is None else None
        if explicit is not None:
            if not _graph_supports_cli(explicit):
                raise ValueError("RQG_GRAPH_CLI 无效，请修正或取消该覆盖后重新安装")
            _log(f"使用显式 Graph {explicit}")
            return
        existing = existing_graph(binary, source, mode=requested_mode)
        if existing is not None:
            executable, receipt = existing
            if executable != binary:
                _copy_verified_graph(executable, binary, source, receipt)
            _log(f"复用源码身份匹配的 Graph {binary}")
            return
    if load_bootstrap_settings().offline_only:
        raise RuntimeError("离线缓存没有与当前源码和构建模式匹配的 Graph")
    toolchain_file = bundle / "runtime/rqggraph/rust-toolchain.toml"
    channel = tomllib.loads(toolchain_file.read_text(encoding="utf-8"))["toolchain"][
        "channel"
    ]
    prepare_rust(channel, environment)
    prepare_linux_compiler(environment)
    if shutil.which("cargo", path=environment.get("PATH")) is None or not shutil.which(
        "git"
    ):
        raise RuntimeError("构建 Graph 需要可用的 Git 和 Cargo 工具链。")
    commit = _graph_commit(bundle)
    _log(f"编译 Graph，源码身份 {source}，Git 提交 {commit or '无 Git 元数据'}")
    with tempfile.TemporaryDirectory() as output:
        graph = Path(output) / "graph"
        subprocess.run(
            [
                sys.executable,
                str(Path(__file__).resolve().parent / "rqggraph/crates/restore.py"),
                str(graph),
            ],
            stdout=sys.stderr,
            check=True,
        )
        environment.setdefault("CARGO_TARGET_DIR", output)
        if not debug:
            environment["CARGO_PROFILE_RELEASE_LTO"] = (
                build_type.removesuffix("-lto") if build_type else release_lto or "fat"
            )
        subprocess.run(
            [
                "cargo",
                "install",
                "--locked",
                "--profile",
                "dev" if debug else "release",
                "--features",
                "flow",
                "--path",
                str(graph),
                "--root",
                str(binary.parent.parent),
                "--force",
            ],
            env=environment,
            stdout=sys.stderr,
            check=True,
            cwd=graph,
        )
    subprocess.run([str(binary), "--help"], check=True, stdout=subprocess.DEVNULL)
    mode = requested_mode or "fat-lto"
    _record_graph_install(binary, source, mode, commit)
    _log(f"RQG_GRAPH_CLI={binary}")


def prepare_graph_runtime() -> None:
    """Select an installed native runtime that matches the source or deployment.

    Returns:
        None after selecting the binary. Missing or stale builds require install.
    """
    if graph_cli_override() is not None:
        return
    bundle = Path(__file__).resolve().parents[1]
    binary = _managed_graph_binary()
    packaged = bundle / "runtime" / "bin" / binary.name
    if packaged.is_file():
        return
    source_tree = bundle / "runtime" / "rqggraph" / "crates" / "restore.py"
    if source_tree.is_file():
        expected = graph_source_identity(bundle)
    else:
        try:
            expected = (
                (bundle / "installed" / "GRAPH-SOURCE.sha256")
                .read_text(encoding="ascii")
                .strip()
            )
        except FileNotFoundError as error:
            raise RuntimeError(
                "部署目录缺少 Graph 来源记录，请用可信源码重新部署 RQG。"
            ) from error
    existing = existing_graph(binary, expected, verify_digest=False)
    if existing is not None:
        os.environ["RQG_GRAPH_CLI"] = str(existing[0])
        return
    raise RuntimeError("缺少与当前源码匹配的 Graph，请先运行 rqg install")


def use_installed_runtime(bundle: Path) -> None:
    """Verify and select existing runtime dependencies for a public command.

    Args:
        bundle: Current source checkout or installed Skill containing the lock.

    Returns:
        None when the locked dependencies are available. A missing dependency
        raises, and an existing managed interpreter may replace this process.
    """
    from runtime.src.sdk_install import sdk_ready

    lock = _read_lock(bundle)
    if not _python_ready(lock) or not sdk_ready(
        lock["python_wheels"]["rqgtest"]["version"]
    ):
        if using_managed_python():
            raise RuntimeError("当前 Python 的锁定依赖或 rqgtest 缺失")
        enter_skill_environment(create=False)
    if not _tree_sitter_grammar_cache_ready():
        raise RuntimeError("缺少已安装的 Tree-sitter 语法库")
    settings = load_bootstrap_settings()
    environment = settings.environment.copy()
    ensure_node(environment, download=False)
    os.environ["PATH"] = environment.get("PATH", os.defpath)
    node_modules = _existing_node_modules(
        lock, replace(settings, environment=environment)
    )
    if node_modules is None:
        raise RuntimeError("缺少已安装的锁定 Node parser 依赖")
    os.environ["RQG_NODE_MODULES"] = str(node_modules)


def prepare_runtime_dependencies(
    bundle: Path,
    settings: BootstrapSettings | None = None,
    prune_managed: bool = False,
    *,
    rqgtest_source: Path | None = None,
    no_build_isolation: bool = False,
) -> Path | None:
    """Install or verify locked runtime dependencies from normalized settings.

    Args:
        bundle: Current Skill/runtime bundle.
        settings: Optional already-normalized bootstrap settings.
        prune_managed: Keep only the active QG-managed Node dependency generation.
        rqgtest_source: Trusted SDK source explicitly selected by the installer.
        no_build_isolation: Build the SDK with the selected environment's dependencies.

    Returns:
        Usable node_modules root, or None when the lock has no Node payload.
    """
    bundle = bundle.resolve()
    _log(f"runtime bootstrap: {bundle}")
    resolved = load_bootstrap_settings() if settings is None else settings
    with _bootstrap_single_flight(resolved):
        _maybe_install_system(resolved)
        lock = _read_lock(bundle)
        _install_python(bundle, lock, resolved)
        _ensure_tree_sitter_grammars(resolved)
        from runtime.src.sdk_install import ensure_sdk, sdk_ready

        if rqgtest_source or not sdk_ready(lock["python_wheels"]["rqgtest"]["version"]):
            if resolved.offline_only:
                raise RuntimeError("离线运行前请先安装锁定版本的 rqgtest。")
            _log("正在从锁定源码构建并安装 rqgtest wheel。")
            try:
                ensure_sdk(bundle, rqgtest_source, no_build_isolation)
            except subprocess.CalledProcessError as error:
                raise PythonDependencyError("rqgtest 安装失败。") from error
            if not sdk_ready(lock["python_wheels"]["rqgtest"]["version"]):
                raise RuntimeError("rqgtest 安装后版本或协议不匹配。")
        environment = resolved.environment.copy()
        if resolved.offline_only:
            environment["RQG_OFFLINE_ONLY"] = "1"
        ensure_node(environment)
        os.environ["PATH"] = environment.get("PATH", os.defpath)
        resolved = replace(resolved, environment=environment)
        node_modules = _install_node(bundle, lock, resolved)
        if prune_managed:
            managed = None
            if node_modules is not None:
                candidate = node_modules.parent
                managed_root = (_cache_root(resolved) / "node").resolve()
                if candidate.parent.resolve() == managed_root:
                    managed = candidate
            _prune_managed_node_cache(managed, resolved)
    if settings is None and node_modules is not None:
        os.environ["RQG_NODE_MODULES"] = str(node_modules)
    return node_modules


def main() -> int:
    """Install or verify the locked runtime dependencies for one RQG bundle.

    Returns:
        Process exit code: ``0`` on success and ``2`` when dependency
        preparation fails with an actionable bootstrap error.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "bundle",
        nargs="?",
        default=str(Path(__file__).resolve().parents[1]),
        help="Skill 根目录；默认使用当前安装。",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="禁止联网；优先复用精确环境，否则只使用 canonical ZIP 内离线 wheel/node payload。",
    )
    parser.add_argument(
        "--install-system",
        action="store_true",
        help="显式允许通过系统包管理器安装 Node.js/npm/Clang。",
    )
    args = parser.parse_args()
    settings = load_bootstrap_settings(
        force_offline=args.offline, force_system_install=args.install_system
    )
    try:
        node_modules = prepare_runtime_dependencies(Path(args.bundle), settings)
    except (OSError, RuntimeError, ValueError) as error:
        _log(f"环境准备失败：{error}")
        return 2
    sys.stdout.write("Repository Quality Guard runtime dependencies: PASS\n")
    if node_modules is not None:
        sys.stdout.write(f"RQG_NODE_MODULES={node_modules}\n")
    return 0


if __name__ == "__main__":
    if str(Path(__file__).resolve().parents[1]) not in sys.path:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from runtime.src.process_lifecycle import install_parent_death_guard

    signal.signal(signal.SIGTERM, signal.default_int_handler)
    install_parent_death_guard()
    try:
        exit_code = main()
    except KeyboardInterrupt:
        _log("环境准备被终止；安装子进程树已请求清理。")
        exit_code = 143
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(int(exit_code))
