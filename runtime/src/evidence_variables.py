"""Source-bound variable context projected from native Graph facts."""

from __future__ import annotations

import ast
import hashlib
import json
from collections import defaultdict
from functools import partial
from pathlib import Path

from .source_call_contracts import python_source_span, source_function_signature


def _span(source_range):
    """Return the byte boundaries carried by a native source range."""
    return source_range["start_byte"], source_range["end_byte"]


def _source_span(raw_lines, location):
    """Convert line and column positions into source byte boundaries."""
    return {
        "start_byte": raw_lines[location["line"] - 1] + location["column"] - 1,
        "end_byte": raw_lines[location["end_line"] - 1] + location["end_column"] - 1,
        "start_line": location["line"],
        "end_line": location["end_line"],
    }


def _line_offsets(raw):
    """Index the starting byte offset of every source line."""
    offsets = [0]
    offsets.extend(index + 1 for index, byte in enumerate(raw) if byte == 10)
    return offsets


def matches_declaration(source, declaration):
    """Match an exact span or the named JS/TS body inside an export declaration.

    Args:
        source: 变量来源记录。
        declaration: 原生声明记录。

    Returns:
        源范围或导出声明体与目标匹配时为真。
    """
    span = source["source_range"]
    if span in declaration["source_ranges"]:
        return True
    return (
        declaration.get("language") in {"typescript", "javascript"}
        and source["declaration_segments"][1:] == declaration["qualified_name_segments"]
        and any(
            outer["start_byte"] < span["start_byte"]
            and outer["end_byte"] == span["end_byte"]
            for outer in declaration["source_ranges"]
        )
    )


def _procedure(procedures, indexed, symbol, line, path):
    """Select a single native procedure by declaration identity or lexical extent."""
    matches = []
    for row in procedures:
        identity = row["identity"]
        source = identity["source"]
        if not identity["snapshot_match"] or source["source_path"] != path:
            continue
        source_range = source["source_range"]
        if indexed is not None and symbol:
            if row["kind"] not in {"lambda", "initializer"} and matches_declaration(
                source, indexed
            ):
                matches.append(row)
            continue
        if line and not source_range["start_line"] <= line <= source_range["end_line"]:
            continue
        segments = source["declaration_segments"][1:]
        if symbol and (
            not segments
            or row["kind"] in {"lambda", "initializer"}
            or symbol
            not in {
                segments[-1],
                ".".join(segments),
                ".".join((*Path(path).with_suffix("").parts, *segments)),
            }
        ):
            continue
        matches.append(row)
    if line and not symbol and matches:
        minimum = min(
            end - start
            for start, end in (
                _span(row["identity"]["source"]["source_range"]) for row in matches
            )
        )
        matches = [
            row
            for row in matches
            if row["identity"]["source"]["source_range"]["end_byte"]
            - row["identity"]["source"]["source_range"]["start_byte"]
            == minimum
        ]
    if len(matches) > 1:
        raise ValueError("原生变量目标不唯一，请用完整 --symbol 和 --line 限定")
    return matches[0] if matches else None


def _python_signature(raw, source_range):
    """Only project written annotations from the byte-matched declaration."""
    try:
        source = raw.decode("utf-8")
        tree = ast.parse(source)
    except (UnicodeDecodeError, SyntaxError):
        return {}, None
    offsets = _line_offsets(raw)
    start, end = _span(source_range)
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if _span(_source_span(offsets, python_source_span(node))) != (start, end):
            continue
        signature = source_function_signature(node)
        return {
            name: ast.get_source_segment(source, param.annotation)
            if isinstance(param.annotation, ast.AST)
            else None
            for name, param in signature.parameters.items()
        }, f"({ast.unparse(node.args)})" + (
            f" -> {ast.unparse(node.returns)}" if node.returns else ""
        )
    return {}, None


