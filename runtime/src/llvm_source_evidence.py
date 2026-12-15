"""Optional Clang LLVM IR observation tied to one authoritative source snapshot.

LLVM SSA is instruction-level evidence, not a source-level alias or reaching-definition
proof.  A compilation database entry remains the only source of compiler flags.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from .analysis_snapshot import RepositoryAnalysisSnapshot
from .cpp_build_contract import (
    CompilerFamily,
    TranslationUnitBuildSpec,
    load_compilation_database,
)

_METADATA = re.compile(r"^!(\d+) = (.*)$")
_LOCATION = re.compile(r"!DILocation\(line: (\d+), column: (\d+), scope: !(\d+)")
_SCOPE = re.compile(r"\bscope: !(\d+)")
_FILE = re.compile(r"\bfile: !(\d+)")
_DBG = re.compile(r"!dbg !(\d+)")
_SSA = re.compile(r"%([-\w.$]+)")
_DEFINITION = re.compile(r"^\s*(%[-\w.$]+)\s*=\s*")
_FUNCTION = re.compile(r"^define\s.*?@([^\s(]+)\(")
_BLOCK = re.compile(r"^([-\w.$]+):(?:\s*;.*)?$")
_BAD_FLAGS = (
    "-fplugin",
    "-fmodules-cache-path",
    "-save-temps",
    "-fprofile-",
    "-fmodule-file",
    "-fplugin-arg",
)
_BAD_TOKENS = {
    "-Xclang",
    "-load",
    "-include-pch",
    "-serialize-diagnostics",
    "-ftime-trace",
    "-fsyntax-only",
}


def _source_file_matches(file_data: str, source_path: Path) -> bool:
    """Verify an authored !DIFile path without accepting basename-only matches."""
    if "!DIFile(" not in file_data:
        return False
    name = re.search(r'filename: ("(?:\\.|[^"])*")', file_data)
    directory = re.search(r'directory: ("(?:\\.|[^"])*")', file_data)
    if not name or not directory:
        return False
    try:
        filename = Path(json.loads(name.group(1)))
        folder = Path(json.loads(directory.group(1)))
        return (folder / filename).resolve() == source_path.resolve()
    except (ValueError, OSError, json.JSONDecodeError):
        return False


def _location(
    number: str, metadata: dict[str, str], source_path: Path
) -> tuple[int, int] | None:
    """Resolve one LLVM debug location only if its scope owns the exact source file."""
    matched = _LOCATION.search(metadata.get(number, ""))
    if not matched:
        return None
    line, col, scope = matched.groups()
    visited: set[str] = set()
    while scope not in visited:
        visited.add(scope)
        declaration = metadata.get(scope, "")
        file_ref = _FILE.search(declaration)
        if file_ref and _source_file_matches(
            metadata.get(file_ref.group(1), ""), source_path
        ):
            return (int(line), int(col)) if int(line) > 0 else None
        parent = _SCOPE.search(declaration)
        if not parent:
            break
        scope = parent.group(1)
    return None


def _parse_ir(ir: str, source_path: Path) -> dict[str, object]:
    """Extract bounded debug/SSA facts without treating instruction SSA as source SSA."""
    metadata = dict(
        _METADATA.match(line).groups()
        for line in ir.splitlines()
        if _METADATA.match(line)
    )
    instructions: list[dict[str, object]] = []
    blocks: list[dict[str, object]] = []
    def_positions: dict[tuple[str, str], int] = {}
    function: str | None = None
    block = "entry"
    for raw in ir.splitlines():
        header = _FUNCTION.match(raw)
        if header:
            function = header.group(1)
            block = "entry"
            blocks.append({"function": function, "label": block})
            continue
        if function is None:
            continue
        if raw.strip() == "}":
            function = None
            continue
        new_block = _BLOCK.match(raw)
        if new_block:
            block = new_block.group(1)
            blocks.append({"function": function, "label": block})
            continue
        line = raw.strip()
        if not line or line.startswith((";", "#")):
            continue
        declared = _DEFINITION.match(raw)
        uses = _SSA.findall(raw[declared.end() :] if declared else raw)
        dbg = _DBG.search(raw)
        pos = _location(dbg.group(1), metadata, source_path) if dbg else None
        if declared:
            def_positions[(function, declared.group(1)[1:])] = len(instructions)
        instructions.append(
            {
                "function": function,
                "block": block,
                "definition": declared.group(1) if declared else None,
                "uses": tuple("%" + item for item in uses),
                "source_line": pos[0] if pos else None,
                "source_column": pos[1] if pos else None,
                "source_binding": "MUST" if pos else "UNKNOWN",
                "opcode": line.split("=", 1)[-1].strip().split(" ", 1)[0],
            }
        )
    edges: list[dict[str, object]] = []
    for index, item in enumerate(instructions):
        for used in item["uses"]:
            origin = def_positions.get((item["function"], used[1:]))
            if origin is not None and origin < index:
                edges.append(
                    {
                        "definition_instruction": origin,
                        "use_instruction": index,
                        "ssa": used,
                    }
                )
    return {
        "basic_blocks": tuple(blocks),
        "instructions": tuple(instructions),
        "def_use": tuple(edges),
        "mapped_instructions": sum(
            item["source_binding"] == "MUST" for item in instructions
        ),
    }


def observe_clang_llvm_source(
    snapshot: RepositoryAnalysisSnapshot,
    spec: TranslationUnitBuildSpec,
    trusted_compile: bool = False,
) -> dict[str, object]:
    """Observe opt-in Clang IR with exact snapshot/compdb identity and output isolation.

    A syntax error, missing authoritative Clang command, stale source, missing debug
    mapping or missing toolchain never upgrades to proof. Compilation executes a
    trusted native compiler and is *not* an OS sandbox or an audit-default action.

    Args:
        snapshot: The single authoritative source snapshot.
        spec: An authored Clang translation-unit contract from the database.
        trusted_compile: Explicit authorization to run the native compiler.

    Returns:
        Source-bound instruction/SSA and basic-block observations, or conservative
        NOT_MEASURED/UNKNOWN evidence. Does not prove source-level reaching definitions.
    """
    result: dict[str, object] = {
        "status": "NOT_MEASURED",
        "path": spec.path,
        "compiler_family": spec.family.value,
        "reason": "",
        "source_proof": "UNKNOWN",
        "source_data_flow_proof": "UNKNOWN",
        "basic_blocks": (),
        "instructions": (),
        "def_use": (),
        "mapped_instructions": 0,
    }
    if spec.family is not CompilerFamily.CLANG:
        return {**result, "reason": "not an authored Clang translation unit"}
    if snapshot.label not in {"WORKTREE", "DIRECTORY"}:
        return {
            **result,
            "reason": "non-worktree snapshot cannot certify local compiler inputs",
        }
    if not trusted_compile:
        return {**result, "reason": "native compilation requires explicit trust"}
    original = snapshot.language_units.get(spec.path)
    source = (snapshot.root / spec.path).resolve()
    if (
        original is None
        or not source.is_file()
        or not source.is_relative_to(snapshot.root.resolve())
        or hashlib.sha256(source.read_bytes()).hexdigest()
        != hashlib.sha256(original.source.encode("utf-8")).hexdigest()
        or load_compilation_database(snapshot).get(spec.path) != spec
    ):
        return {
            **result,
            "status": "UNKNOWN",
            "reason": "stale or mismatched source/compdb",
        }
    args = spec.native_syntax_command()
    if not args or args[-1] != "-fsyntax-only":
        return {
            **result,
            "status": "UNKNOWN",
            "reason": "no compatible Clang argument contract",
        }
    if any(arg in _BAD_TOKENS or arg.startswith(_BAD_FLAGS) for arg in args[1:-1]):
        return {
            **result,
            "status": "UNKNOWN",
            "reason": "unsupported side-effectful compiler options",
        }
    executable = shutil.which(args[0]) if not Path(args[0]).is_absolute() else args[0]
    if not executable or not Path(executable).is_file():
        return {
            **result,
            "status": "NOT_MEASURED",
            "reason": "authored Clang unavailable",
        }
    compiler_path = Path(executable).resolve(strict=True)
    args = (str(compiler_path), *args[1:])
    version = subprocess.run(
        (str(compiler_path), "--version"),
        cwd=spec.directory,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    if version.returncode != 0 or not (version.stdout or version.stderr).strip():
        return {**result, "status": "UNKNOWN", "reason": "Clang version unavailable"}
    compiler_version = (version.stdout or version.stderr).splitlines()[0]
    compiler_sha256 = hashlib.sha256(compiler_path.read_bytes()).hexdigest()
    with tempfile.TemporaryDirectory(prefix="rqg-llvm-proof-") as directory:
        output = Path(directory) / "module.ll"
        command = (*args[:-1], "-g", "-O0", "-S", "-emit-llvm", "-o", str(output))
        try:
            completed = subprocess.run(
                command,
                cwd=spec.directory,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            return {**result, "status": "UNKNOWN", "reason": str(error)}
        if completed.returncode or not output.is_file():
            return {
                **result,
                "status": "UNKNOWN",
                "reason": "Clang IR generation failed",
                "diagnostic": completed.stderr[-1500:],
            }
        if (
            hashlib.sha256(source.read_bytes()).hexdigest()
            != hashlib.sha256(original.source.encode("utf-8")).hexdigest()
        ):
            return {
                **result,
                "status": "UNKNOWN",
                "reason": "source changed during compiler observation",
            }
        parsed = _parse_ir(output.read_text(encoding="utf-8"), source)
        mapped = parsed["mapped_instructions"]
        if not mapped:
            return {
                **result,
                **parsed,
                "status": "UNKNOWN",
                "reason": "no source-bound LLVM debug instruction",
            }
        return {
            **result,
            **parsed,
            "status": "MUST",
            "source_proof": "MUST",
            "source_data_flow_proof": "UNKNOWN",
            "reason": "Clang LLVM IR at analysis -O0; SSA edges are instruction-only",
            "compiler": str(compiler_path),
            "compiler_version": compiler_version,
            "compiler_sha256": compiler_sha256,
            "source_sha256": hashlib.sha256(
                original.source.encode("utf-8")
            ).hexdigest(),
            "ir_sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
        }
