"""Source-bound Cargo/rust-analyzer semantic evidence for authored Rust crates."""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit
from urllib.request import url2pathname

from ..analysis_snapshot import RepositoryAnalysisSnapshot
from ..process_lifecycle import (
    register_owned_child_process,
    unregister_owned_child_process,
    run_bounded_command,
)
from ..syntax_projection import project_source_syntax


class _RustLsp:
    """Bounded JSON-RPC transport for an explicitly authorized local analyzer."""

    def __init__(self, executable: str, root: Path, environment: dict[str, str]):
        """Start an isolated rust-analyzer LSP subprocess.

        Args:
            executable: Resolved rust-analyzer executable path.
            root: Staged Cargo workspace used by the analyzer.
            environment: Offline toolchain environment for this process.

        Returns:
            None; the live process and reader thread are owned by this client.

        Raises:
            OSError: The analyzer process cannot be started.
        """
        self.process = subprocess.Popen(
            (executable,),
            cwd=root,
            env=environment,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        register_owned_child_process(self.process)
        self.responses: queue.Queue[dict[str, object] | BaseException] = queue.Queue()
        self.sequence = 0
        self.reader = threading.Thread(target=self._read_messages, daemon=True)
        self.reader.start()

    def _read_messages(self) -> None:
        """Read complete content-length frames without conflating notifications."""
        try:
            stream = self.process.stdout
            if stream is None:
                raise RuntimeError("rust-analyzer stdout pipe is unavailable")
            while True:
                headers: dict[str, str] = {}
                while (line := stream.readline()) not in (b"\r\n", b""):
                    name, sep, value = line.decode("ascii").partition(":")
                    if not sep:
                        raise RuntimeError("Invalid rust-analyzer LSP header")
                    headers[name.lower()] = value.strip()
                if not line:
                    raise RuntimeError("rust-analyzer terminated before response")
                length = int(headers["content-length"])
                message = json.loads(stream.read(length))
                if not isinstance(message, dict):
                    raise ValueError("Invalid rust-analyzer LSP frame")
                if "id" in message:
                    self.responses.put(message)
        except (ValueError, KeyError, OSError, RuntimeError) as error:
            self.responses.put(error)

    def send(self, method: str, params: object, request: bool = True) -> int:
        """Send one request/notification, preserving the JSON-RPC ID.

        Args:
            method: JSON-RPC method name.
            params: Method parameters serialized as JSON.
            request: Whether the message expects a response ID.

        Returns:
            The monotonically increasing message ID.

        Raises:
            RuntimeError: The analyzer stdin pipe is unavailable.
            OSError: Writing the request to the analyzer fails.
        """
        self.sequence += 1
        message: dict[str, object] = {
            "jsonrpc": "2.0",
            "method": method,
            "params": params,
        }
        if request:
            message["id"] = self.sequence
        encoded = json.dumps(message).encode("utf-8")
        if self.process.stdin is None:
            raise RuntimeError("rust-analyzer stdin pipe is unavailable")
        self.process.stdin.write(
            b"Content-Length: "
            + str(len(encoded)).encode("ascii")
            + b"\r\n\r\n"
            + encoded
        )
        self.process.stdin.flush()
        return self.sequence

    def result(self, method: str, params: object, timeout: float = 30) -> object:
        """Await the matching request outcome with a strict wall-clock bound.

        Args:
            method: JSON-RPC method name.
            params: Method parameters serialized as JSON.
            timeout: Maximum seconds to wait for the matching response.

        Returns:
            The JSON-RPC result value, including None when the protocol omits it.

        Raises:
            TimeoutError: No response arrives before the deadline.
            RuntimeError: The reader fails or returns an unexpected response.
        """
        request_id = self.send(method, params)
        try:
            message = self.responses.get(timeout=timeout)
        except queue.Empty as error:
            raise TimeoutError(f"rust-analyzer LSP timeout: {method}") from error
        if isinstance(message, BaseException):
            raise RuntimeError("rust-analyzer LSP reader failed") from message
        if message.get("id") != request_id:
            raise RuntimeError("Unexpected out-of-order rust-analyzer response")
        if "error" in message:
            raise RuntimeError(f"rust-analyzer LSP error: {message['error']}")
        return message.get("result")

    def close(self) -> None:
        """Release the analyzer even when an operation fails.

        Returns:
            None; the process, reader thread, and pipe handles are closed.
        """
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait(timeout=5)
        self.reader.join(timeout=5)
        if self.process.stdin:
            self.process.stdin.close()
        if self.process.stdout:
            self.process.stdout.close()
        unregister_owned_child_process(self.process)


def _range_contains(outer: dict[str, object], position: dict[str, int]) -> bool:
    """Determine whether an LSP declaration encompasses a source position."""
    start, end = outer["start"], outer["end"]
    coordinate = (position["line"], position["character"])
    return (
        (start["line"], start["character"])
        <= coordinate
        < (end["line"], end["character"])
    )


def _split_cfg_arguments(value: str) -> tuple[str, ...]:
    """Split one Rust cfg argument list without splitting nested expressions."""
    argument_list = value.strip()
    if not argument_list.startswith("(") or not argument_list.endswith(")"):
        return ()
    parts: list[str] = []
    start = 1
    depth = 0
    quoted = False
    escaped = False
    for index, character in enumerate(argument_list[1:-1], start=1):
        if quoted and escaped:
            escaped = False
            continue
        if quoted and character == "\\":
            escaped = True
            continue
        if quoted and character == '"':
            quoted = False
            continue
        if quoted:
            continue
        if character == '"':
            quoted = True
            continue
        if character == "(":
            depth += 1
            continue
        if character == ")":
            depth -= 1
            continue
        if character == "," and depth == 0:
            part = argument_list[start:index].strip()
            if part:
                parts.append(part)
            start = index + 1
    final = argument_list[start:-1].strip()
    if final:
        parts.append(final)
    return tuple(parts)


def _evaluate_cfg_expression(
    expression: str,
    features: frozenset[str] | None,
    target_cfg: frozenset[tuple[str, str | None]],
) -> bool | None:
    """Evaluate supported Rust cfg expressions; unsupported forms stay UNKNOWN."""
    value = expression.strip()
    if value.startswith("(") and value.endswith(")"):
        value = value[1:-1].strip()
    for operator in ("all", "any", "not"):
        prefix = f"{operator}("
        if value.startswith(prefix) and value.endswith(")"):
            arguments = _split_cfg_arguments(value[len(operator) :])
            states = tuple(
                _evaluate_cfg_expression(argument, features, target_cfg)
                for argument in arguments
            )
            if operator == "all":
                if False in states:
                    return False
                return True if all(state is True for state in states) else None
            if operator == "any":
                if True in states:
                    return True
                return False if all(state is False for state in states) else None
            if len(states) != 1 or states[0] is None:
                return None
            return not states[0]
    comparison = re.fullmatch(
        r'([A-Za-z_][A-Za-z_0-9]*)\s*=\s*("(?:\\.|[^"\\])*")', value
    )
    if comparison:
        key = comparison.group(1)
        try:
            expected = json.loads(comparison.group(2))
        except ValueError:
            return None
        if key == "feature":
            return expected in features if features is not None else None
        return (key, expected) in target_cfg
    if re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", value):
        return (value, None) in target_cfg
    return None


def _combine_cfg_states(left: bool | None, right: bool | None) -> bool | None:
    """Combine nested cfg gates without promoting an unknown gate to active."""
    if left is False or right is False:
        return False
    if left is None or right is None:
        return None
    return True


def _rust_attribute_cfg_state(
    attribute_item: object,
    source: bytes,
    features: frozenset[str] | None,
    target_cfg: frozenset[tuple[str, str | None]],
) -> bool | None:
    """Evaluate one Rust cfg attribute against the owning Cargo package."""
    attribute = next(
        (
            child
            for child in attribute_item.named_children
            if child.type in {"attribute", "inner_attribute"}
        ),
        None,
    )
    if attribute is None or not attribute.named_children:
        return True
    name_node = attribute.named_children[0]
    name = source[name_node.start_byte : name_node.end_byte].decode("utf-8")
    if name not in {"cfg", "cfg_attr"}:
        return True
    if name == "cfg_attr" or len(attribute.named_children) < 2:
        return None
    expression_node = attribute.named_children[1]
    expression = source[expression_node.start_byte : expression_node.end_byte].decode(
        "utf-8"
    )
    return _evaluate_cfg_expression(expression, features, target_cfg)


def _rust_node_cfg_state(
    node: object,
    source: bytes,
    features: frozenset[str] | None,
    target_cfg: frozenset[tuple[str, str | None]],
) -> bool | None:
    """Combine cfg attributes attached to one Rust syntax node."""
    state: bool | None = True
    sibling = node.prev_named_sibling
    while sibling is not None and sibling.type in {
        "attribute_item",
        "line_comment",
        "block_comment",
    }:
        if sibling.type == "attribute_item":
            state = _combine_cfg_states(
                state,
                _rust_attribute_cfg_state(sibling, source, features, target_cfg),
            )
        sibling = sibling.prev_named_sibling
    return state


def _rust_cfg_states(
    units: dict[str, object],
    package_features: dict[str, frozenset[str]],
    target_cfg: frozenset[tuple[str, str | None]],
) -> dict[tuple[str, int, int], str]:
    """Evaluate Rust item and call cfg gates from the immutable source snapshot."""
    from tree_sitter import Language, Parser
    from tree_sitter_language_pack import cache_dir

    suffix = (
        ".dll"
        if sys.platform == "win32"
        else (".dylib" if sys.platform == "darwin" else ".so")
    )
    library = ctypes.CDLL(str(Path(cache_dir()) / f"libtree_sitter_rust{suffix}"))
    symbol = library.tree_sitter_rust
    symbol.restype = ctypes.c_void_p
    grammar = symbol()
    if not grammar:
        raise RuntimeError("Rust grammar symbol is unavailable")
    parser = Parser(Language(grammar))
    states: dict[tuple[str, int, int], str] = {}

    for path, unit in units.items():
        source = unit.source.encode("utf-8")
        package_dirs = [
            directory
            for directory in package_features
            if directory == "." or path.startswith(f"{directory}/")
        ]
        package_dir = max(package_dirs, key=len) if package_dirs else None
        features = (
            package_features.get(package_dir) if package_dir is not None else None
        )
        root = parser.parse(source).root_node
        if root.has_error:
            raise RuntimeError(f"Rust cfg source contains syntax errors: {path}")

        root_state: bool | None = True
        for child in root.named_children:
            if child.type == "inner_attribute_item":
                root_state = _combine_cfg_states(
                    root_state,
                    _rust_attribute_cfg_state(child, source, features, target_cfg),
                )
        stack = [(root, root_state)]
        while stack:
            node, inherited = stack.pop()
            state = _combine_cfg_states(
                inherited, _rust_node_cfg_state(node, source, features, target_cfg)
            )
            if node.type in {
                "call_expression",
                "function_item",
                "function_signature_item",
                "impl_item",
                "trait_item",
                "mod_item",
                "struct_item",
                "enum_item",
                "type_item",
            }:
                states[(path, node.start_byte, node.end_byte)] = (
                    "ACTIVE"
                    if state is True
                    else "INACTIVE"
                    if state is False
                    else "UNKNOWN"
                )
            stack.extend((child, state) for child in reversed(node.children))
    return states


@dataclass(frozen=True)
class RustToolchain:
    """Resolved host tools used by one trusted Rust observation.

    Tool paths come from the current host environment; the compiler version is
    recorded as evidence and is never used as an acceptance condition.
    """

    cargo: str
    rustc: str
    analyzer: str
    compiler_version: str


@dataclass(frozen=True)
class RustWorkspaceContext:
    """Temporary workspace and compiler evidence shared by the LSP phase.

    Source paths remain relative to the staged root, while the temporary root,
    Cargo feature resolution, and cfg states remain scoped to this observation.
    """

    stage: Path
    root: Path
    environment: dict[str, str]
    toolchain: RustToolchain
    analyzer_version: str
    package_count: int
    syntax_facts: tuple[object, ...]
    cfg_states: dict[tuple[str, int, int], str]


def _rust_lsp_declarations(
    client: _RustLsp,
    units: dict[str, object],
    uri_by_path: dict[str, str],
    syntax_facts: tuple[object, ...],
    cfg_states: dict[tuple[str, int, int], str],
) -> list[dict[str, object]]:
    """Collect flat declarations and preserve their Cargo cfg truth."""
    declared: list[dict[str, object]] = []
    for path in sorted(units):
        raw = client.result(
            "textDocument/documentSymbol",
            {"textDocument": {"uri": uri_by_path[path]}},
            timeout=30,
        )
        if not isinstance(raw, list):
            raise RuntimeError("rust-analyzer returned invalid document symbols")
        for item in raw:
            if "location" not in item:
                raise RuntimeError("Unexpected hierarchical Rust symbol protocol")
            end_line = item["location"]["range"]["end"]["line"] + 1
            candidates = [
                fact
                for fact in syntax_facts
                if fact.path == path
                and fact.name == item["name"]
                and fact.kind in {"FUNCTION", "METHOD"}
                and fact.end_line == end_line
            ]
            cfg_state = "ACTIVE"
            if item["kind"] in (6, 12):
                cfg_state = (
                    cfg_states[(path, candidates[0].start_byte, candidates[0].end_byte)]
                    if candidates
                    else "UNKNOWN"
                )
            declared.append(
                {
                    "path": path,
                    "symbol": item["name"],
                    "container": item.get("containerName", ""),
                    "kind": item["kind"],
                    "range": item["location"]["range"],
                    "binding_proof": "UNKNOWN",
                    "cfg_state": cfg_state,
                }
            )
    return declared


def _rust_lsp_definition(
    client: _RustLsp,
    uri: str,
    location: dict[str, int],
    retry_first: bool,
) -> tuple[object, bool]:
    """Resolve one active call and retry only the first workspace-index miss."""
    params = {"textDocument": {"uri": uri}, "position": location}
    raw = client.result("textDocument/definition", params, timeout=30)
    if raw or not retry_first:
        return raw, False
    for _ in range(15):
        time.sleep(0.1)
        raw = client.result("textDocument/definition", params, timeout=30)
        if raw:
            break
    return raw, False


def _rust_definition_target(
    target: dict[str, object],
    stage: Path,
    known: set[str],
    declared: list[dict[str, object]],
) -> dict[str, object] | None:
    """Map one LSP location to a declaration inside the authorized snapshot."""
    uri = urlsplit(str(target["uri"]))
    if uri.scheme != "file" or uri.netloc not in ("", "localhost"):
        return None
    source = Path(url2pathname(uri.path))
    if not source.is_relative_to(stage):
        return None
    path = source.relative_to(stage).as_posix()
    if path not in known:
        return None
    target_pos = target["range"]["start"]
    matching = [
        item
        for item in declared
        if item["path"] == path and _range_contains(item["range"], target_pos)
    ]
    if not matching:
        return None
    return min(
        matching,
        key=lambda item: (
            item["range"]["end"]["line"] - item["range"]["start"]["line"],
            item["range"]["end"]["character"] - item["range"]["start"]["character"],
        ),
    )


def _rust_lsp_calls(
    client: _RustLsp,
    units: dict[str, object],
    uri_by_path: dict[str, str],
    stage: Path,
    declared: list[dict[str, object]],
    syntax_facts: tuple[object, ...],
    cfg_states: dict[tuple[str, int, int], str],
) -> list[dict[str, object]]:
    """Resolve active Rust calls while retaining inactive and unknown cfg sites."""
    calls: list[dict[str, object]] = []
    known = set(units)
    first_unresolved = True
    facts = (
        fact
        for fact in syntax_facts
        if fact.kind == "CALL" and fact.raw_kind == "call_expression"
    )
    for fact in facts:
        source = units[fact.path].source
        snippet = source.encode("utf-8")[fact.start_byte : fact.end_byte].decode(
            "utf-8"
        )
        candidate = re.search(
            r"\b([A-Za-z_][A-Za-z_0-9]*)\s*(?=(?:::<[^>]*>)?\s*\()",
            snippet,
        )
        if candidate is None:
            continue
        prefix = (
            source.encode("utf-8")[: fact.start_byte].decode("utf-8")
            + snippet[: candidate.start(1)]
        )
        line = prefix.count("\n")
        character = len(prefix.rsplit("\n", 1)[-1].encode("utf-16-le")) // 2
        location = {"line": line, "character": character}
        cfg_state = cfg_states[(fact.path, fact.start_byte, fact.end_byte)]
        raw_target: object = []
        if cfg_state == "ACTIVE":
            raw_target, first_unresolved = _rust_lsp_definition(
                client, uri_by_path[fact.path], location, first_unresolved
            )
        if isinstance(raw_target, dict):
            raw_target = [raw_target]
        if raw_target is None:
            raw_target = []
        if not isinstance(raw_target, list):
            raise RuntimeError("Invalid Rust definition LSP response")
        targets = [
            resolved
            for target in raw_target
            if (resolved := _rust_definition_target(target, stage, known, declared))
            is not None
        ]
        callers = [
            item
            for item in declared
            if item["path"] == fact.path
            and item["kind"] in (6, 12)
            and _range_contains(item["range"], location)
        ]
        caller = (
            min(
                callers,
                key=lambda item: (
                    item["range"]["end"]["line"] - item["range"]["start"]["line"]
                ),
            )
            if callers
            else None
        )
        calls.append(
            {
                "path": fact.path,
                "line": line + 1,
                "name": candidate.group(1),
                "caller": f"{caller['container']}::{caller['symbol']}"
                if caller and caller["container"]
                else caller["symbol"]
                if caller
                else "",
                "target": f"{targets[0]['container']}::{targets[0]['symbol']}"
                if len(targets) == 1 and targets[0]["container"]
                else targets[0]["symbol"]
                if len(targets) == 1
                else "",
                "target_path": targets[0]["path"] if len(targets) == 1 else "",
                "binding_proof": "MUST"
                if len(targets) == 1 and cfg_state == "ACTIVE"
                else "UNKNOWN",
                "execution_proof": "UNKNOWN",
                "cfg_state": cfg_state,
            }
        )
    return calls


def _observe_rust_lsp(
    result: dict[str, object],
    units: dict[str, object],
    workspace: RustWorkspaceContext,
) -> dict[str, object]:
    """Run the bounded LSP phase after Cargo and cfg evidence are verified."""
    uri_by_path = {path: (workspace.stage / path).resolve().as_uri() for path in units}
    client = _RustLsp(
        workspace.toolchain.analyzer, workspace.root, workspace.environment
    )
    try:
        client.result(
            "initialize",
            {
                "processId": os.getpid(),
                "rootUri": workspace.root.resolve().as_uri(),
                "capabilities": {
                    "textDocument": {
                        "definition": {},
                        "documentSymbol": {},
                        "hover": {},
                    },
                    "workspace": {},
                },
                "initializationOptions": {
                    "cargo": {
                        "buildScripts": {"enable": False},
                        "features": list(result["features"]),
                    },
                    "procMacro": {"enable": False},
                },
            },
            timeout=30,
        )
        client.send("initialized", {}, request=False)
        for path, unit in sorted(units.items()):
            client.send(
                "textDocument/didOpen",
                {
                    "textDocument": {
                        "uri": uri_by_path[path],
                        "languageId": "rust",
                        "version": 1,
                        "text": unit.source,
                    }
                },
                request=False,
            )
        declared = _rust_lsp_declarations(
            client, units, uri_by_path, workspace.syntax_facts, workspace.cfg_states
        )
        calls = _rust_lsp_calls(
            client,
            units,
            uri_by_path,
            workspace.stage,
            declared,
            workspace.syntax_facts,
            workspace.cfg_states,
        )
    except (TimeoutError, queue.Empty):
        return {**result, "status": "UNKNOWN_ANALYZER_TIMEOUT"}
    finally:
        client.close()
    return {
        **result,
        "status": "RUST_SEMANTIC_VERIFIED",
        "compiler_version": workspace.toolchain.compiler_version,
        "analyzer_version": workspace.analyzer_version,
        "package_count": workspace.package_count,
        "declarations": tuple(declared),
        "calls": tuple(calls),
        "binding_proof": "MUST"
        if any(call["binding_proof"] == "MUST" for call in calls)
        else "UNKNOWN",
    }


def _observe_rust_workspace(
    result: dict[str, object],
    snapshot: RepositoryAnalysisSnapshot,
    units: dict[str, object],
    configs: dict[str, str],
    root_manifest: str,
    toolchain: RustToolchain,
) -> dict[str, object]:
    """Stage the snapshot, validate Cargo, and delegate verified LSP analysis."""
    with tempfile.TemporaryDirectory(prefix="rqg-rust-semantic-") as temporary:
        stage = Path(temporary)
        staged_files = {
            **{key: value.source for key, value in units.items()},
            **configs,
        }
        for path, content in sorted(staged_files.items()):
            destination = stage / path
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(content, encoding="utf-8")
        root = (stage / root_manifest).parent
        environment = dict(os.environ)
        environment.update(
            CARGO_NET_OFFLINE="true",
            CARGO_HOME=str(stage / "cargo-home"),
            CARGO_TARGET_DIR=str(stage / "target"),
            RUSTUP_AUTO_INSTALL="0",
            CARGO=toolchain.cargo,
            RUSTC=toolchain.rustc,
        )
        features = tuple(result["features"])
        metadata_command = [
            toolchain.cargo,
            "metadata",
            "--format-version",
            "1",
            "--offline",
        ]
        if features:
            metadata_command.extend(("--features", ",".join(features)))
        metadata = run_bounded_command(
            tuple(metadata_command), cwd=root, timeout=30, env=environment
        )
        if metadata.returncode != 0:
            return {
                **result,
                "status": "CARGO_METADATA_FAILURE",
                "diagnostics": metadata.stderr[:4000],
            }
        metadata_payload = json.loads(metadata.stdout)
        packages = metadata_payload["packages"]
        package_ids = {
            package["id"]: Path(package["manifest_path"]).parent
            for package in packages
            if Path(package["manifest_path"]).is_relative_to(stage)
        }
        package_features = {
            package_ids[node["id"]].relative_to(stage).as_posix(): frozenset(
                node["features"]
            )
            for node in metadata_payload["resolve"]["nodes"]
            if node["id"] in package_ids
        }
        target_cfg_result = run_bounded_command(
            (toolchain.rustc, "--print", "cfg"), timeout=10, env=environment
        )
        if target_cfg_result.returncode != 0:
            return {**result, "status": "UNKNOWN_TOOLCHAIN_UNAVAILABLE"}
        target_cfg: set[tuple[str, str | None]] = set()
        for line in target_cfg_result.stdout.splitlines():
            comparison = re.fullmatch(r'([A-Za-z_][A-Za-z_0-9]*)="(.*)"', line)
            target_cfg.add(
                (comparison.group(1), comparison.group(2))
                if comparison
                else (line, None)
            )
        cfg_states = _rust_cfg_states(units, package_features, frozenset(target_cfg))
        syntax_facts = tuple(
            fact for fact in project_source_syntax(snapshot) if fact.language == "rust"
        )
        checked = [toolchain.cargo, "check", "--offline", "--all-targets"]
        if (root / "Cargo.lock").is_file():
            checked.append("--locked")
        if features:
            checked.extend(("--features", ",".join(features)))
        built = run_bounded_command(
            tuple(checked), cwd=root, timeout=90, env=environment
        )
        if built.returncode != 0:
            return {
                **result,
                "status": "RUST_BUILD_REPORTED_FAILURE",
                "diagnostics": built.stderr[:4000],
                "returncode": built.returncode,
                "compiler_version": toolchain.compiler_version,
            }
        analyzer_version = run_bounded_command(
            (toolchain.analyzer, "--version"), timeout=10
        ).stdout.strip()
        workspace = RustWorkspaceContext(
            stage,
            root,
            environment,
            toolchain,
            analyzer_version,
            len(package_ids),
            syntax_facts,
            cfg_states,
        )
        return _observe_rust_lsp(result, units, workspace)


def observe_rust_semantics(
    snapshot: RepositoryAnalysisSnapshot,
    trusted_compile: bool = False,
    features: tuple[str, ...] = (),
) -> dict[str, object]:
    """Resolve Cargo-selected Rust symbols with rust-analyzer and rustc evidence.

    Args:
        snapshot: One immutable owner of the Rust sources and Cargo manifests.
        trusted_compile: Explicit opt-in to Cargo checking and analyzer execution.
        features: Explicit crate features; default follows Cargo default features.

    Returns:
        Native compiler/analyzer evidence. Unverified dynamic execution, external
        definitions, and unsupported macros remain UNKNOWN rather than fabricated.

    Raises:
        ValueError: Invalid source path, manifest contract, or Cargo feature.
        RuntimeError: The RQG-owned LSP protocol or analyzer crashes unexpectedly.
    """
    units = {
        path: unit
        for path, unit in (
            snapshot.language_units | snapshot.syntax_candidate_units
        ).items()
        if unit.language == "rust"
    }
    sources = tuple(
        (path, hashlib.sha256(unit.source.encode("utf-8")).hexdigest())
        for path, unit in sorted(units.items())
    )
    configs = {
        path: data
        for path, data in snapshot.native_project_configs.items()
        if PurePosixPath(path).name in {"Cargo.toml", "Cargo.lock"}
    }
    result: dict[str, object] = {
        "status": "NOT_MEASURED",
        "provider": "cargo-rust-analyzer-lsp",
        "snapshot": snapshot.label,
        "sources": sources,
        "manifest_digests": tuple(
            (path, hashlib.sha256(content.encode("utf-8")).hexdigest())
            for path, content in sorted(configs.items())
        ),
        "features": features,
        "declarations": (),
        "calls": (),
        "binding_proof": "UNKNOWN",
        "dynamic_dispatch_proof": "UNKNOWN",
        "macro_expansion_proof": "UNKNOWN",
    }
    if not sources:
        return result
    for path in (*units, *configs):
        pure = PurePosixPath(path)
        if (
            pure.is_absolute()
            or ".." in pure.parts
            or pure.as_posix() != path
            or "\\" in path
        ):
            raise ValueError(f"Invalid Rust Snapshot source path: {path}")
    if any(not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9-]*", value) for value in features):
        raise ValueError("Invalid Cargo feature")
    if not trusted_compile:
        return {**result, "status": "UNKNOWN_NOT_AUTHORIZED"}
    if snapshot.label not in {"WORKTREE", "DIRECTORY", "FIXTURE"}:
        return {**result, "status": "NOT_MEASURED_REVISION"}
    manifests = sorted(path for path in configs if path.endswith("Cargo.toml"))
    if not manifests:
        return {**result, "status": "UNKNOWN_NO_MANIFEST"}
    root_manifest = min(manifests, key=lambda item: (item.count("/"), item))
    cargo, rustc, analyzer = (
        shutil.which(tool) for tool in ("cargo", "rustc", "rust-analyzer")
    )
    if not cargo or not rustc or not analyzer:
        return {**result, "status": "UNKNOWN_TOOLCHAIN_UNAVAILABLE"}
    version = run_bounded_command((rustc, "--version"), timeout=10)
    if version.returncode != 0:
        return {**result, "status": "UNKNOWN_TOOLCHAIN_UNAVAILABLE"}
    toolchain = RustToolchain(cargo, rustc, analyzer, version.stdout.strip())
    return _observe_rust_workspace(
        result,
        snapshot,
        units,
        configs,
        root_manifest,
        toolchain,
    )