def _bindings(flow, path, digest, raw, name, annotations, depth):
    """Join arena-local event IDs and the provider's reaching/alias witnesses."""
    selected = {
        row["binding_value_id"]: row
        for row in flow.get("binding_declarations", ())
        if row["source"]
        and row["source"]["source_path"] == path
        and (
            row["name"] == name
            if row["name"] is not None
            else raw[slice(*_span(row["source"]["source_range"]))]
            == name.encode("utf-8")
        )
    }
    formals = {row["value_id"]: row for row in flow.get("incoming_parameters", ())}
    events = {
        row["event"]: row
        for row in flow.get("binding_events", ())
        if row["source_path"] == path and row["source_sha256"] == digest
    }
    read_by_value = defaultdict(list)
    by_target = defaultdict(list)
    for event in events.values():
        if event["event_class"] == "read":
            read_by_value[event["value_id"]].append(event)
    for relation in flow.get("binding_relations", ()):
        if relation["source_event"] in events and relation["target_event"] in events:
            by_target[relation["target_event"]].append(relation)

    result = []
    relevant_values = set()
    for ident, declaration in selected.items():
        parameter = formals.get(ident)
        selected_events = [
            event for event in events.values() if event["binding_value_id"] == ident
        ]
        support = {event["event"]: event for event in selected_events}
        origin_links = []
        known_links = set()
        pending = selected_events
        for _ in range(depth):
            next_pending = {}
            for event in pending:
                event_id = event["event"]
                relations = [
                    relation
                    for relation in by_target[event_id]
                    if relation["relation"] in {"reaching", "dominates"}
                ]
                origin_links.extend(relations)
                next_pending.update(
                    (origin["event"], origin)
                    for relation in relations
                    if (origin := events[relation["source_event"]])["event"]
                    not in support
                )
                if event["event_class"] != "establish":
                    continue
                aliases = read_by_value[event["value_id"]]
                if len(aliases) != 1:
                    continue
                alias = aliases[0]
                known_links.add((alias["event"], event_id, event["value_id"]))
                if alias["event"] not in support:
                    next_pending[alias["event"]] = alias
            support.update(next_pending)
            pending = next_pending.values()
            if not pending:
                break
        relevant_values.update(event["value_id"] for event in support.values())
        relevant_values.add(ident)
        result.append(
            {
                **declaration,
                "declared_type": annotations.get(name),
                "incoming_parameter": parameter,
                "events": selected_events,
                "origin_events": list(support.values()),
                "origin_relations": origin_links,
                "assignment_inputs": [
                    {
                        "read_event": read,
                        "establish_event": establish,
                        "value_id": value,
                    }
                    for read, establish, value in sorted(known_links)
                ],
                "origin_frontier_open": bool(pending),
            }
        )
    return result, relevant_values


def _body_returns(callee, formal):
    """Read source-bound return events from the native bound callee's body."""
    identity = formal["procedure"]
    if callee is None or callee["identity"] != identity:
        return []
    if formal["port"]["kind"] != "normal_return":
        return []
    evidence = {row["evidence_id"]: row for row in callee["evidence"]}
    mappings = {
        row["source_mapping_id"]: row["source"] for row in callee["source_mappings"]
    }
    return [
        {
            "return_event": event,
            "return_source": mappings[event["source_mapping_id"]],
            "proof": evidence[event["evidence_id"]],
            "callee": identity,
            "coverage": "BODY_EVENT_ONLY",
        }
        for event in callee["execution_events"]
        if event["kind"] == "procedure_return"
        and event["source_mapping_id"] in mappings
        and event["evidence_id"] in evidence
    ]


