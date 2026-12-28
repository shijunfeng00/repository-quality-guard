"""Public Evidence cases with exact source and independently specified flow anchors."""

import hashlib
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

_ROOT = Path(__file__).resolve().parents[2]
_FIXTURES = _ROOT / "test_support" / "fixtures"
_RAG_PARAMETERS = "core/infra_parse_route.py"
_RAG_GRAPH = "engine/knowledge_graph_query.py"
_RAG_SHA = {
    _RAG_PARAMETERS: "e08b3b1b58bb5dd1d2357245af3045c5f5921fa287c6ff24c60381866e8d7481",
    _RAG_GRAPH: "2271349cb9a36347f9a9cac6af2478cd4be677ec118c60b3005245e4362c2861",
}

_SHADOW = b"""def owner(value: int):
    def shadow(value: str):
        return value
    def capture():
        return value
    value = 5
    return value

def unrelated(value: bytes):
    return value
"""

_BRANCH = b"""def branch(flag, initial, alternative):
    item = initial
    if flag:
        item = alternative
    copy = item
    return copy
"""

_CALLS = b"""def produce(flag):
    if flag:
        return 7
    return 9

def consume(item):
    return item

def entry(flag, callback):
    token = produce(flag)
    callback(token)
    consume(token)
    return token
"""


def _fixture(path):
    if path == _RAG_PARAMETERS:
        return (_FIXTURES / "default_contract" / "rag.py.txt").read_bytes()
    return (
        _FIXTURES / "variable_context" / "rag-knowledge-graph-query.py.txt"
    ).read_bytes()


def _query_input(files, path, symbol, variable, *, direction="callees"):
    """Provide one source-bound invocation of the public Graph CLI."""
    with TemporaryDirectory(prefix="rqg-evidence-variable-") as directory:
        root = Path(directory)
        for name, source in files.items():
            destination = root / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(source)
        command = [
            sys.executable,
            str(_ROOT / "scripts/quality_guard.py"),
            "graph",
            "variable",
            "--repo",
            directory,
            "--file",
            path,
            "--symbol",
            symbol,
            "--variable",
            variable,
            "--direction",
            direction,
            "--depth",
            "4",
            "--json",
        ]
        yield (
            (command,),
            {"cwd": _ROOT, "capture_output": True, "text": True, "timeout": 120},
        )


def variable_query_inputs(query):
    """Supply the original fixture bytes and selectors for each case."""
    if query == "parameters":
        yield from _query_input(
            {_RAG_PARAMETERS: _fixture(_RAG_PARAMETERS)},
            _RAG_PARAMETERS,
            "update_task",
            "status",
            direction="both",
        )
    elif query == "local":
        yield from _query_input(
            {_RAG_GRAPH: _fixture(_RAG_GRAPH)},
            _RAG_GRAPH,
            "fetch_chunks_by_pairs",
            "by_doc",
        )
    elif query == "calls":
        yield from _query_input(
            {_RAG_GRAPH: _fixture(_RAG_GRAPH)},
            _RAG_GRAPH,
            "graph_candidates",
            "triples_hits",
        )
    elif query == "owners":
        for symbol in ("owner", "owner.shadow", "owner.capture"):
            yield from _query_input(
                {"sample.py": _SHADOW}, "sample.py", symbol, "value"
            )
    elif query == "branch":
        yield from _query_input({"sample.py": _BRANCH}, "sample.py", "branch", "copy")
    elif query == "call_branches":
        yield from _query_input(
            {"sample.py": _CALLS, "decoy.py": b"def produce(flag):\n    return -1\n"},
            "sample.py",
            "entry",
            "token",
        )
    else:
        raise ValueError(f"Unknown variable query fixture: {query}")


def variable_document(result):
    """Read the observed exit status and official JSON from one Graph invocation."""
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _source_span(raw, source):
    span = source["source_range"]
    return raw[span["start_byte"] : span["end_byte"]]


def _line(source):
    return source["source_range"]["start_line"]


