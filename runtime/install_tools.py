"""Discover host tools and provision missing Linux tools in user-owned paths."""

import hashlib
import importlib.util
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
import time
from urllib.request import urlopen

_NODE_VERSION = "22.24.0"
_UV_VERSION = "0.12.5"
_RUSTUP_VERSION = "1.28.2"
_LINUX_ASSETS = {
    "x86_64": {
        "node": "d97f6cf3dcda8aac8401ffc168b0e6b6debb387a10816752e40e4bc88de33fa2",
        "uv": "68a509da24b06b4223a1c0175fb5eb5bc79342b76cbeff0cfe51ac3f5b17b6b2",
        "rustup": "20a06e644b0d9bd2fbdbfd52d42540bdde820ea7df86e92e533c073da0cdd43c",
    },
    "aarch64": {
        "node": "2c80687029b236cb3db838be270e061391b6cee0bf32ac9aa303a3f15c405152",
        "uv": "9bf43b4d1a07665bf64d4c4e710930b382321a785e0eb10aac07f46471f86a31",
        "rustup": "e3853c5a252fca15252d07cb23a1bdd9377a8c6f3efa01531109281ae47f841c",
    },
}


def dependency_cache() -> Path:
    """Return the shared per-user dependency cache, even on older Python."""
    if explicit := os.getenv("RQG_DEPENDENCY_CACHE"):
        return Path(explicit).expanduser().resolve()
    if os.name == "nt" and (local := os.getenv("LOCALAPPDATA")):
        base = Path(local)
    else:
        xdg = os.getenv("XDG_CACHE_HOME")
        base = Path(xdg).expanduser() if xdg else Path.home() / ".cache"
    return base / "repository-quality-guard" / "dependencies"