def _call_context(native, procedure, values, indexed_declarations, depth, max_edges):
    """Project bounded native calls and proven return bindings for selected values."""
    procedures = {
        row["identity"]["procedure_wire_id"]: row
        for row in native["procedures"]
        if row["identity"]["snapshot_match"]
    }
    signatures = defaultdict(list)
    for row in indexed_declarations:
        if row["kind"] in {"function", "method"}:
            for source_range in row["source_ranges"]:
                signatures[(row["source_path"], _span(source_range))].append(row)
    by_value = defaultdict(list)
    for call in procedure["calls"]:
        if not call["source"]:
            continue
        arguments = {row["value_id"] for row in call["arguments"]}
        results = set(call["normal_results"])
        receiver = {call["receiver_value_id"]} - {None}
        inputs = arguments | receiver
        for value in inputs | results:
            by_value[value].append((call, inputs, results))

    context = []
    frontier = values
    seen_values = set(values)
    matches_by_call = {}
    for distance in range(depth):
        next_frontier = set()
        for value in sorted(frontier):
            for call, inputs, results in by_value[value]:
                site = call["call_site_id"]
                if site not in matches_by_call:
                    matches_by_call[site] = (call, distance)
                # Existing native ports connect a result to a downstream receiver
                # or argument, and a consumed input to its producing call result.
                next_frontier.update(inputs if value in results else results)
        frontier = next_frontier - seen_values
        seen_values.update(frontier)
        if not frontier:
            break

    for call, distance in matches_by_call.values():
        actuals = [row for row in call["arguments"] if row["value_id"] in seen_values]
        results = [row for row in call["normal_results"] if row in seen_values]
        candidates = []
        for candidate in call["dispatch"].get("candidates", ()):
            target = candidate["target"]
            if not target["snapshot_match"]:
                continue
            source = target["source"]
            indexed = signatures.get(
                (source["source_path"], _span(source["source_range"])), ()
            )
            bindings = candidate["call_bindings"]
            native_returns = []
            return_bindings = (
                bindings.get("bindings") or ()
                if results and candidate["proof"] == "proven"
                else ()
            )
            for binding in return_bindings:
                if binding["kind"] != "normal_return":
                    continue
                result = binding["result"]
                relation = binding["relation"]
                if (
                    result["procedure"] == procedure["identity"]
                    and result["value_id"] in results
                    and relation["proven"]
                    and relation["complete"]
                ):
                    native_returns.extend(
                        _body_returns(
                            procedures.get(target["procedure_wire_id"]),
                            binding["formal"],
                        )
                    )
            candidates.append(
                {
                    **candidate,
                    "declaration": indexed[0] if len(indexed) == 1 else None,
                    "callee_return_events": native_returns,
                }
            )
        context.append(
            {
                "call_site_id": call["call_site_id"],
                "caller": procedure["identity"],
                "source": call["source"],
                "matching_actuals": actuals,
                "matching_result_value_ids": results,
                "matching_receiver_value_id": call["receiver_value_id"]
                if call["receiver_value_id"] in seen_values
                else None,
                "port_distance": distance,
                "dispatch": {**call["dispatch"], "candidates": candidates},
            }
        )
    truncated = len(context) > max_edges or any(
        call["call_site_id"] not in matches_by_call
        for value in frontier
        for call, _, _ in by_value[value]
    )
    return context[:max_edges], truncated


def _indexed_calls(repository, target, calls, parsed, snapshot):
    """Query indexed calls for the selected declaration within the same snapshot."""
    from .evidence_lookup import query_graph

    if target is None or target["kind"] not in {"function", "method"}:
        return {}
    directions = {
        "both": ("incoming", "outgoing"),
        "callers": ("incoming",),
        "callees": ("outgoing",),
    }
    selected_spans = {_span(call["source"]["source_range"]) for call in calls}
    contexts = {}
    for direction in directions[parsed.direction]:
        result = query_graph(
            repository,
            "calls",
            target_id=target["declaration_id"],
            file=target["source_path"],
            direction=direction,
            max_files=parsed.max_edges if direction == "incoming" else None,
            max_sites=parsed.max_edges,
        )
        if result.snapshot["sha256"] != snapshot:
            raise RuntimeError("变量与调用证据的源码快照不一致")
        records = [
            row
            for row in result.records
            if row.get("source_sha256")
            and (
                direction == "incoming"
                or (
                    row["source_path"] == target["source_path"]
                    and _span(row["call_range"]) in selected_spans
                )
            )
        ]
        contexts[direction] = {
            "provider_run": result.provider_run,
            "status": result.status,
            "query_failed": result.query_failed,
            "target_coverage": result.coverage.get("target_coverage", []),
            "entry_coverage": result.coverage.get("entry_coverage", []),
            "diagnostics": list(result.diagnostics),
            "calls": records,
            "return_sources": [
                row
                for row in result.coverage.get("return_sources", ())
                if row["snapshot_match"]
                and (
                    direction == "incoming"
                    or _span(row["call_range"]) in selected_spans
                )
            ],
        }
    return contexts


