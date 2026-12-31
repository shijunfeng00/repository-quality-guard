"""Join existing boolean coercion Findings to exact native call and value evidence."""

from __future__ import annotations

import ast
from collections import defaultdict
from concurrent.futures import Future
from contextlib import nullcontext
from dataclasses import replace
import hashlib
import logging
import shutil
from typing import Any, NamedTuple

from .analysis_snapshot import RepositoryAnalysisSnapshot
from .config import get_graph_cli_executable
from .evidence_lookup import (
    GraphQueryResult,
    GraphSessionUnusableError,
    graph_session,
    query_graph,
    query_python_flows,
)
from .local_material import (
    load_local_material,
    local_material_path,
    local_rule_revision,
    save_local_material,
)
from .model import Finding
from .native_schema_references import native_query_root

_LOG = logging.getLogger(__name__)


def _builtin_bool_boundary(dispatch: dict[str, Any]) -> dict[str, Any] | None:
    """Accept a unique, proven external identity from exhaustive dispatch."""
    boundaries = dispatch["boundaries"]
    if dispatch["coverage"] != "exhaustive" or dispatch["outcome"] != "complete":
        return None
    if dispatch["candidates"] or len(boundaries) != 1:
        return None
    boundary = boundaries[0]
    if boundary["proof"] != "proven" or boundary["kind"] != "external":
        return None
    external = boundary["external_identity"] or {}
    target = boundary["target"] or {}
    if external:
        return (
            boundary
            if (external["owner_fqn"], external["member"]) == ("builtins", "bool")
            else None
        )
    return (
        boundary
        if (
            target.get("source_path") == "bifrost-unmaterialized-external"
            and target.get("declaration_segments") == ["builtins", "bool"]
        )
        else None
    )


def _receipts(
    result: GraphQueryResult, path: str, digest: str
) -> dict[int, dict[str, object]]:
    """Match native call actuals to the same procedure's exact formal reads."""
    native = result.coverage.get("native_semantics")
    if not isinstance(native, dict) or native.get("source_sha256") != digest:
        return {}
    flow_by_id = {row["procedure_wire_id"]: row for row in result.records}
    calls = {}
    ambiguous = set()
    for procedure in native["procedures"]:
        identity = procedure["identity"]
        if not identity["snapshot_match"] or identity["source_sha256"] != digest:
            continue
        flow = flow_by_id.get(identity["procedure_wire_id"])
        if flow is None:
            continue
        for call in procedure["calls"]:
            source = call["source"]
            boundary = _builtin_bool_boundary(call["dispatch"])
            arguments = call["arguments"]
            if (
                not source
                or source["source_path"] != path
                or boundary is None
                or len(arguments) != 1
            ):
                continue
            actual = arguments[0]
            if actual["keyword"] is not None or actual["expansion"] != "direct":
                continue
            parameters = [
                row
                for row in flow.get("incoming_parameters", ())
                if actual["value_id"] in row["exact_read_values"]
            ]
            if len(parameters) != 1:
                continue
            offset = source["source_range"]["start_byte"]
            if offset in calls:
                ambiguous.add(offset)
            calls[offset] = {
                "call_site_id": call["call_site_id"],
                "procedure_wire_id": identity["procedure_wire_id"],
                "source": source,
                "source_sha256": digest,
                "source_snapshot_sha256": result.snapshot["sha256"],
                "provider_run_sha256": result.provider_run["sha256"],
                "formal": parameters[0],
                "actual": actual,
                "external_dispatch": boundary,
            }
    return {offset: row for offset, row in calls.items() if offset not in ambiguous}


