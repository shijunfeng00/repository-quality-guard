"""为原生 pack 编译准备真实 CPython 输入，并复用其产物做公开验收。"""

from __future__ import annotations

import argparse
import asyncio.futures
import asyncio.tasks
import hashlib
import inspect
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig
from contextlib import contextmanager
from tempfile import TemporaryDirectory


TASK_SOURCE_SHA256 = "6f6aad82d597fea1800004075b9a2481604da0035f1143af1eb267823ec460e3"
FUTURE_SOURCE_SHA256 = "f6daaf2a051fc61ea146811d7d4b4db1cac31d7f4777aa4d10617812d78bd943"
POSITIVE_CASES = ("direct", "alias", "import_alias", "cancel")
NEGATIVE_CASES = (
    "direct_await", "missing_argument", "rebound", "fake", "shadow",
    "extension_shadow", "no_descriptor", "generic_only", "changed_stdlib",
    "changed_source", "other_scope", "default_task", "explicit_loop",
)
ALL_CASES = POSITIVE_CASES + NEGATIVE_CASES


def checked_task_source(case: str) -> str:
    """在原生环境摘要生成之前固定完整的五 helper 调用链。"""
    if case not in ALL_CASES:
        raise ValueError(f"unknown checked Task fixture: {case}")
    imported = "_PyTask as Spawn" if case == "import_alias" else "_PyTask"
    scheduler = "Spawn" if case == "import_alias" else "_PyTask"
    import_line = f"from asyncio.tasks import {imported}\n"
    if case == "default_task":
        import_line = "from asyncio import Task as _PyTask\n"
    fake = "def _PyTask(pending):\n    return pending\n\n" if case == "fake" else ""
    if case == "explicit_loop":
        fake = (
            "class FakeLoop:\n"
            "    def get_debug(self):\n        return False\n"
            "    def call_soon(self, callback, *, context=None):\n        return None\n\n"
        )
    argument = "" if case == "missing_argument" else "value"
    statements = [f"pending = _leaf({argument})"]
    payload = "pending"
    if case == "alias":
        statements.append("alias = pending")
        payload = "alias"
    if case == "rebound":
        statements.append("pending = None")
    extra = ", loop=FakeLoop()" if case == "explicit_loop" else ""
    statements.append(f"task = {scheduler}({payload}{extra})")
    if case == "cancel":
        statements.append("task.cancel()")
    statements.append("return await task")
    body = "return await _leaf(value)" if case == "direct_await" else "\n    ".join(statements)
    return (
        import_line + "\n" + fake
        + "async def _leaf(value):\n    return value + 1\n\n"
        + f"async def _middle(value):\n    {body}\n\n"
        + "async def _root(value):\n    return await _middle(value)\n\n"
        + "async def _aux_0(value):\n    return value + 2\n\n"
        + "async def _aux_1(value):\n    return value + 3\n\n"
        + "async def entry(value):\n"
        + "    result = await _root(value)\n"
        + "    return result + await _aux_0(value) + await _aux_1(value)\n"
    )


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def prepare_checked_task_inputs(output: Path) -> None:
    """只准备真实源码及声明输入；catalog 必须由原生 producer/compiler 生成。"""
    if sys.implementation.name != "cpython" or sys.version_info[:3] != (3, 12, 16):
        raise RuntimeError("checked Task fixture requires reviewed CPython 3.12.16")
    task = Path(asyncio.tasks.__file__).resolve()
    future = Path(asyncio.futures.__file__).resolve()
    if _sha(task) != TASK_SOURCE_SHA256 or _sha(future) != FUTURE_SOURCE_SHA256:
        raise RuntimeError("CPython Task/Future bytes differ from the reviewed fixture")
    if str(inspect.signature(asyncio.tasks._PyTask.__init__)) != (
        "(self, coro, *, loop=None, name=None, context=None, eager_start=False)"
    ):
        raise RuntimeError("CPython _PyTask constructor signature changed")
    # 首个域不支持动态扩展。正例必须使用实际 built-in 的必需模块，不能漏列 .so。
    for name in ("_socket", "_ssl", "select", "math", "_asyncio"):
        module = __import__(name)
        if getattr(module, "__file__", None) is not None:
            raise RuntimeError(f"{name} is a dynamic extension; this fixture requires a built-in runtime")
    output.mkdir(parents=True, exist_ok=False)
    shared = output / ".inputs"
    stdlib = shared / "stdlib"
    stdlib.mkdir(parents=True)
    origin = Path(sysconfig.get_path("stdlib")).resolve()
    unsupported = {".so", ".pyd", ".dll", ".dylib"}
    for path in sorted(origin.rglob("*")):
        relative = path.relative_to(origin)
        # lib-dynload 是另一个导入根，声明的 disabled 环境不将其加入搜索路径。
        if any(part in {"site-packages", "__pycache__", "lib-dynload"} for part in relative.parts):
            continue
        if not path.is_file():
            continue
        if path.suffix.lower() in unsupported:
            raise RuntimeError(f"stdlib contains an unsupported dynamic module: {relative}")
        if path.suffix != ".py":
            continue
        target = stdlib / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
    interpreter = shared / "python"
    shutil.copyfile(Path(sys.executable).resolve(), interpreter)
    interpreter.chmod(0o755)
    oracle_script = r'''
import sys
from pathlib import Path
root = Path(sys.argv[1]).resolve()
sys.path[:] = [str(root)]
import asyncio
from asyncio.tasks import _PyTask
assert Path(sys.modules["asyncio.tasks"].__file__).resolve() == root / "asyncio/tasks.py"
async def observe(cancel):
    events = []
    parent = asyncio.current_task()
    async def leaf():
        events.append("independent" if asyncio.current_task() is not parent else "same")
        return 7
    task = _PyTask(leaf())
    if cancel:
        task.cancel()
    try:
        value = await task
    except asyncio.CancelledError:
        value = "cancelled"
    return [events, value]
normal = asyncio.run(observe(False))
cancelled = asyncio.run(observe(True))
assert normal == [["independent"], 7], normal
assert cancelled == [[], "cancelled"], cancelled
class FakeLoop:
    def get_debug(self): return False
    def call_soon(self, callback, *, context=None): return None
async def never_entered(): return 1
pending = never_entered()
fake = _PyTask(pending, loop=FakeLoop())
assert not fake.done()
pending.close()
fake._log_destroy_pending = False
import json
print(json.dumps({"normal": normal, "cancel_before_entry": cancelled, "explicit_fake_loop": "returned_without_running_payload"}))
'''
    oracle = subprocess.run(
        [sys.executable, "-I", "-S", "-B", "-c", oracle_script, str(stdlib)],
        check=True, capture_output=True, text=True, timeout=30,
    )
    _write_json(shared / "runtime-oracle.json", json.loads(oracle.stdout))
    rows = []
    for case in ALL_CASES:
        root = output / case
        (root / "app").mkdir(parents=True)
        runtime = root / ".task-runtime"
        shutil.copytree(shared, runtime, copy_function=os.link)
        file = "outside/sample.py" if case == "other_scope" else "app/sample.py"
        source = root / file
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text(checked_task_source(case), encoding="utf-8")
        if case == "other_scope":
            (root / "app/sample.py").write_text("pass\n", encoding="utf-8")
        if case == "shadow":
            package = root / "app/asyncio"
            package.mkdir()
            (package / "__init__.py").write_text("", encoding="utf-8")
            (package / "tasks.py").write_text(
                "def _PyTask(pending):\n    return pending\n", encoding="utf-8"
            )
        if case == "extension_shadow":
            (root / "app/asyncio.cpython-312-x86_64-linux-gnu.so").write_bytes(b"opaque native module\n")
        (root / ".python-version").write_text("3.12.16\n", encoding="utf-8")
        (root / ".gitignore").write_text(".task-runtime/\n.model-input/\n.bifrost/\n", encoding="utf-8")
        inputs = []
        roles = ("resolver", "startup", "environment", "extras", "entry")
        for index, role in enumerate(roles):
            path = root / ".task-runtime" / f"{role}.json"
            _write_json(path, {"kind": role, "fixture": "cpython-3.12.16-pure-task-v1",
                              "model_precondition": "ACTIVATED_REVIEWED_DEFAULT_EVENT_LOOP",
                              "runtime_mutation_proof": "UNKNOWN"})
            inputs.append({"ordinal": index, "input_id": role,
                           "role": role + "_configuration", "path": str(path.relative_to(root)),
                           "sha256": _sha(path)})
        environment = {
            "source_root": "app", "artifacts": [],
            "declared_environment": {
                "producer_version": "bifrost-python-environment-producer/v1",
                "resolver_version": "python-filesystem-resolver/v1",
                "interpreter": {"path": ".task-runtime/python", "sha256": _sha(interpreter),
                                "implementation": "cpython", "python_version": "3.12.16",
                                "abi": sys.implementation.cache_tag, "platform": sysconfig.get_platform()},
                "launch": {"isolation": "isolated", "site_startup": "disabled",
                           "environment": "cleared", "import_path": "declared_roots_only",
                           "finder": "standard_filesystem", "editable_installs": "disabled",
                           "native_extensions": "disabled"},
                "entry_point": {"mode": "script", "root_slot_id": "app", "relative_path": "sample.py",
                                "working_directory_root_slot_id": "app", "working_directory": "."},
                "extras": [], "config_inputs": inputs,
                "root_slots": [
                    {"ordinal": 0, "slot_id": "app", "role": "source", "path": "app", "artifact_index": None},
                    {"ordinal": 1, "slot_id": "stdlib", "role": "standard_library", "path": ".task-runtime/stdlib", "artifact_index": None},
                ],
            },
        }
        _write_json(root / ".bifrost/packs.json", {"schema_version": 1, "ecosystems": ["python"],
                    "catalog": ".bifrost/catalog", "python_runtime_environments": [environment]})
        # 仅声明真实 _PyTask/_PyFuture 绑定，不把可能指向 C 实现的 Task 名称加入模型。
        model = root / ".model-input"
        (model / "asyncio").mkdir(parents=True)
        (model / "builtins.pyi").write_text("class object: ...\n", encoding="utf-8")
        (model / "asyncio/__init__.pyi").write_text("", encoding="utf-8")
        (model / "asyncio/futures.pyi").write_text(
            "class _PyFuture:\n    def __init__(self, *, loop=None): ...\n", encoding="utf-8"
        )
        (model / "asyncio/tasks.pyi").write_text(
            "from .futures import _PyFuture\n"
            "class _PyTask(_PyFuture):\n"
            "    def __init__(self, coro, *, loop=None, name=None, context=None, eager_start=False): ...\n",
            encoding="utf-8",
        )
        _write_json(root / "task-input.json", {"case": case, "file": file,
                    "source_sha256": _sha(source), "task_source_sha256": TASK_SOURCE_SHA256,
                    "future_source_sha256": FUTURE_SOURCE_SHA256, "environment": environment})
        rows.append({"case": case, "file": file, "expected_receipts": int(case in POSITIVE_CASES)})
    _write_json(output / "input-manifest.json", {"schema_version": 1, "cases": rows,
                "python_version": "3.12.16", "task_source_sha256": TASK_SOURCE_SHA256,
                "future_source_sha256": FUTURE_SOURCE_SHA256,
                "excluded_import_roots": ["site-packages", "lib-dynload"],
                "excluded_cache": "__pycache__", "runtime_oracle": json.loads(oracle.stdout)})


@contextmanager
def checked_task_project(case: str):
    """隔离复制原生生成的模型项目；缺失准备步骤不能伪装成通过。"""
    configured = os.environ.get("RQG_TASK_FIXTURE_ROOT")
    if not configured:
        raise RuntimeError("RQG_TASK_FIXTURE_ROOT is required; run native build_checked_stdlib_task_fixture first")
    fixture_root = Path(configured)
    ready = fixture_root / "READY.json"
    if not ready.is_file() or case not in ALL_CASES:
        raise RuntimeError("checked Task native fixture is absent or not ready")
    source = fixture_root / case
    if not (source / ".bifrost/catalog").is_dir():
        raise RuntimeError("checked Task catalog is missing")
    with TemporaryDirectory(prefix="rqg-checked-task-") as directory:
        root = Path(directory) / "project"
        shutil.copytree(source, root)
        yield root


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--prepare", type=Path, required=True)
    options = parser.parse_args()
    prepare_checked_task_inputs(options.prepare)