def _source_call_context(
    repository, declarations, native, procedure, raw, path, max_edges
):
    """Join local source call sites to uniquely matching native observations."""
    from .evidence_parameters import source_parameter_document

    source = procedure["identity"]["source"]
    segments = source["declaration_segments"]
    if len(segments) < 2 or procedure["kind"] != "local_function":
        return None
    contract = source_parameter_document(
        repository,
        declarations,
        symbol=segments[-1],
        file=path,
        line=source["source_range"]["start_line"],
        max_calls=max_edges,
        nested_only=True,
    )
    if not contract:
        return None
    offsets = _line_offsets(raw)
    if _source_span(offsets, contract["target"]["span"]) != source["source_range"]:
        return None
    observations = defaultdict(list)
    for caller in native["procedures"]:
        identity = caller["identity"]
        if not identity["snapshot_match"]:
            continue
        for call in caller["calls"]:
            if call["source"] and call["source"]["source_path"] == path:
                observations[_span(call["source"]["source_range"])].append(
                    {
                        "caller": identity,
                        "call_site_id": call["call_site_id"],
                        "arguments": call["arguments"],
                        "dispatch_coverage": call["dispatch"].get("coverage"),
                    }
                )
    for row in contract["calls"]:
        row["source_range"] = _source_span(offsets, row["span"])
        matching = observations[_span(row["source_range"])]
        row["native_call_site"] = matching[0] if len(matching) == 1 else None
    return contract


def _local_returns(procedure, mappings, bindings, values):
    """Identify returns that consume selected values or their source-bound reads."""
    reads = [
        event
        for binding in bindings
        for event in binding["events"]
        if event["event_class"] == "read"
    ]
    observations = []
    for event in procedure["execution_events"]:
        if event["kind"] != "procedure_return":
            continue
        source = mappings.get(event["source_mapping_id"])
        if source is None:
            continue
        start, end = _span(source["source_range"])
        enclosed = [
            read
            for read in reads
            if read["source_path"] == source["source_path"]
            and start <= read["source_range"]["start_byte"]
            and read["source_range"]["end_byte"] <= end
        ]
        direct = event["detail"]["value_id"] in values
        if direct or enclosed:
            observations.append(
                {
                    **event,
                    "source": source,
                    "exact_return_value_id": direct,
                    "reads_in_return_source": enclosed,
                }
            )
    return observations


def _source_gaps(procedure, mappings, path, raw, max_edges):
    """Expose anchored capture and deferred-body gaps in the selected procedure."""
    rows = []
    for gap in procedure["gaps"]:
        if gap["capability"] not in {
            "captures",
            "deferred_execution",
            "generator_suspension",
        }:
            continue
        source = mappings.get(gap["source_mapping_id"])
        if source is None or source["source_path"] != path:
            continue
        start, end = _span(source["source_range"])
        rows.append(
            {
                **gap,
                "source": source,
                "excerpt": raw[start : min(end, start + 240)].decode(
                    "utf-8", errors="replace"
                ),
            }
        )
        if len(rows) == max_edges:
            break
    return rows


class _ScopedFlowUnavailable(Exception):
    """An indexed procedure cannot cover the requested evidence."""