def attach_native_boolean_calls(
    snapshot: RepositoryAnalysisSnapshot,
    findings: list[Finding],
    preloaded: dict[str, GraphQueryResult] | None = None,
) -> tuple[str, ...]:
    """Attach exact native witnesses without changing the existing rule verdict.

    Args:
        snapshot: Immutable source bytes and query root for this audit.
        findings: Existing findings, updated in place when the receipt is exact.
        preloaded: Source-bound Graph results already obtained during this audit.

    Returns:
        Coverage notices when an invoked native backend cannot answer.
    """
    selected = defaultdict(list)
    for index, item in enumerate(findings):
        if item.code == "QG033" and "formal_candidate" in item.evidence:
            if item.path in snapshot.units:
                selected[item.path].append(index)
    if not selected or shutil.which(get_graph_cli_executable()) is None:
        return ()
    if not snapshot.captured_revision and snapshot.label not in {
        "DIRECTORY",
        "WORKTREE",
        "INDEX",
    }:
        return ()

    notes = []
    cache = preloaded or {}
    session = graph_session if any(path not in cache for path in selected) else None
    with (
        native_query_root(snapshot) as root,
        session(root) if session else nullcontext(),
    ):
        for path, indices in sorted(selected.items()):
            source = snapshot.units[path].source.encode()
            if (root / path).read_bytes() != source:
                raise ValueError(f"Native boolean call source changed: {path}")
            digest = hashlib.sha256(source).hexdigest()
            try:
                result = cache.get(path) or query_graph(
                    root,
                    "flow-state",
                    file=path,
                    language="python",
                )
            except RuntimeError as exc:
                notes.append(f"QG033 native call evidence unavailable: {exc}")
                break
            if result.query_failed:
                notes.append(f"QG033 native call query failed or stopped: {path}")
                continue
            if not result.snapshot.get("sha256") or not result.provider_run.get(
                "sha256"
            ):
                notes.append(
                    f"QG033 native call evidence has incomplete provenance: {path}"
                )
                continue
            receipts = _receipts(result, path, digest)
            alias_receipts = _alias_receipts(result, path, digest, source)
            line_offsets = [0]
            for line in source.split(b"\n"):
                line_offsets.append(line_offsets[-1] + len(line) + 1)
            for index in indices:
                item = findings[index]
                receipt = receipts.get(line_offsets[item.line - 1] + item.column - 1)
                if (
                    receipt
                    and receipt["formal"]["name"] == item.evidence["formal_candidate"]
                ):
                    findings[index] = replace(
                        item, evidence={**item.evidence, "native_boolean_call": receipt}
                    )
                else:
                    alias = alias_receipts.get(
                        line_offsets[item.line - 1] + item.column - 1
                    )
                    if alias and alias["operand"] == item.evidence["formal_candidate"]:
                        findings[index] = replace(
                            item,
                            evidence={
                                **item.evidence,
                                "native_boolean_alias_flow": alias,
                            },
                        )
    return tuple(notes)


def _transparent_identity_sources(expression: ast.expr | None) -> set[str] | None:
    """筛选可能经原生透明 Assignment 传递的名称；未知表达式保留查询。

    依据 Python semantic lowering 与 exact_local_value_alias_closure：调用、
    MemoryLoad、独立构造和 LanguageDefined 结果不传递参数同值身份；
    Name、条件表达式与短路运算的值分支可以传递，括号已由 AST 归一化。

    Args:
        expression: 已有快照中的赋值右侧表达式。

    Returns:
        可能透明传递的名称集合；空集合表示明确的身份边界，None 表示未知。
    """
    if isinstance(expression, ast.Name):
        return {expression.id}
    if isinstance(expression, ast.IfExp):
        operands = (expression.body, expression.orelse)
    elif isinstance(expression, ast.BoolOp):
        operands = expression.values
    elif isinstance(
        expression,
        (
            ast.Call,
            ast.Attribute,
            ast.Subscript,
            ast.Constant,
            ast.List,
            ast.Dict,
            ast.Set,
            ast.Tuple,
            ast.ListComp,
            ast.DictComp,
            ast.SetComp,
            ast.GeneratorExp,
            ast.Lambda,
            ast.BinOp,
            ast.UnaryOp,
            ast.Compare,
            ast.JoinedStr,
            ast.FormattedValue,
            ast.Await,
        ),
    ):
        return set()
    else:
        return None
    sources = set()
    for operand in operands:
        current = _transparent_identity_sources(operand)
        if current is None:
            return None
        sources.update(current)
    return sources