def _probe(command, *, env=None):
    try:
        result = subprocess.run(
            command, env=env, capture_output=True, text=True, timeout=15, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def prepend_path(folder: Path, environment: dict[str, str]) -> None:
    """Make the selected host tool directory visible to subprocesses."""
    current = environment.get("PATH", os.defpath)
    if current.split(os.pathsep)[0] != str(folder):
        environment["PATH"] = str(folder) + os.pathsep + current


def _download(tool: str, url: str, destination: Path, *, offline: bool = False) -> None:
    if offline or os.getenv("RQG_OFFLINE_ONLY") == "1":
        raise RuntimeError(f"离线缓存缺少 {tool}，安装器未联网")
    if not sys.platform.startswith("linux") or platform.machine() not in _LINUX_ASSETS:
        raise RuntimeError(f"当前平台缺少 {tool}，没有 RQG 托管下载项")
    print(f"[RQG] 正在补齐 {tool}", file=sys.stderr, flush=True)
    for attempt in range(2):
        digest = hashlib.sha256()
        try:
            with urlopen(url, timeout=30) as response, destination.open("wb") as output:
                if not response.geturl().startswith("https://"):
                    raise RuntimeError(f"{tool} 下载重定向不使用 HTTPS")
                while chunk := response.read(1024 * 1024):
                    output.write(chunk)
                    digest.update(chunk)
                    if output.tell() > 128 * 1024 * 1024:
                        raise RuntimeError(f"{tool} 下载超过 128 MiB")
        except OSError as error:
            if attempt:
                raise RuntimeError(f"{tool} 下载失败：{url}：{error}") from error
            print(f"[RQG] {tool} 下载中断，正在重试。", file=sys.stderr)
            time.sleep(1)
        else:
            break
    if digest.hexdigest() != _LINUX_ASSETS[platform.machine()][tool]:
        raise RuntimeError(f"{tool} 下载 SHA256 不匹配：{url}")


def _unpack_tool(
    tool: str, url: str, destination: Path, *, offline: bool = False
) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as staging:
        directory = Path(staging)
        archive = directory / "download"
        _download(tool, url, archive, offline=offline)
        # The archive bytes already match the fixed upstream asset.
        with tarfile.open(archive) as source:
            top, *_ = source.getnames()
            source.extractall(directory, filter="data")
        try:
            (directory / top.split("/", 1)[0]).rename(destination)
        except OSError:
            if not destination.is_dir():
                raise


def find_uv(*, download: bool = True) -> str | None:
    """Reuse an installed uv or provision the verified Linux asset on demand."""
    target = f"{platform.machine()}-unknown-linux-gnu"
    managed = dependency_cache() / "tools" / f"uv-{_UV_VERSION}-{target}"
    for candidate in (
        shutil.which("uv"),
        Path.home() / ".local/bin/uv",
        managed / "uv",
    ):
        if candidate and _probe([candidate, "--version"]):
            return str(candidate)
    if not download:
        return None
    url = f"https://github.com/astral-sh/uv/releases/download/{_UV_VERSION}/uv-{target}.tar.gz"
    _unpack_tool("uv", url, managed)
    return str(managed / "uv")


def ensure_supported_python() -> None:
    """Re-execute this entrypoint with a supported Python when necessary."""
    if sys.version_info >= (3, 11):
        return
    for name in ("python3.12", "python3.13", "python3.11", "python3.14", "python"):
        candidate = shutil.which(name) or str(Path.home() / ".local/bin" / name)
        if (
            _probe(
                [candidate, "-c", "import sys; sys.exit(sys.version_info < (3, 11))"]
            )
            is not None
        ):
            os.execv(candidate, [candidate, *sys.argv])
    uv = find_uv()
    find = [
        uv,
        "python",
        "find",
        "--no-config",
        "--no-project",
        "--managed-python",
        "3.12",
    ]
    python = _probe(find)
    if not python:
        if os.getenv("RQG_OFFLINE_ONLY") == "1":
            raise RuntimeError("离线缓存没有支持的 Python 3.11+")
        subprocess.run(
            [uv, "python", "install", "--no-config", "--no-bin", "3.12"],
            check=True,
        )
        python = _probe(find)
    if not python:
        raise RuntimeError("uv 安装后未找到可用的 Python 3.12")
    os.execv(python, [python, *sys.argv])


def _linux_node(folder: Path, environment: dict[str, str]) -> bool:
    node = folder / "node"
    if not node.is_file():
        return False
    probe = 'process.exit(process.platform === "linux" && +process.versions.node.split(".")[0] >= 18 ? 0 : 1)'
    return _probe([node, "-e", probe], env=environment) is not None


def ensure_node(environment: dict[str, str], *, require_npm: bool = False) -> None:
    """Select native Node in Linux/WSL, and npm when locked modules need installing."""
    if not sys.platform.startswith("linux"):
        return
    path = environment.get("PATH", os.defpath)
    active = shutil.which("node", path=path)
    arch = {"x86_64": "x64", "aarch64": "arm64"}.get(platform.machine())
    artifact = f"node-v{_NODE_VERSION}-linux-{arch}"
    managed = dependency_cache() / "tools" / artifact
    nvm = Path(environment.get("NVM_DIR", Path.home() / ".nvm"))
    folders = [Path(active).parent] if active else []
    folders.append(managed / "bin")
    folders.extend(sorted(nvm.glob("versions/node/*/bin"), reverse=True))
    for folder in dict.fromkeys(folders):
        if not _linux_node(folder, environment):
            continue
        needs_path = active != str(folder / "node")
        if require_npm:
            npm = shutil.which("npm", path=str(folder) + os.pathsep + path)
            if not npm or Path(npm).resolve().is_relative_to("/mnt"):
                continue
            needs_path |= npm != shutil.which("npm", path=path)
        if needs_path:
            prepend_path(folder, environment)
        return
    url = f"https://nodejs.org/dist/v{_NODE_VERSION}/{artifact}.tar.xz"
    _unpack_tool(
        "node", url, managed, offline=environment.get("RQG_OFFLINE_ONLY") == "1"
    )
    prepend_path(managed / "bin", environment)


def prepare_rust(channel: str, environment: dict[str, str]) -> None:
    """Reuse or install the pinned Linux Cargo toolchain before a real Graph build."""
    if not sys.platform.startswith("linux"):
        return
    path = environment.get("PATH", os.defpath)
    cargo = shutil.which("cargo", path=path)
    version = _probe([cargo, "--version"], env=environment) if cargo else None
    if version and version.split()[:2] == ["cargo", channel]:
        return
    cargo_home = Path(environment.get("CARGO_HOME", Path.home() / ".cargo"))
    rustup = shutil.which("rustup", path=path) or cargo_home / "bin/rustup"
    if not _probe([rustup, "--version"], env=environment):
        target = f"{platform.machine()}-unknown-linux-gnu"
        host = "https://static.rust-lang.org/rustup/archive"
        with tempfile.TemporaryDirectory() as staging:
            setup = Path(staging) / "rustup-init"
            _download("rustup", f"{host}/{_RUSTUP_VERSION}/{target}/rustup-init", setup)
            setup.chmod(0o700)
            subprocess.run(
                [
                    setup,
                    "-y",
                    "--profile",
                    "minimal",
                    "--no-modify-path",
                    "--default-toolchain",
                    "none",
                ],
                env=environment,
                check=True,
            )
        rustup = cargo_home / "bin/rustup"
    lookup = [rustup, "which", "--toolchain", channel, "cargo"]
    if not (selected := _probe(lookup, env=environment)):
        if os.getenv("RQG_OFFLINE_ONLY") == "1":
            raise RuntimeError(f"离线缓存缺少 Rust {channel}")
        subprocess.run(
            [rustup, "toolchain", "install", channel, "--profile", "minimal"],
            env=environment,
            check=True,
        )
        selected = _probe(lookup, env=environment)
    if not selected:
        raise RuntimeError(f"无法定位 Rust {channel} 的 Cargo")
    prepend_path(Path(selected).parent, environment)


def prepare_linux_compiler(environment: dict[str, str]) -> None:
    """Fill missing Debian/Ubuntu build commands when package management permits it."""
    if not sys.platform.startswith("linux"):
        return
    path = environment.get("PATH", os.defpath)
    packages = {
        package
        for command, package in (
            ("cc", "build-essential"),
            ("c++", "build-essential"),
            ("pkg-config", "pkg-config"),
        )
        if not shutil.which(command, path=path)
    }
    if not packages:
        return
    apt = shutil.which("apt-get", path=path)
    sudo = shutil.which("sudo", path=path)
    if apt and os.getenv("RQG_OFFLINE_ONLY") != "1" and (os.geteuid() == 0 or sudo):
        admin = [sudo, "-n"] if os.geteuid() else []
        subprocess.run([*admin, apt, "update"], env=environment, check=True)
        subprocess.run(
            [*admin, apt, "install", "-y", *sorted(packages)],
            env=environment,
            check=True,
        )
    else:
        raise RuntimeError(f"无法自动补齐系统编译依赖：{', '.join(sorted(packages))}")


def python_install_scope() -> list[str]:
    """Use the current venv or the current interpreter's user package directory."""
    return ["--user"] if sys.prefix == sys.base_prefix else []


def pep668_managed() -> bool:
    """Detect interpreters whose global package policy requires isolation."""
    return (Path(sysconfig.get_path("stdlib")) / "EXTERNALLY-MANAGED").is_file()


def python_package_installer() -> tuple[list[str], dict[str, str]]:
    """Use pip when installed, otherwise target this interpreter with the existing uv."""
    env = dict(os.environ)
    if importlib.util.find_spec("pip") is not None:
        return [sys.executable, "-m", "pip", "install", *python_install_scope()], env
    uv = find_uv(download=False)
    if uv:
        if env.get("RQG_OFFLINE_ONLY") == "1":
            env["UV_OFFLINE"] = "1"
        return [uv, "pip", "install", "--python", sys.executable], env
    raise RuntimeError("当前 Python 没有可用的 pip 或 uv")