def _query_procedure_flow(
    repository, owner, snapshot, *, parameter_ports=False, parameter_read_at=None
):
    """Load the validated Flow row for one indexed declaration."""
    from .evidence_lookup import query_graph

    result = query_graph(
        repository,
        "flow-state",
        file=owner["source_path"],
        target_id=owner["declaration_id"],
        parameter_ports=parameter_ports,
        parameter_read_at=parameter_read_at,
    )
    if result.snapshot.get("sha256") != snapshot:
        raise RuntimeError("变量与声明查询的源码快照不一致")
    native = result.coverage.get("native_semantics") or {}
    if result.query_failed or len(result.records) != 1:
        raise _ScopedFlowUnavailable
    wire_id = result.records[0]["procedure_wire_id"]
    matches = [
        row
        for row in native.get("procedures", ())
        if row["identity"]["procedure_wire_id"] == wire_id
        and row["identity"]["snapshot_match"]
        and row["identity"]["source"]["source_path"] == owner["source_path"]
        and matches_declaration(row["identity"]["source"], owner)
        and row["kind"] not in {"lambda", "initializer"}
    ]
    if len(matches) != 1:
        raise _ScopedFlowUnavailable
    return result


def render_variable_context(parsed, repository, declarations, indexed, path):
    """Render one bounded public Evidence response from source-verified Graph records.

    Args:
        parsed: Validated command options including direction and evidence bounds.
        repository: Repository root used for indexed and native queries.
        declarations: Source-bound declaration query result.
        indexed: Selected indexed declaration, if one was found.
        path: Repository-relative target source path.

    Returns:
        Evidence response preserving native identities, coverage and open reasons.
    """
    from .evidence_lookup import query_graph

    if path is None:
        raise ValueError("变量查询目标未解析，请使用 --file 与 --line 或 --symbol")
    try:
        if (
            indexed is None
            or indexed["kind"] not in {"function", "method"}
            or indexed["source_path"] != path
            or declarations.coverage.get("workspace", {}).get("variable_procedure_flow")
            is not True
        ):
            raise _ScopedFlowUnavailable
        scoped = _query_procedure_flow(
            repository, indexed, declarations.snapshot["sha256"]
        )
        return _render_variable_flow(
            parsed, repository, declarations, indexed, path, scoped, scoped_flow=True
        )
    except _ScopedFlowUnavailable:
        result = query_graph(repository, "flow-state", file=path)
        return _render_variable_flow(
            parsed, repository, declarations, indexed, path, result
        )