def _identity_blocked_locals(function, nodes, parents, parameters):
    """只排除所有本地绑定均无法进入原生参数同值证明的非形参名称。

    无序合并所有写入的必要来源；仅传播已明确阻断身份的名称。形参、
    未知写入和未定循环继续交给原生，不推导别名、控制流或 QG 正证。

    Args:
        function: 当前函数声明，用于核对跨作用域声明与赋值表达式。
        nodes: 已有函数体遍历器给出的直属节点。
        parents: 当前模块已有的 AST 父节点索引。
        parameters: 当前函数的显式形参名称。

    Returns:
        每种已知写入都经过身份边界的非形参名称集合。
    """
    dependencies = defaultdict(set)
    uncertain = set(parameters)
    for argument in (function.args.vararg, function.args.kwarg):
        if argument is not None:
            uncertain.add(argument.arg)
    for node in ast.walk(function):
        if isinstance(node, (ast.Global, ast.Nonlocal)):
            uncertain.update(node.names)
        elif isinstance(node, ast.NamedExpr) and isinstance(node.target, ast.Name):
            # 嵌套定义的默认值和装饰器仍可在外层绑定；保守保留全部同名候选。
            uncertain.add(node.target.id)
    for node in nodes:
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            parent = parents[node]
            simple_assignment = isinstance(node.ctx, ast.Store) and (
                isinstance(parent, ast.Assign)
                and len(parent.targets) == 1
                and parent.targets[0] is node
                or isinstance(parent, ast.AnnAssign)
                and parent.target is node
            )
            sources = (
                _transparent_identity_sources(parent.value)
                if simple_assignment
                else None
            )
            if sources is None:
                uncertain.add(node.id)
            else:
                dependencies[node.id].update(sources)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            uncertain.add(node.name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            uncertain.update(
                alias.asname or alias.name.split(".")[0] for alias in node.names
            )
        elif isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)):
            if node.name is not None:
                uncertain.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest is not None:
            uncertain.add(node.rest)
    pending = {
        name: sources for name, sources in dependencies.items() if name not in uncertain
    }
    blocked = set()
    while pending:
        settled = {name for name, sources in pending.items() if sources <= blocked}
        if not settled:
            break
        blocked.update(settled)
        for name in settled:
            del pending[name]
    return blocked


class _SourceSpan(NamedTuple):
    """Source coordinates only. Never send recursively nested call ASTs over IPC."""

    lineno: int
    col_offset: int
    end_lineno: int
    end_col_offset: int


def _coordinates(node):
    """Retain Python UTF-8 offsets for the owner's exact native join."""
    return _SourceSpan(
        node.lineno, node.col_offset, node.end_lineno, node.end_col_offset
    )


def _module_calls(module):
    """Collect possible bool aliases using only the current module's AST."""
    from .ast_utils import parent_nodes
    from .policy_common import all_parameters, direct_body_nodes
    from .state_boundary_rules import resolve_lexical_call_identity

    calls = []
    parents = parent_nodes(module.tree)
    for function in ast.walk(module.tree):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        parameters = {argument.arg for argument in all_parameters(function)}
        if not parameters:
            continue
        nodes = direct_body_nodes(function)
        identity_blocked = _identity_blocked_locals(
            function, nodes, parents, parameters
        )
        assigned = {
            n.id
            for n in nodes
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
        }
        calls.extend(
            (_coordinates(call), _coordinates(call.args[0]))
            for call in nodes
            if isinstance(call, ast.Call)
            and len(call.args) == 1
            and isinstance(call.args[0], ast.Name)
            and call.args[0].id in assigned
            and call.args[0].id not in identity_blocked
            and resolve_lexical_call_identity(
                call, module, parents, frozenset({"bool"})
            )
            == "builtins.bool"
        )
    return calls


def _source_calls(path, source, material):
    """Evaluate source-only candidates and publish their exact lexical spans.

    Args:
        path: Repository-relative Python source path.
        source: Complete captured source of the selected unit.
        material: Private content-addressed destination for these spans.

    Returns:
        Ordered candidate calls and arguments without native proof or findings.
    """
    from .facts import ModuleFacts
    from pathlib import Path

    tree = ast.parse(source, filename=path, type_comments=True)
    calls = _module_calls(
        ModuleFacts(path=Path(path), module="", source=source, tree=tree)
    )
    if material is not None:
        try:
            save_local_material(
                material,
                tuple((tuple(call), tuple(argument)) for call, argument in calls),
            )
        except OSError as error:
            _LOG.warning(
                "[QG] WARNING 布尔候选缓存写入失败，继续使用当前源码证据 %r: %r",
                path,
                error,
            )
    return calls


