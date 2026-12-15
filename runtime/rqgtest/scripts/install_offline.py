"""Install verified native rqgtest artifacts into an explicitly selected project.

The bootstrap uses Python for manifest verification; installed Node SDKs do not
require Python at runtime. Package managers run offline with lifecycle scripts
disabled. Unsupported backends fail before changing the consumer project.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tomllib
import tempfile
import zipfile
from email.parser import Parser

from offline_bundle import digest, verify

SUPPORTED = frozenset(("python", "c", "cpp", "java", "js", "ts", "go", "rust"))
NATIVE_CONFIG = "lib/cmake/rqgtest/"
NATIVE_REQUIRED = frozenset((
    "include/rqgtest/testcase.h", "include/rqgtest/testcase.hpp",
    NATIVE_CONFIG + "rqgtestConfig.cmake",
    NATIVE_CONFIG + "rqgtestConfigVersion.cmake",
    NATIVE_CONFIG + "rqgtestTargets.cmake",
    NATIVE_CONFIG + "rqgtestAddCase.cmake",
))


def artifact_entries(manifest: dict, selected: tuple[str, ...]) -> dict[str, Path]:
    """Find one checked native package per selected language."""
    by_language = {item["language"]: item["path"] for item in manifest["artifacts"]}
    return {language: Path(by_language[language]) for language in selected}


def inspect_wheel(path: Path, version: str) -> None:
    """Require the actual rqgtest wheel identity and release-wide version."""
    if path.suffix != ".whl":
        raise ValueError("Python artifact must be a wheel")
    with zipfile.ZipFile(path) as package:
        metas = [name for name in package.namelist() if re.fullmatch(r"[^/]+\.dist-info/METADATA", name)]
        if len(metas) != 1:
            raise ValueError("Python wheel metadata missing or ambiguous")
        meta = Parser().parsestr(package.read(metas[0]).decode("utf-8"))
    if meta.get("Name", "").lower().replace("_", "-") != "rqgtest":
        raise ValueError("Python wheel distribution is not rqgtest")
    if meta.get("Version") != version.replace("-dev.", ".dev").replace("-rc.", "rc"):
        raise ValueError("Python wheel version does not match bundle")


def inspect_node(path: Path, version: str, languages: tuple[str, ...]) -> None:
    """Require native npm package contents without executing its lifecycle hooks."""
    if not path.name.endswith(".tgz"):
        raise ValueError("Node artifact must be an npm .tgz")
    with tarfile.open(path, "r:gz") as package:
        entry = package.getmember("package/package.json")
        if not entry.isfile():
            raise ValueError("npm package.json is not a regular file")
        stream = package.extractfile(entry)
        if stream is None:
            raise ValueError("npm package metadata not readable")
        metadata = json.load(stream)
        names = set(package.getnames())
    if metadata.get("name") != "@rqgtest/node" or metadata.get("version") != version:
        raise ValueError("Node package identity/version does not match bundle")
    if "package/dist/index.js" not in names:
        raise ValueError("Node artifact lacks executable SDK distribution")
    if "ts" in languages and "package/dist/index.d.ts" not in names:
        raise ValueError("TypeScript artifact lacks public declarations")


def inspect_native(path: Path, version: str) -> None:
    """Check a relocatable CMake install tree before any user path is written."""
    if path.suffix != ".zip":
        raise ValueError("C/C++ artifact must be a CMake install-tree .zip")
    with zipfile.ZipFile(path) as archive:
        names: set[str] = set()
        for item in archive.infolist():
            name = item.filename
            parts = name.rstrip("/").split("/")
            mode = (item.external_attr >> 16) & 0o170000
            if (not name or name.startswith("/") or "\\" in name
                    or any(part in ("", ".", "..") for part in parts)
                    or parts[0] not in ("include", "lib")
                    or mode == 0o120000):
                raise ValueError(f"unsafe CMake package entry: {name!r}")
            if name in names:
                raise ValueError(f"duplicate CMake package entry: {name!r}")
            names.add(name)
        if not NATIVE_REQUIRED <= names:
            raise ValueError("CMake package missing required public headers or config")
        version_text = archive.read(NATIVE_CONFIG + "rqgtestConfigVersion.cmake").decode("utf-8")
        if not re.search(r'^set\(PACKAGE_VERSION "' + re.escape(version.split("-")[0]) + r'"\)',
                         version_text, re.MULTILINE):
            raise ValueError("CMake package version does not match bundle")
        config_text = archive.read(NATIVE_CONFIG + "rqgtestConfig.cmake").decode("utf-8")
        if f'set(RQGTEST_SDK_VERSION "{version}")' not in config_text:
            raise ValueError("CMake SDK prerelease identity does not match bundle")


def inspect_java(path: Path, version: str) -> None:
    """Validate Java core JAR identity and required executable Case classes."""
    if path.suffix != ".jar":
        raise ValueError("Java core artifact must be a JAR")
    with zipfile.ZipFile(path) as archive:
        files = set(archive.namelist())
        if len(files) != len(archive.namelist()):
            raise ValueError("Java JAR contains ambiguous duplicate entries")
        required = {
            "META-INF/MANIFEST.MF", "dev/rqgtest/TestCase.class",
            "dev/rqgtest/StatefulTestCase.class", "dev/rqgtest/TestUnit.class",
            "dev/rqgtest/processor/CaseProcessor.class",
            "META-INF/services/javax.annotation.processing.Processor",
        }
        if not required <= files:
            raise ValueError("Java JAR lacks required core Case/processor classes")
        manifest = archive.read("META-INF/MANIFEST.MF").decode("utf-8")
        if f"Implementation-Title: rqgtest-java\r\n" not in manifest:
            raise ValueError("Java JAR distribution identity is not rqgtest-java")
        if f"Implementation-Version: {version}\r\n" not in manifest:
            raise ValueError("Java JAR version does not match bundle")



def inspect_go_source(path: Path) -> dict[str, str]:
    """Validate a portable, dependency-free Go source module archive."""
    if path.suffix != ".zip":
        raise ValueError("Go source artifact must be a ZIP")
    with zipfile.ZipFile(path) as archive:
        names: set[str] = set()
        checksums: dict[str, str] = {}
        for entry in archive.infolist():
            name = entry.filename
            mode = (entry.external_attr >> 16) & 0o170000
            if (not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*\.go|go\.mod", name)
                    or name in names or entry.is_dir() or mode == 0o120000):
                raise ValueError(f"invalid Go source archive entry: {name!r}")
            names.add(name)
            checksums[name] = hashlib.sha256(archive.read(name)).hexdigest()
        required = {"go.mod", "case.go", "runner.go", "stateful.go", "result_v1.go", "testing_adapter.go"}
        if not required <= names or any(name.endswith("_test.go") for name in names):
            raise ValueError("Go source archive lacks public SDK or contains self-tests")
        if archive.read("go.mod").decode("utf-8") != "module rqgtest\n\ngo 1.22\n":
            raise ValueError("unexpected Go module identity or version")
    return checksums


def inspect_rust_crate(path: Path, version: str) -> dict[str, str]:
    """Validate a Cargo source crate, including its actual Cargo.toml identity."""
    if path.suffix != ".crate":
        raise ValueError("Rust artifact must be a Cargo .crate")
    root = f"rqgtest-{version}/"
    checksums: dict[str, str] = {}
    with tarfile.open(path, "r:gz") as archive:
        for member in archive.getmembers():
            if not member.isfile() or not member.name.startswith(root):
                raise ValueError(f"invalid Rust crate member: {member.name!r}")
            name = member.name[len(root):]
            parts = name.split("/")
            if (not name or any(part in ("", ".", "..") for part in parts)
                    or name in checksums):
                raise ValueError(f"unsafe or duplicate Rust crate member: {name!r}")
            stream = archive.extractfile(member)
            if stream is None:
                raise ValueError(f"unreadable Rust crate member: {name!r}")
            checksums[name] = hashlib.sha256(stream.read()).hexdigest()
        required = {"Cargo.toml", "src/lib.rs", "src/result_v1.rs", "LICENSE"}
        if not required <= set(checksums):
            raise ValueError("Rust crate lacks public sources or Cargo manifest")
        if any(name.startswith(("tests/", "target/", "fixtures/")) for name in checksums):
            raise ValueError("Rust SDK crate must not include self-tests or build cache")
        manifest_file = archive.extractfile(root + "Cargo.toml")
        if manifest_file is None:
            raise ValueError("Rust Cargo manifest missing")
        package = tomllib.loads(manifest_file.read().decode("utf-8")).get("package")
        if not isinstance(package, dict) or package.get("name") != "rqgtest" or package.get("version") != version:
            raise ValueError("Rust Cargo package identity/version does not match bundle")
    return checksums


def install_rust_source(project: Path, bundle: Path, artifact: Path, version: str,
                        sha256: str, checksums: dict[str, str]) -> None:
    """Install Cargo-native crate source for an explicit path dependency."""
    target = project / ".rqgtest" / "rust"
    if target.is_symlink() or target.parent.is_symlink():
        raise ValueError("refusing symlinked Rust installation path")
    identity = {"version": version, "sha256": sha256, "files": checksums}
    marker = target / ".rqgtest-package.json"
    if target.exists():
        if (not target.is_dir() or not marker.is_file()
                or json.loads(marker.read_text(encoding="utf-8")) != identity):
            raise ValueError("existing Rust installation differs; refusing to overwrite user files")
        for name, expected in checksums.items():
            source = target / name
            if (not source.is_file() or source.is_symlink()
                    or hashlib.sha256(source.read_bytes()).hexdigest() != expected):
                raise ValueError(f"installed Rust source was modified: {name}")
        print("installed: rust (existing verified Cargo source)")
        return
    target.parent.mkdir(exist_ok=True)
    root = f"rqgtest-{version}/"
    with tempfile.TemporaryDirectory(prefix="rust-install-", dir=target.parent) as temporary:
        stage = Path(temporary) / "rust"
        stage.mkdir()
        with tarfile.open(bundle / artifact, "r:gz") as archive:
            for name in sorted(checksums):
                stream = archive.extractfile(root + name)
                if stream is None:
                    raise ValueError(f"unreadable Rust crate member: {name!r}")
                destination = stage / name
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(stream.read())
        (stage / ".rqgtest-package.json").write_text(json.dumps(identity) + "\n", encoding="utf-8")
        stage.rename(target)
    print(f"installed: rust (Cargo source {target})")


def install_go_source(project: Path, bundle: Path, artifact: Path, version: str,
                      sha256: str, checksums: dict[str, str]) -> None:
    """Stage Go source for an explicit local go.mod replace without editing project dependencies."""
    target = project / ".rqgtest" / "go"
    if target.is_symlink() or target.parent.is_symlink():
        raise ValueError("refusing symlinked Go installation path")
    identity = {"version": version, "sha256": sha256, "files": checksums}
    marker = target / ".rqgtest-package.json"
    if target.exists():
        if (not target.is_dir() or not marker.is_file()
                or json.loads(marker.read_text(encoding="utf-8")) != identity):
            raise ValueError("existing Go installation differs; refusing to overwrite user files")
        for name, expected in checksums.items():
            source = target / name
            if not source.is_file() or source.is_symlink() or hashlib.sha256(source.read_bytes()).hexdigest() != expected:
                raise ValueError(f"installed Go source was modified: {name}")
        print("installed: go (existing verified source)")
        return
    target.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="go-install-", dir=target.parent) as temporary:
        stage = Path(temporary) / "go"
        stage.mkdir()
        with zipfile.ZipFile(bundle / artifact) as archive:
            for name in sorted(checksums):
                (stage / name).write_bytes(archive.read(name))
        (stage / ".rqgtest-package.json").write_text(json.dumps(identity) + "\n", encoding="utf-8")
        stage.rename(target)
    print(f"installed: go (source module {target}; add a local go.mod replace to consume)")

def install_java(project: Path, bundle: Path, artifact: Path, version: str, sha256: str) -> None:
    """Install a JDK-only core JAR without changing Maven or Gradle project files."""
    target = project / ".rqgtest" / "java"
    if target.is_symlink() or target.parent.is_symlink():
        raise ValueError("refusing symlinked Java installation path")
    filename = f"rqgtest-java-{version}.jar"
    destination = target / filename
    marker = target / ".rqgtest-package.json"
    identity = {"version": version, "sha256": sha256}
    if target.exists():
        if (not target.is_dir() or not destination.is_file() or not marker.is_file()
                or json.loads(marker.read_text()) != identity):
            raise ValueError("existing Java installation differs; refusing to overwrite user files")
        if digest(destination) != sha256:
            raise ValueError("existing Java JAR has been modified")
        print("installed: java (existing verified JAR)")
        return
    target.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="java-install-", dir=target.parent) as temp:
        stage = Path(temp) / "java"
        stage.mkdir()
        shutil.copyfile(bundle / artifact, stage / filename)
        (stage / ".rqgtest-package.json").write_text(json.dumps(identity) + "\n", encoding="utf-8")
        stage.rename(target)
    print(f"installed: java (core JAR {destination})")


def install_native(project: Path, bundle: Path, artifact: Path, version: str, sha256: str) -> None:
    """Atomically install verified headers/config to a project-local CMake prefix."""
    destination = project / ".rqgtest" / "native"
    if destination.is_symlink() or destination.parent.is_symlink():
        raise ValueError("refusing symlinked native installation path")
    identity = {"version": version, "sha256": sha256}
    marker = destination / ".rqgtest-package.json"
    if destination.exists():
        if not destination.is_dir() or not marker.is_file() or json.loads(marker.read_text()) != identity:
            raise ValueError("existing native installation differs; refusing to overwrite user files")
        with zipfile.ZipFile(bundle / artifact) as archive:
            for name in archive.namelist():
                installed = destination / name
                if (not installed.is_file() or installed.is_symlink()
                        or hashlib.sha256(installed.read_bytes()).digest()
                        != hashlib.sha256(archive.read(name)).digest()):
                    raise ValueError(f"installed C/C++ SDK file was modified: {name}")
        print("installed: c,cpp (existing verified CMake prefix)")
        return
    destination.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="native-install-", dir=destination.parent) as temp:
        stage = Path(temp) / "prefix"
        stage.mkdir()
        with zipfile.ZipFile(bundle / artifact) as archive:
            archive.extractall(stage)
        (stage / ".rqgtest-package.json").write_text(json.dumps(identity) + "\n", encoding="utf-8")
        stage.rename(destination)
    print(f"installed: c,cpp (CMake prefix {destination})")


def run(args: list[str], cwd: Path, env: dict[str, str] | None = None) -> None:
    """Execute one native package manager with its original failure preserved."""
    subprocess.run(args, cwd=cwd, check=True, env=env)


def install(project: Path, bundle: Path, languages: tuple[str, ...]) -> None:
    """Preflight all selected artifacts and then install via native managers."""
    if not languages or any(lang not in SUPPORTED for lang in languages):
        raise ValueError("offline native installer currently supports python,c,cpp,java,js,ts,go,rust only; no changes made")
    if not project.is_dir() or not bundle.is_dir():
        raise ValueError("project and offline bundle directories must exist")
    if any(lang in languages for lang in ("js", "ts")) and not (project / "package.json").is_file():
        raise ValueError("Node installation requires project/package.json; select its package root")
    manifest = verify(bundle, languages)
    artifacts = artifact_entries(manifest, languages)
    if "python" in languages:
        inspect_wheel(bundle / artifacts["python"], manifest["sdk_version"])
        if shutil.which("python3") is None:
            raise ValueError("Python 3 toolchain missing")
    node_langs = tuple(lang for lang in languages if lang in ("js", "ts"))
    if node_langs:
        node_packages = {artifacts[lang] for lang in node_langs}
        if len(node_packages) != 1:
            raise ValueError("JS and TS must use one identical native npm package")
        node_package = next(iter(node_packages))
        inspect_node(bundle / node_package, manifest["sdk_version"], node_langs)
        package_config = json.loads((project / "package.json").read_text(encoding="utf-8"))
        manager = package_config.get("packageManager", "")
        if manager and not manager.startswith(("npm@", "pnpm@")):
            raise ValueError(f"unsupported Node package manager: {manager}")
        if any((project / lock).exists() for lock in ("yarn.lock", "bun.lock", "bun.lockb")):
            raise ValueError("unsupported existing Node lockfile; refusing to create an npm/pnpm lockfile")
        use_pnpm = manager.startswith("pnpm@") or (project / "pnpm-lock.yaml").is_file()
        executable = "pnpm" if use_pnpm else "npm"
        if shutil.which(executable) is None:
            raise ValueError(f"missing native installer: {executable}")
    native_langs = tuple(lang for lang in languages if lang in ("c", "cpp"))
    if native_langs:
        native_packages = {artifacts[lang] for lang in native_langs}
        if len(native_packages) != 1:
            raise ValueError("C and C++ must use one identical CMake package")
        native_path = next(iter(native_packages))
        inspect_native(bundle / native_path, manifest["sdk_version"])
    if "java" in languages:
        inspect_java(bundle / artifacts["java"], manifest["sdk_version"])
    go_checksums = inspect_go_source(bundle / artifacts["go"]) if "go" in languages else None
    rust_checksums = inspect_rust_crate(bundle / artifacts["rust"], manifest["sdk_version"]) if "rust" in languages else None
    # All release identities/toolchains are verified before the first write.
    if "python" in languages:
        venv = project / ".venv"
        if venv.is_symlink():
            raise ValueError("refusing to install into a symlinked .venv")
        if not venv.exists():
            run(["python3", "-m", "venv", str(venv)], project)
        py = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        if not py.is_file():
            raise ValueError("existing .venv has no Python interpreter")
        run([str(py), "-m", "pip", "install", "--no-index", "--no-deps", "--disable-pip-version-check",
             str((bundle / artifacts["python"]).resolve())], project)
        print("installed: python (project .venv)")
    if node_langs:
        package_file = str((bundle / node_package).resolve())
        env = dict(os.environ, npm_config_offline="true", npm_config_ignore_scripts="true")
        if use_pnpm:
            run(["pnpm", "add", "--offline", "--ignore-scripts", "--save-dev", package_file], project, env)
        else:
            run(["npm", "install", "--offline", "--ignore-scripts", "--no-audit", "--no-fund",
                 "--save-dev", package_file], project, env)
        print("installed: " + ",".join(node_langs) + " (native Node package)")
    if native_langs:
        native_entry = next(item for item in manifest["artifacts"] if item["language"] == native_langs[0])
        install_native(project, bundle, native_path, manifest["sdk_version"], native_entry["sha256"])
    if "java" in languages:
        java_entry = next(item for item in manifest["artifacts"] if item["language"] == "java")
        install_java(project, bundle, artifacts["java"], manifest["sdk_version"], java_entry["sha256"])
    if "go" in languages:
        go_entry = next(item for item in manifest["artifacts"] if item["language"] == "go")
        install_go_source(project, bundle, artifacts["go"], manifest["sdk_version"],
                          go_entry["sha256"], go_checksums)
    if "rust" in languages:
        rust_entry = next(item for item in manifest["artifacts"] if item["language"] == "rust")
        install_rust_source(project, bundle, artifacts["rust"], manifest["sdk_version"],
                            rust_entry["sha256"], rust_checksums)


def main() -> int:
    """Run strict offline installation and propagate native package manager failures."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--bundle", required=True, type=Path)
    parser.add_argument("--language", required=True)
    args = parser.parse_args()
    languages = tuple(dict.fromkeys(args.language.split(",")))
    try:
        install(args.project.resolve(), args.bundle.resolve(), languages)
    except (ValueError, OSError, KeyError, json.JSONDecodeError, zipfile.BadZipFile, tarfile.TarError) as exc:
        print(f"rqgtest offline install refused: {exc}", file=sys.stderr)
        return 3
    except subprocess.CalledProcessError as exc:
        print(f"rqgtest native package installer failed (exit {exc.returncode}): {exc.cmd}", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