def _render_variable_flow(
    parsed, repository, declarations, indexed, path, result, *, scoped_flow=False
):
    """Project Flow and assemble the source-bound cross-procedure evidence."""
    snapshot = declarations.snapshot["sha256"]
    if result.snapshot["sha256"] != snapshot:
        raise RuntimeError("变量与声明查询的源码快照不一致")
    document = {
        "schema": "rqg.evidence.variable_context.v1",
        "source_snapshot_sha256": snapshot,
        "variable": parsed.variable,
        "declaration_provider_run": declarations.provider_run,
        "flow_provider_run": result.provider_run,
        "flow_status": result.status,
        "target": None,
        "bindings": [],
        "native_calls": [],
        "indexed_calls": {},
        "open_reasons": [],
    }
    reasons = document["open_reasons"]
    native = result.coverage.get("native_semantics") or {}
    procedures = native.get("procedures", ())
    procedure = _procedure(procedures, indexed, parsed.symbol, parsed.line, path)
    if scoped_flow and (
        procedure is None
        or procedure["identity"]["procedure_wire_id"]
        != result.records[0]["procedure_wire_id"]
        or procedure["lexical_parent_id"] is not None
        or procedure["captures"]
        or (result.status == "COMPLETE" and len(procedures) > 1)
    ):
        raise _ScopedFlowUnavailable
    if result.query_failed:
        reasons.append("native_flow_query_stopped")
    elif procedure is None:
        reasons.append("native_procedure_unavailable")
    else:
        identity = procedure["identity"]
        source = identity["source"]
        raw = (repository / path).read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if digest != native.get("source_sha256") or digest != identity["source_sha256"]:
            raise RuntimeError("变量证据读取期间源码内容已改变")
        source_range = source["source_range"]
        target = next(
            (
                row
                for row in declarations.records
                if row["source_path"] == path
                and row["kind"] in {"function", "method"}
                and matches_declaration(source, row)
            ),
            None,
        )
        annotations, signature = (
            _python_signature(raw, source_range) if path.endswith(".py") else ({}, None)
        )
        if scoped_flow and target != indexed:
            raise _ScopedFlowUnavailable
        document["target"] = {
            **identity,
            "declaration": target,
            "signature": target["signature"] if target else signature,
            "lexical_parent_id": procedure["lexical_parent_id"],
        }
        flow = next(
            (
                row
                for row in result.records
                if row["procedure_wire_id"] == identity["procedure_wire_id"]
            ),
            {},
        )
        bindings, values = _bindings(
            flow, path, digest, raw, parsed.variable, annotations, parsed.depth
        )
        document["bindings"] = bindings
        document["binding_axes"] = flow.get("binding_axes", {})
        document["flow_incomplete_reasons"] = sorted(
            set(flow.get("incomplete_reasons", ()))
        )
        if not bindings:
            reasons.append("native_binding_unavailable")
        if len(bindings) > 1:
            reasons.append("multiple_source_bindings")
        if not all(
            document["binding_axes"].get(axis)
            for axis in (
                "binding_events",
                "reaching_relation",
                "dominance_relation",
            )
        ):
            reasons.append("binding_flow_axes_open")
        if any(row["origin_frontier_open"] for row in bindings):
            reasons.append("origin_budget_reached")
        for row in bindings:
            parameter = row["incoming_parameter"]
            if parameter is None:
                continue
            if any(
                event["event_class"] in {"establish", "kill"} for event in row["events"]
            ):
                reasons.append("parameter_rebinding")
            if any(
                event["event_class"] == "read"
                and event["value_id"] not in parameter["exact_read_values"]
                for event in row["events"]
            ):
                reasons.append("incoming_parameter_value_flow_open")
        if procedure["captures"] or any(
            gap["capability"] == "captures" for gap in procedure["gaps"]
        ):
            reasons.append("capture_coverage_open")
        mappings = {
            row["source_mapping_id"]: row["source"]
            for row in procedure["source_mappings"]
        }
        document["source_gaps"] = _source_gaps(
            procedure,
            mappings,
            path,
            raw,
            parsed.max_edges,
        )
        document["local_return_observations"] = _local_returns(
            procedure,
            mappings,
            bindings,
            values,
        )
        if parsed.direction != "callers":
            calls, truncated = _call_context(
                native,
                procedure,
                values,
                declarations.records,
                parsed.depth,
                parsed.max_edges,
            )
            document["native_calls"] = calls
            if truncated:
                reasons.append("call_context_budget_reached")
            if any(call["dispatch"].get("coverage") != "exhaustive" for call in calls):
                reasons.append("call_dispatch_open")
        document["indexed_calls"] = _indexed_calls(
            repository,
            target,
            document["native_calls"],
            parsed,
            snapshot,
        )
        if target is None and path.endswith(".py") and parsed.direction != "callees":
            source_calls = _source_call_context(
                repository, declarations, native, procedure, raw, path, parsed.max_edges
            )
            if source_calls is not None:
                document["source_parameter_contract"] = source_calls
            reasons.append("native_caller_inventory_open")
        if any(
            context["status"] != "COMPLETE"
            or any(
                row.get("caller_inventory") != "complete"
                for row in context["target_coverage"]
            )
            for direction, context in document["indexed_calls"].items()
            if direction == "incoming"
        ):
            reasons.append("native_caller_inventory_open")
    if document["bindings"]:
        from .evidence_trace import parameter_trace

        document["trace_depth"] = parsed.depth
        document["parameter_trace"] = parameter_trace(
            repository,
            target,
            document,
            parsed,
            snapshot,
            result,
            parameter_ports=declarations.coverage.get("workspace", {}).get(
                "parameter_ports"
            )
            is True,
            parameter_read_at=declarations.coverage.get("workspace", {}).get(
                "parameter_read_at"
            )
            is True,
            load_sibling_ports=(
                partial(
                    _query_procedure_flow,
                    repository,
                    snapshot=snapshot,
                    parameter_ports=True,
                )
                if scoped_flow
                else None
            ),
        )
    from .evidence_lookup import confirm_graph_snapshot

    if path.endswith(".py") and document["bindings"]:
        document["mapping_returns"] = _mapping_returns(repository, raw, document)
    confirm_graph_snapshot(repository, declarations)
    document["open_reasons"] = sorted(set(reasons))
    if parsed.json:
        return json.dumps(
            document, ensure_ascii=False
        ) + "\n", 2 if result.query_failed else 0
    if not parsed.full:
        from .evidence_summary import variable_summary

        return variable_summary(
            repository, document, parsed.max_edges
        ), 2 if result.query_failed else 0
    output = [
        "# 仓库证据 Trace（静态）",
        "",
        f"来源 `{path}` · SourceSnapshot=`{snapshot}`",
        "",
        "## 变量 / Flow 证据",
        "",
        f"变量 `{parsed.variable}` · 原生绑定 {len(document['bindings'])} 项",
        "",
        "**OPEN_WORLD** · 原生调用与局部值关系只覆盖下列已显示范围。",
        "",
        "```json",
        json.dumps(document, ensure_ascii=False, indent=2),
        "```",
    ]
    return "\n".join(output) + "\n", 2 if result.query_failed else 0