def submit_boolean_candidates(pool, snapshot, paths):
    """Overlap independent lexical candidates with native ownership queries.

    Args:
        pool: Current scan's CPU executor.
        snapshot: Source units shared with the native session.
        paths: Python paths in the current production or test pass.
    Returns:
        File futures for valid units, submitted largest first.
    """
    units = [
        snapshot.units[path]
        for path in paths
        if path in snapshot.units and snapshot.units[path].tree is not None
    ]
    revision = local_rule_revision(
        (
            "native_boolean_calls",
            "ast_utils",
            "facts",
            "lexical_scope_facts",
            "policy_common",
            "state_boundary_rules",
        )
    )
    futures = {}
    for unit in sorted(units, key=lambda u: len(u.source), reverse=True):
        try:
            material = local_material_path(
                "local-boolean-candidates-v1",
                (revision, unit.path, hashlib.sha256(unit.source.encode()).digest()),
            )
        except (OSError, RuntimeError):
            material = None
        stored = load_local_material(material) if material is not None else None
        if stored is None or not all(
            isinstance(pair, tuple)
            and len(pair) == 2
            and all(
                isinstance(span, tuple)
                and len(span) == 4
                and all(type(position) is int for position in span)
                for span in pair
            )
            for pair in stored
        ):
            futures[unit.path] = pool.submit(
                _source_calls, unit.path, unit.source, material
            )
            continue
        result = Future()
        result.set_result(
            [(_SourceSpan(*call), _SourceSpan(*argument)) for call, argument in stored]
        )
        futures[unit.path] = result
    return futures


def _assigned_bool_arguments(snapshot, facts, config, pending):
    """Join lexical results in source order before issuing native proof requests."""
    from .policy_common import is_boundary_module

    selected = {}
    for module in facts:
        path = module.path.as_posix()
        if (
            module.tree is None
            or path not in snapshot.units
            or is_boundary_module(module.module, config.boundary_module_markers)
        ):
            continue
        calls = pending[path].result() if pending is not None else _module_calls(module)
        if calls:
            selected[path] = calls
    return selected


def _reaching_establishment(flow, actual, operand_span, path, digest):
    """Resolve a source-bound operand to its unique dominating establishment."""
    axes = ("binding_events", "reaching_relation", "dominance_relation")
    if not all(flow["binding_axes"].get(axis) for axis in axes):
        return None

    def same_source(event):
        """Verify a binding event against the current file and source digest.

        Args:
            event: A native binding event with a source path and checksum.

        Returns:
            Whether the event belongs to the analyzed file and exact bytes.
        """
        return event["source_path"] == path and event["source_sha256"] == digest

    events = flow["binding_events"]
    reads = [
        event
        for event in events
        if event["event_class"] == "read"
        and event["value_id"] == actual
        and same_source(event)
        and _native_span(event["source_range"]) == operand_span
    ]
    if len(reads) != 1:
        return None
    read = reads[0]["event"]
    relations = [r for r in flow["binding_relations"] if r["target_event"] == read]
    reaching = [r for r in relations if r["relation"] == "reaching"]
    if (
        len(reaching) != 1
        or not reaching[0]["axis_complete"]
        or reaching[0]["certainty"] != "exact"
    ):
        return None
    source_event = reaching[0]["source_event"]
    if not any(
        r["relation"] == "dominates"
        and r["axis_complete"]
        and r["certainty"] == "exact"
        and r["source_event"] == source_event
        for r in relations
    ):
        return None
    return next(
        (
            event
            for event in events
            if event["event"] == source_event
            and event["event_class"] == "establish"
            and same_source(event)
        ),
        None,
    )