def _binding(document, raw, name, kind):
    assert document["schema"] == "rqg.evidence.variable_context.v1"
    assert document["variable"] == name
    assert len(document["source_snapshot_sha256"]) == 64
    assert len(document["flow_provider_run"]["sha256"]) == 64
    assert document["target"]["source_sha256"] == hashlib.sha256(raw).hexdigest()
    assert len(document["bindings"]) == 1
    binding = document["bindings"][0]
    assert binding["kind"] == kind
    assert _source_span(raw, binding["source"]) == name.encode()
    assert {row["binding_value_id"] for row in binding["events"]} <= {
        binding["binding_value_id"]
    }
    return binding


def check_rag_parameters(result):
    raw = _fixture(_RAG_PARAMETERS)
    assert hashlib.sha256(raw).hexdigest() == _RAG_SHA[_RAG_PARAMETERS]
    binding = _binding(result, raw, "status", "parameter")
    assert _line(binding["source"]) == 230
    assert binding["declared_type"] == "Optional[str]"
    assert binding["incoming_parameter"]["ordinal"] == 1
    assert binding["incoming_parameter"]["value_id"] == binding["binding_value_id"]
    reads = [row for row in binding["events"] if row["event_class"] == "read"]
    assert [_line(row) for row in reads] == [255, 256]
    assert [_source_span(raw, row) for row in reads] == [b"status", b"status"]
    assert len({row["event"] for row in reads}) == 2
    source_calls = result["source_parameter_contract"]
    assert source_calls["evidence_authority"] == "SOURCE_LEXICAL_BINDING"
    assert source_calls["target"]["source_sha256"] == _RAG_SHA[_RAG_PARAMETERS]
    assert [row["span"]["line"] for row in source_calls["calls"]] == [
        343,
        352,
        384,
        403,
        412,
        422,
    ]
    assert all(
        next(
            param
            for param in row["binding"]["parameters"]
            if param["parameter"] == "status"
        )["binding"]
        == "explicit"
        for row in source_calls["calls"]
    )
    assert all(
        call["native_call_site"] is not None
        and call["native_call_site"]["dispatch_coverage"] == "open"
        and _source_span(raw, call).decode() == call["source"]
        for call in source_calls["calls"]
    )
    assert "native_caller_inventory_open" in result["open_reasons"]
    assert "incoming_parameter_value_flow_open" in result["open_reasons"]
    return True


def check_owner_isolation(result, symbol, observed):
    """Compare the independent owner queries while retaining the outer wire ID."""
    if symbol == "owner":
        binding = _binding(result, _SHADOW, "value", "parameter")
        assert binding["declared_type"] == "int"
        assert _line(binding["source"]) == 1
        assert {
            _line(row) for row in binding["events"] if row["event_class"] == "read"
        } == {7}
        assert "parameter_rebinding" in result["open_reasons"]
        observed["owner_wire_id"] = result["target"]["procedure_wire_id"]
    elif symbol == "owner.shadow":
        # The same-named parameter in the nested owner has its own declaration and read.
        inner = _binding(result, _SHADOW, "value", "parameter")
        assert _line(inner["source"]) == 2
        assert {
            _line(row) for row in inner["events"] if row["event_class"] == "read"
        } == {3}
        assert result["target"]["procedure_wire_id"] != observed["owner_wire_id"]
    else:
        assert symbol == "owner.capture"
        assert "capture_coverage_open" in result["open_reasons"]
    return True


def check_rag_local(result):
    raw = _fixture(_RAG_GRAPH)
    assert hashlib.sha256(raw).hexdigest() == _RAG_SHA[_RAG_GRAPH]
    binding = _binding(result, raw, "by_doc", "local")
    assert _line(binding["source"]) == 437
    events = {row["event"]: row for row in binding["origin_events"]}
    related = {
        (_line(events[row["source_event"]]), _line(events[row["target_event"]]))
        for row in binding["origin_relations"]
        if row["relation"] == "reaching"
    }
    assert {(437, 444), (437, 447)} <= related
    assert any(
        _source_span(raw, row["source"]) == b"int(cid)"
        for row in result["native_calls"]
    )
    assert any(
        gap["capability"] == "deferred_execution"
        and _line(gap["source"]) == 448
        and _source_span(raw, gap["source"]) == b"(int(x) for x in cids)"
        for gap in result["source_gaps"]
    )
    assert "binding_flow_axes_open" in result["open_reasons"]
    assert "call_dispatch_open" in result["open_reasons"]
    return True