def _mapping_returns(repository, raw, document):
    """Join exact native assignment and return ranges without new Graph queries."""
    from .mapping_returns import return_shape

    outgoing = document["indexed_calls"].get("outgoing")
    if not outgoing or outgoing["query_failed"] or len(document["bindings"]) != 1:
        return []
    starts = {
        event["source_range"]["start_byte"]
        for event in document["bindings"][0]["events"]
        if event["event_class"] == "establish"
    }
    if not starts or not outgoing["return_sources"]:
        return []
    offsets = _line_offsets(raw)

    def bounds(node):
        """Convert UTF-8 AST coordinates to half-open native byte ranges.

        Args:
            node: Caller expression or assignment target in the parsed source.

        Returns:
            Start and exclusive end offsets used to match the native event.
        """
        return (
            offsets[node.lineno - 1] + node.col_offset,
            offsets[node.end_lineno - 1] + node.end_col_offset,
        )

    assigned = set()
    for node in ast.walk(ast.parse(raw)):
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.value, ast.Call)
        ):
            target = node.targets[0]
            if (
                isinstance(target, ast.Name)
                and bounds(target)[0] in starts
                and target.id == document["variable"]
            ):
                assigned.add(bounds(node.value))
    paths = {}
    results = []
    seen = set()
    for edge in outgoing["return_sources"]:
        call = _span(edge["call_range"])
        if (
            call not in assigned
            or not edge["snapshot_match"]
            or edge["dispatch_open"]
            or edge["port"] != "normal_return"
        ):
            continue
        path = edge["callee_path"]
        key = (call, edge["relation_callee_id"])
        if key in seen or not path.endswith(".py"):
            continue
        seen.add(key)
        if path not in paths:
            file = (repository / path).resolve()
            if not file.is_relative_to(repository.resolve()):
                continue
            content = file.read_bytes()
            if hashlib.sha256(content).hexdigest() != edge["callee_sha256"]:
                raise RuntimeError("变量查询期间生产者源码发生变化")
            paths[path] = ast.parse(content)
        for decl in paths[path].body:
            if (
                isinstance(decl, ast.FunctionDef)
                and decl.name == edge["callee_declaration_segments"][-1]
                and decl.lineno <= edge["return_range"]["start_line"] <= decl.end_lineno
            ):
                shape = return_shape(decl)
                if shape is not None:
                    results.append(
                        {
                            **shape,
                            "path": path,
                            "producer": decl.name,
                            "call_line": edge["call_range"]["start_line"],
                            "source_sha256": edge["callee_sha256"],
                        }
                    )
    return results