def _alias_receipts(result, path, digest, source):
    """Publish exact formal-to-alias flow only with a proven builtin call target."""
    native = result.coverage.get("native_semantics")
    if not isinstance(native, dict) or native.get("source_sha256") != digest:
        return {}
    flows = {row["procedure_wire_id"]: row for row in result.records}
    receipts = {}
    ambiguous = set()
    for procedure in native["procedures"]:
        identity = procedure["identity"]
        if not identity["snapshot_match"] or identity["source_sha256"] != digest:
            continue
        flow = flows.get(identity["procedure_wire_id"])
        if flow is None:
            continue
        for call in procedure["calls"]:
            location = call["source"]
            boundary = _builtin_bool_boundary(call["dispatch"])
            arguments = call["arguments"]
            if (
                not location
                or location["source_path"] != path
                or boundary is None
                or len(arguments) != 1
                or arguments[0]["keyword"] is not None
                or arguments[0]["expansion"] != "direct"
            ):
                continue
            actual = arguments[0]
            start, end = _native_span(location["source_range"])
            reads = [
                row
                for row in flow["binding_events"]
                if row["event_class"] == "read"
                and row["value_id"] == actual["value_id"]
                and row["source_path"] == path
                and row["source_sha256"] == digest
                and start
                <= row["source_range"]["start_byte"]
                < row["source_range"]["end_byte"]
                <= end
            ]
            if len(reads) != 1:
                continue
            operand_span = _native_span(reads[0]["source_range"])
            try:
                operand = source[operand_span[0] : operand_span[1]].decode("utf-8")
            except UnicodeDecodeError:
                continue
            if not operand.isidentifier():
                continue
            establish = _reaching_establishment(
                flow, actual["value_id"], operand_span, path, digest
            )
            if establish is None:
                continue
            formals = [
                row
                for row in flow["incoming_parameters"]
                if establish["value_id"] in row["exact_read_values"]
            ]
            if (
                len(formals) != 1
                or actual["value_id"] in formals[0]["exact_read_values"]
            ):
                continue
            relations = [
                row
                for row in flow["binding_relations"]
                if row["source_event"] == establish["event"]
                and row["target_event"] == reads[0]["event"]
                and row["relation"] in {"reaching", "dominates"}
            ]
            if start in receipts:
                ambiguous.add(start)
            receipts[start] = {
                "call_site_id": call["call_site_id"],
                "procedure_wire_id": identity["procedure_wire_id"],
                "source": location,
                "source_sha256": digest,
                "source_snapshot_sha256": result.snapshot["sha256"],
                "provider_run_sha256": result.provider_run["sha256"],
                "operand": operand,
                "formal": formals[0],
                "actual": actual,
                "establish": establish,
                "read": reads[0],
                "binding_relations": relations,
                "external_dispatch": boundary,
            }
    return {offset: row for offset, row in receipts.items() if offset not in ambiguous}


def _native_span(source_range):
    """Return the exact byte interval of a native range."""
    return source_range["start_byte"], source_range["end_byte"]


def _bound_bool_origins(result, path, digest, unit, calls):
    """Join lexical call sites to exact native aliases or constant rebindings."""
    native = result.coverage.get("native_semantics")
    if not isinstance(native, dict) or native.get("source_sha256") != digest:
        return {}
    if not result.snapshot.get("sha256") or not result.provider_run.get("sha256"):
        return {}

    offsets = [0]
    for line in unit.source.encode().split(b"\n"):
        offsets.append(offsets[-1] + len(line) + 1)

    def span(node):
        """Translate an authored AST node to its absolute source byte range.

        Args:
            node: Parsed node with start and end offsets in this source unit.

        Returns:
            The half-open byte interval used to join native source ranges.
        """
        return (
            offsets[node.lineno - 1] + node.col_offset,
            offsets[node.end_lineno - 1] + node.end_col_offset,
        )

    by_span = {span(call): (call, operand) for call, operand in calls}
    assignments = {
        span(node.targets[0]): (node.targets[0].id, bool(node.value.value))
        for node in ast.walk(unit.tree)
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and isinstance(node.value, ast.Constant)
        and type(node.value.value) is int
        and node.value.value in (0, 1)
    }
    flows = {row["procedure_wire_id"]: row for row in result.records}
    proofs = {}
    seen = set()
    ambiguous = set()
    for procedure in native["procedures"]:
        identity = procedure["identity"]
        if not identity["snapshot_match"] or identity["source_sha256"] != digest:
            continue
        flow = flows.get(identity["procedure_wire_id"])
        if flow is None:
            continue
        for call in procedure["calls"]:
            loc = call.get("source")
            if not loc or loc["source_path"] != path:
                continue
            matched = by_span.get(_native_span(loc["source_range"]))
            if matched is None:
                continue
            node, operand = matched
            key = path, node.lineno, node.col_offset
            if key in seen:
                ambiguous.add(key)
            seen.add(key)
            args = call["arguments"]
            if (
                len(args) != 1
                or args[0]["keyword"] is not None
                or args[0]["expansion"] != "direct"
            ):
                continue
            establish = _reaching_establishment(
                flow, args[0]["value_id"], span(operand), path, digest
            )
            if establish is None:
                continue
            formals = flow["incoming_parameters"]
            matching = [
                row
                for row in formals
                if establish["value_id"] in row["exact_read_values"]
            ]
            if len(matching) == 1:
                proofs[key] = matching[0]["name"]
                continue
            assignment = assignments.get(_native_span(establish["source_range"]))
            if assignment is not None and any(
                row["name"] == assignment[0]
                and row["value_id"] == establish["binding_value_id"]
                for row in formals
            ):
                proofs[key] = assignment[1]
    return {key: value for key, value in proofs.items() if key not in ambiguous}


