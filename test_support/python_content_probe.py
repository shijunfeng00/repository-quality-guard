"""在独立解释器测量公开源码快照的解析次数与源码事实。"""

import ast
import gc
import copyreg
import hashlib
import json
import marshal
from pathlib import Path
import pickle
import sys
import subprocess
from runtime.src import git_utils

from runtime.src.analysis_snapshot import (
    capture_index_inputs,
    directory_analysis_snapshot,
    index_analysis_snapshot,
    revision_analysis_snapshot,
    worktree_analysis_snapshot,
)
from runtime.src.config import GuardConfig


CONTENT_SOURCE = (
    '"""源码位置与字节、复数和省略号常量。"""\n'
    'value = (b"abc", 2j, ...)  # type: tuple\n'
    "def load(identifier: int):\n"
    "    return identifier + 1\n"
)
INVALID_SOURCE = "def broken(:\n    pass\n"


class CachePayload:
    """仅构造带副作用的恶意缓存字节，实际生产读取必须拒绝执行。"""

    def __init__(self, marker: Path) -> None:
        self.marker = marker

    def __reduce__(self):
        return eval, (f"__import__('pathlib').Path({str(self.marker)!r}).touch()",)


class ExtensionWarmupPayload:
    """以固定纯表达式预热 pickle 扩展注册表，验证缓存不依赖其全局状态。"""

    def __reduce__(self):
        return eval, ("1",)


def extension_cache_payload(marker: Path) -> bytes:
    """构造 EXT 编码的恶意输入字节，生成阶段不执行该输入。"""
    copyreg.add_extension("builtins", "eval", 7)
    try:
        return pickle.dumps(CachePayload(marker), protocol=5)
    finally:
        copyreg.remove_extension("builtins", "eval", 7)
        copyreg.clear_extension_cache()


def poison_parse_cache(cache: Path, payload: bytes) -> None:
    """给恶意输入保留有效外层摘要，验证反序列化本身也不执行 pickle 全局对象。"""
    for path in cache.rglob("*.bin"):
        raw = path.read_bytes()
        prefix = raw[: raw.index(b"\0") + 1]
        path.write_bytes(prefix + hashlib.sha256(payload).digest() + payload)


def damage_parse_cache(cache: Path, kind: str) -> None:
    """保留输入 key 与原摘要，破坏 AST 载荷或截断缓存，检查公开快照真实回退。"""
    for path in cache.rglob("*.bin"):
        raw = path.read_bytes()
        offset = raw.index(b"\0") + 1 + hashlib.sha256().digest_size
        if kind == "truncated":
            path.write_bytes(raw[:-7])
            continue
        key, encoded, error = marshal.loads(raw[offset:])
        if encoded is None:
            continue
        if kind == "missing-fields":
            encoded = ([("Module", {})], [], [])
        else:
            encoded = ([("Module", {"type_ignores": []})], [(0, "body", 0)], [])
        path.write_bytes(raw[:offset] + marshal.dumps((key, encoded, error)))


def main() -> None:
    """输出当前输入的公开快照事实，用标准 profiler 观察 parse 与只读 Git 调用。"""
    root = Path(sys.argv[1])
    mode = sys.argv[2]
    config = GuardConfig()
    constructors = {
        "directory": directory_analysis_snapshot,
        "worktree": worktree_analysis_snapshot,
        "index": index_analysis_snapshot,
    }
    arguments = (root, config)
    if mode == "revision":
        constructor = revision_analysis_snapshot
        arguments = (root, sys.argv[3], config)
    elif mode == "frozen-index":
        constructor = index_analysis_snapshot
    else:
        constructor = constructors[mode]
    if sys.argv[-1] == "extension":
        copyreg.add_extension("builtins", "eval", 7)
        pickle.loads(pickle.dumps(ExtensionWarmupPayload(), protocol=5))
    calls = []
    commands = []

    def observe(frame, event, value):
        if (
            event == "call"
            and frame.f_code.co_filename == ast.__file__
            and frame.f_code.co_name == "parse"
        ):
            calls.append(frame.f_locals["filename"])
        if (
            frame.f_code.co_filename == git_utils.__file__
            and frame.f_code.co_name == "run_readonly_git_bytes"
        ):
            if event == "call":
                incoming = frame.f_locals["input_data"]
                commands.append(
                    {
                        "command": list(frame.f_locals["command"]),
                        "objects": incoming.decode("ascii").splitlines()
                        if incoming is not None
                        else [],
                    }
                )

    if sys.argv[-1] == "gc-disabled":
        gc.disable()
    collecting = gc.isenabled()
    previous = sys.getprofile()
    sys.setprofile(observe)
    try:
        if mode == "frozen-index":
            captured = capture_index_inputs(root)
            (root / "a.py").write_text("later = 900\n")
            (root / "pyproject.toml").write_text(
                '[tool.repo_quality_guard]\ntest_roots = ["later"]\n'
            )
            subprocess.run(
                ["git", "add", "a.py", "pyproject.toml"],
                cwd=root,
                check=True,
                capture_output=True,
            )
            snapshot = constructor(*arguments, inputs=captured)
        else:
            snapshot = constructor(*arguments)
        if sys.argv[-1] == "mutate":
            for unit in snapshot.units.values():
                if unit.tree is not None:
                    unit.tree.body.clear()
            snapshot = constructor(*arguments)
    finally:
        sys.setprofile(previous)
    restored = gc.isenabled()
    units = {}
    for path in snapshot.paths:
        unit = snapshot.units[path]
        units[path] = {
            "path": unit.path,
            "source_sha256": hashlib.sha256(unit.source.encode()).hexdigest(),
            "syntax_error": unit.syntax_error,
            "tree": ast.dump(unit.tree, include_attributes=True)
            if unit.tree is not None
            else None,
        }
    print(
        json.dumps(
            {
                "ast_parse_calls": len(calls),
                "parsed_paths": calls,
                "git_commands": commands,
                "units": units,
                "gc_before": collecting,
                "gc_after": restored,
                "project_configs": snapshot.audit_project_configs,
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