def check_branch_alias(result):
    binding = _binding(result, _BRANCH, "copy", "local")
    events = {row["event"]: row for row in binding["origin_events"]}
    direct_inputs = [
        edge
        for edge in binding["assignment_inputs"]
        if events[edge["establish_event"]]["binding_value_id"]
        == binding["binding_value_id"]
    ]
    assert len(direct_inputs) == 1
    input_edge = direct_inputs[0]
    assert _source_span(_BRANCH, events[input_edge["read_event"]]) == b"item"
    assert events[input_edge["establish_event"]]["value_id"] == input_edge["value_id"]
    branch_definitions = {
        _line(events[row["source_event"]])
        for row in binding["origin_relations"]
        if row["relation"] == "reaching"
        and row["target_event"] == input_edge["read_event"]
    }
    assert branch_definitions == {2, 4}
    assert all(
        row["certainty"] != "exact"
        for row in binding["origin_relations"]
        if row["relation"] == "reaching"
        and row["target_event"] == input_edge["read_event"]
    )
    return True


def check_rag_calls(result):
    raw = _fixture(_RAG_GRAPH)
    assert hashlib.sha256(raw).hexdigest() == _RAG_SHA[_RAG_GRAPH]
    binding = _binding(result, raw, "triples_hits", "local")
    assert {
        _line(row) for row in binding["events"] if row["event_class"] == "read"
    } >= {621, 625}
    producer = next(
        row
        for row in result["native_calls"]
        if _source_span(raw, row["source"]).startswith(b"self.search_triples_by_nodes(")
    )
    assert _line(producer["source"]) == 620
    assert producer["matching_result_value_ids"]
    assert any(
        row["event_class"] == "establish"
        and row["value_id"] in producer["matching_result_value_ids"]
        for row in binding["events"]
    )
    candidate = producer["dispatch"]["candidates"][0]
    assert (
        candidate["target"]["source"]["declaration_segments"][-1]
        == "search_triples_by_nodes"
    )
    assert (
        candidate["declaration"]["qualified_name"]
        == "engine.knowledge_graph_query.KnowledgeGraphQuery.search_triples_by_nodes"
    )
    assert candidate["proof"] == "proven"
    assert any(
        _line(event["return_source"]) == 402
        and event["callee"]["source_sha256"] == _RAG_SHA[_RAG_GRAPH]
        for event in candidate["callee_return_events"]
    )
    assert producer["dispatch"]["coverage"] == "open"
    return True


def check_call_branches(result):
    binding = _binding(result, _CALLS, "token", "local")
    calls = {_line(row["source"]): row for row in result["native_calls"]}
    producer = calls[10]
    assert producer["matching_result_value_ids"] == [
        row["value_id"]
        for row in binding["events"]
        if row["event_class"] == "establish"
    ]
    assert {
        row["target"]["source"]["source_path"]
        for row in producer["dispatch"]["candidates"]
    } == {"sample.py"}
    branch_bodies = {
        _source_span(_CALLS, event["return_source"])
        for row in producer["dispatch"]["candidates"]
        for event in row["callee_return_events"]
    }
    assert branch_bodies == {b"return 7", b"return 9"}
    branch_sources = {
        _source_span(_CALLS, event)
        for event in result["indexed_calls"]["outgoing"]["return_sources"]
        if event["call_range"]["start_line"] == 10
    }
    assert branch_sources == {b"7", b"9"}
    callback, consumer = calls[11], calls[12]
    assert callback["dispatch"]["coverage"] == "open"
    assert not callback["dispatch"]["candidates"]
    consumer_value = consumer["matching_actuals"][0]["value_id"]
    assert consumer_value in {
        row["value_id"] for row in binding["events"] if row["event_class"] == "read"
    }
    assert any(
        mapping["actual"]["value_id"] == consumer_value
        and mapping["formal"]["port"] == {"kind": "parameter", "ordinal": 0}
        for row in consumer["dispatch"]["candidates"]
        for group in row["call_bindings"]["bindings"]
        for mapping in group.get("mappings", ())
    )
    assert {_line(row["source"]) for row in result["local_return_observations"]} == {13}
    return True
