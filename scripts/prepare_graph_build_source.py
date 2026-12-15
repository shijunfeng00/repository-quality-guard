#!/usr/bin/env python3
"""在完整源码摘要校验后，为相同字节复用原 Cargo 源码副本的时间戳。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys


def prepare_build_source(
    source: Path, cache_source: Path, manifest: Path, *, apply: bool = False,
) -> dict[str, object]:
    """先核验全部输入，再选择性恢复 staging 的 mtime；不写原缓存副本。"""
    source, cache_source = source.resolve(), cache_source.resolve()
    if (
        not source.is_dir() or not cache_source.is_dir()
        or source.is_relative_to(cache_source) or cache_source.is_relative_to(source)
    ):
        raise ValueError("source and cache-source must be separate existing directories")
    manifest_bytes = manifest.read_bytes()
    entries: dict[str, str] = {}
    for line in manifest_bytes.decode("utf-8").splitlines():
        matched = re.fullmatch(r"([0-9a-f]{64}) [ *](.+)", line)
        if matched is None:
            raise ValueError("invalid SHA256 manifest line")
        expected, relative = matched.groups()
        relative = relative.removeprefix("./")
        parts = PurePosixPath(relative)
        if parts.is_absolute() or ".." in parts.parts or ".git" in parts.parts or relative in entries:
            raise ValueError(f"unsafe or duplicate manifest path: {relative}")
        path = source / relative
        if (
            not path.is_file() or path.is_symlink()
            or not path.resolve().is_relative_to(source)
            or hashlib.sha256(path.read_bytes()).hexdigest() != expected
        ):
            raise ValueError(f"source SHA256 mismatch or invalid file: {relative}")
        entries[relative] = expected
    required = {
        "runtime/rqggraph/Cargo.toml", "runtime/rqggraph/Cargo.lock",
        "runtime/rqggraph/crates/workspace-hack/build.rs",
    }
    if not required <= entries.keys():
        raise ValueError("source manifest lacks the Cargo and workspace-hack build inputs")

    records: list[dict[str, object]] = []
    changes: list[tuple[Path, int, int, int]] = []
    for relative, expected in sorted(entries.items()):
        if not relative.startswith("runtime/rqggraph/"):
            continue
        path, cached = source / relative, cache_source / relative
        stamp = path.stat()
        record: dict[str, object] = {
            "path": relative, "sha256": expected,
            "source_mtime_ns": stamp.st_mtime_ns,
        }
        if not cached.exists():
            record["action"] = "cache_missing"
        else:
            if (
                not cached.is_file() or cached.is_symlink()
                or not cached.resolve().is_relative_to(cache_source)
                or path.samefile(cached)
            ):
                raise ValueError(f"cache input is unsafe or shares the source inode: {relative}")
            cache_stamp = cached.stat()
            record["cache_mtime_ns"] = cache_stamp.st_mtime_ns
            if hashlib.sha256(cached.read_bytes()).hexdigest() != expected:
                record["action"] = "content_changed"
            elif stamp.st_mtime_ns == cache_stamp.st_mtime_ns:
                record["action"] = "already_matches"
            else:
                record["action"] = "reuse_mtime"
                changes.append((path, stamp.st_atime_ns, stamp.st_mtime_ns, cache_stamp.st_mtime_ns))
        records.append(record)

    if apply:
        # 所有输入先校验完，清单中靠后的错误不能导致前面文件已被修改。
        for record in records:
            relative = str(record["path"])
            path = source / relative
            if (
                path.stat().st_mtime_ns != record["source_mtime_ns"]
                or hashlib.sha256(path.read_bytes()).hexdigest() != record["sha256"]
            ):
                raise ValueError(f"source changed while preparing: {relative}")
            if record["action"] in {"reuse_mtime", "already_matches"}:
                cached = cache_source / relative
                if (
                    cached.stat().st_mtime_ns != record["cache_mtime_ns"]
                    or hashlib.sha256(cached.read_bytes()).hexdigest() != record["sha256"]
                ):
                    raise ValueError(f"cache source changed while preparing: {relative}")
        applied: list[tuple[Path, int, int, int]] = []
        try:
            for change in changes:
                path, atime, original_mtime, cached_mtime = change
                os.utime(path, ns=(atime, cached_mtime))
                applied.append(change)
        except (OSError, KeyboardInterrupt):
            for path, atime, original_mtime, _ in reversed(applied):
                os.utime(path, ns=(atime, original_mtime))
            raise
    return {
        "schema": "rqg-build-source-preparation-v1",
        "mode": "applied" if apply else "dry-run",
        "source": str(source), "cache_source": str(cache_source),
        "cargo_manifest_path": str(cache_source / "runtime/rqggraph/Cargo.toml"),
        "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "verified_files": len(entries), "mtime_reuse_files": len(changes),
        "files": records,
    }


def main(argv: list[str] | None = None) -> int:
    """默认输出不修改文件的计划；显式 --apply 才应用同字节时间戳。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--cache-source", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--dry-run", action="store_true")
    action.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = prepare_build_source(args.source, args.cache_source, args.manifest, apply=args.apply)
    except (OSError, ValueError) as error:
        print(f"BUILD-SOURCE: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
