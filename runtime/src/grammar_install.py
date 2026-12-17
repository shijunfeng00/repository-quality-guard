"""直接消费 tree-sitter-language-pack 发布清单，不在仓库保存语法动态库。"""

from pathlib import Path
import hashlib
import importlib.metadata
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

# https://github.com/xberg-io/tree-sitter-language-pack/releases/download/v1.14.3/parsers.json
VERSION = "1.14.3"
PLATFORMS = {
    "linux-aarch64": (
        "0ec614cb4dac12551cd7be4273b6c561a342face69b50e1b486db0baf7260ea2",
        21946290,
    ),
    "linux-x86_64": (
        "935c0990f08cde9f41ff5519de5129b6b73acebcc80a6db647a1aadf5ca19a77",
        22314511,
    ),
    "macos-arm64": (
        "7097f715d07688e6c12740908c712e67d5672aeb05971dec3b65d19cf7080159",
        25237643,
    ),
    "macos-x86_64": (
        "0d5d37bff73b145b33ab6cbb4fa0bf88a324bcb80c77bd3fb72b9f7366f9d059",
        21784647,
    ),
    "windows-aarch64": (
        "18d0215e88cfaa43b433f9b8bd778dd26f416353010faa75f761dfc905c9714d",
        20894893,
    ),
    "windows-x86_64": (
        "03e64093297c3bde2139704af580fc80e34eac1bb08b98f737a325a6f6ee6766",
        21274505,
    ),
}


def _platform():
    """选择上游发布平台名。"""
    system = {"darwin": "macos", "linux": "linux", "win32": "windows"}[sys.platform]
    cpu = platform.machine().lower()
    if cpu in ("arm64", "aarch64"):
        cpu = "arm64" if system == "macos" else "aarch64"
    elif cpu == "amd64":
        cpu = "x86_64"
    return f"{system}-{cpu}"


def _unpack(archive, stage, names):
    """流式读取已核验的压缩包，仅写出请求的普通文件。"""
    if sys.version_info >= (3, 14):
        from compression import zstd

        stream = zstd.open(archive, "rb")
    else:
        tools = stage / "tools"
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "install",
                "--no-deps",
                "--disable-pip-version-check",
                "--only-binary=:all:",
                "--target",
                str(tools),
                "zstandard==0.25.0",
            ],
            check=True,
        )
        sys.path.insert(0, str(tools))
        import zstandard

        stream = zstandard.open(archive, "rb")
    pending = set(names)
    with stream, tarfile.open(fileobj=stream, mode="r|") as bundle:
        for entry in bundle:
            name = entry.name.removeprefix("./")
            if name not in pending or not entry.isfile():
                continue
            with bundle.extractfile(entry) as src, (stage / name).open("wb") as dst:
                shutil.copyfileobj(src, dst)
            pending.remove(name)
            if not pending:
                return
    raise RuntimeError(f"发布包缺少语法库 {sorted(pending)}")


def main(languages):
    """在安装阶段下载指定平台的发布包，校验长度、版本、摘要。
    Args:
        languages: 需要安装的语言名称集合。

    Returns:
        成功时返回进程状态码；下载或校验失败时报告错误。
    """
    from tree_sitter_language_pack import cache_dir

    if importlib.metadata.version("tree-sitter-language-pack") != VERSION:
        raise RuntimeError("语法库版本与发布清单不符")
    host = _platform()
    digest, size = PLATFORMS[host]
    suffix = {"darwin": ".dylib", "linux": ".so", "win32": ".dll"}[sys.platform]
    if not languages or not all(lang.isidentifier() for lang in languages):
        raise ValueError("请指定有效的语法库名")
    names = [f"libtree_sitter_{lang}{suffix}" for lang in languages]
    cache = Path(cache_dir())
    cache.mkdir(parents=True, exist_ok=True)
    url = f"https://github.com/xberg-io/tree-sitter-language-pack/releases/download/v{VERSION}/parsers-{host}.tar.zst"
    with tempfile.TemporaryDirectory(dir=cache.parent) as tmp:
        stage = Path(tmp)
        with urllib.request.urlopen(url, timeout=75) as response:
            payload = response.read(size + 1)
        if len(payload) != size or hashlib.sha256(payload).hexdigest() != digest:
            raise RuntimeError("语法库发布包长度或 SHA256 不匹配")
        archive = stage / "grammars.tar.zst"
        archive.write_bytes(payload)
        _unpack(archive, stage, names)
        for name in names:
            os.replace(stage / name, cache / name)
        print(f"Tree-sitter {host} {digest} {len(names)} grammars installed")


if __name__ == "__main__":
    main(sys.argv[1:])