def parameter_flow_proofs(
    snapshot: RepositoryAnalysisSnapshot,
    facts,
    config,
    cache: dict[str, GraphQueryResult],
    pending=None,
) -> tuple[dict[tuple[str, int, int], str | bool], tuple[str, ...]]:
    """读取同源原生参数流，并把失败或未请求候选的覆盖缺口交给报告。

    Args:
        snapshot: 审计拥有的源码及原生查询根。
        facts: 用于筛选真实内置调用的已解析模块事实。
        config: 当前审计配置及边界模块规则。
        pending: 当前扫描已调度的词法候选任务。
        cache: 与既有布尔 Witness 附证共用的原生回应。

    Returns:
        按文件和调用位置索引的形参或常量正证，以及逐候选 UNKNOWN 说明。
        缺少正证不生成别名报警，也不隐去已请求查询的失败。
    """
    selected = _assigned_bool_arguments(snapshot, facts, config, pending)
    if not selected:
        return {}, ()
    proofs = {}
    notes = []
    handled = set()

    def unavailable(path, calls, reason):
        """记录实际候选位置；不依赖该候选是否已经产生 Finding。

        Args:
            path: 当前候选所属的源码相对路径。
            calls: 同文件内已经筛选出的真实 bool 调用。
            reason: 原生失败或未请求的实际原因。

        Returns:
            无返回值；追加报告说明并登记已处理文件。
        """
        notes.extend(
            f"QG033 原生参数流覆盖 UNKNOWN：{path}:{call.lineno}:{call.col_offset + 1}；{reason}"
            for call, _ in calls
        )
        handled.add(path)

    if shutil.which(get_graph_cli_executable()) is None:
        for path, calls in selected.items():
            unavailable(path, calls, "原生 CLI 不可用，本候选未请求")
        return proofs, tuple(notes)
    try:
        with (
            native_query_root(snapshot) as root,
            graph_session(root),
        ):
            paths = list(selected)
            pending_results = {}
            for position, (path, calls) in enumerate(selected.items()):
                unit = snapshot.units[path]
                source = unit.source.encode()
                digest = hashlib.sha256(source).hexdigest()
                if (root / path).read_bytes() != source:
                    raise ValueError(f"Native boolean call source changed: {path}")
                try:
                    if not pending_results:
                        pending_results = query_python_flows(
                            root, paths[position : position + 8]
                        )
                    result = pending_results.pop(path)
                except GraphSessionUnusableError as exc:
                    unavailable(path, calls, f"原生会话失败：{exc}")
                    for remaining, pending in selected.items():
                        if remaining not in handled:
                            unavailable(
                                remaining, pending, "原生会话已终止，本候选未请求"
                            )
                    break
                except RuntimeError as exc:
                    unavailable(path, calls, f"原生查询失败：{exc}")
                    continue
                if (root / path).read_bytes() != source:
                    raise ValueError(f"Native boolean call source changed: {path}")
                cache[path] = result
                if result.query_failed:
                    unavailable(
                        path, calls, f"原生查询失败或停止，状态为 {result.status}"
                    )
                    continue
                native = result.coverage.get("native_semantics")
                if (
                    not isinstance(native, dict)
                    or native.get("source_sha256") != digest
                    or not result.snapshot.get("sha256")
                    or not result.provider_run.get("sha256")
                ):
                    unavailable(path, calls, "原生参数流缺少本次源码与 Provider 身份")
                    continue
                proofs.update(_bound_bool_origins(result, path, digest, unit, calls))
                handled.add(path)
    except (OSError, RuntimeError) as exc:
        pending = [
            (path, calls) for path, calls in selected.items() if path not in handled
        ]
        for path, calls in pending:
            unavailable(path, calls, f"原生查询未完成：{exc}")
        if not pending:
            notes.append(f"QG033 原生参数流会话收尾失败：{exc}；已取得的同源正证保留")
    return proofs, tuple(notes)
