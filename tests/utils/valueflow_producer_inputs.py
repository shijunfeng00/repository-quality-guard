"""Source fixtures and ordered production arguments for value-flow Cases."""

import ast
import hashlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from runtime.src.analysis_snapshot import directory_analysis_snapshot
from runtime.src.config import GuardConfig
from runtime.src.relation_graph import RepositoryRelationGraph


_FORWARDING_SOURCE = """def owner():
    def identity(value):
        return value
    def relay(value):
        return identity(value)
    def consume(value=None):
        if value is None:
            return "missing"
        return value
    consume(relay("ok"))


def mixed(external):
    def identity(value):
        return value
    def relay(value):
        return identity(value)
    def consume(value=None):
        if value is None:
            return "missing"
        return value
    consume(relay(external))
"""

_NATIVE_SOURCE = """def stable():
    value = "ok"
    copied = value
    return copied


def changed(external):
    value = "ok"
    copied = value
    copied = external
    return copied
"""

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "test_support/fixtures/protocol_producer"


def _graph(root):
    """Build a graph from the current fixture snapshot."""
    return RepositoryRelationGraph(directory_analysis_snapshot(root, GuardConfig()))


def _graph_input(root, cache, *args):
    """Keep the chosen cache active through the production invocation."""
    with patch.dict(os.environ, {"REPO_QUALITY_GUARD_CACHE_DIR": str(cache)}):
        yield (_graph(root), *args), {}


def forwarding_inputs():
    """Supply the unchanged and edited source across warm and fresh caches."""
    with TemporaryDirectory(prefix="rqg-forwarding-") as directory:
        root = Path(directory) / "src"
        root.mkdir()
        file = root / "case.py"
        file.write_text(_FORWARDING_SOURCE)
        cache = Path(directory) / "warm"

        yield from _graph_input(root, cache)
        yield from _graph_input(root, cache)
        file.write_text(
            _FORWARDING_SOURCE.replace('consume(relay("ok"))', "consume(relay(None))")
        )
        yield from _graph_input(root, cache)
        yield from _graph_input(root, Path(directory) / "cold")


def _native_root(directory):
    """Write the input shared by the flow-state and scalar-origin Cases."""
    root = Path(directory)
    (root / "case.py").write_text(_NATIVE_SOURCE)
    return root


def native_query_inputs():
    """Supply the native source to the flow-state query."""
    with TemporaryDirectory(prefix="rqg-native-scalar-") as directory:
        root = _native_root(directory)
        yield (root, "flow-state"), {"file": "case.py", "language": "python"}


def native_lookup_inputs():
    """Select the copied and rebound return reads from one graph."""
    with TemporaryDirectory(prefix="rqg-native-scalar-") as directory:
        graph = _graph(_native_root(directory))
        reads = {
            value.lineno: value
            for node in ast.walk(graph.snapshot.units["case.py"].tree)
            if isinstance(node, ast.Return)
            for value in (node.value,)
            if isinstance(value, ast.Name)
        }
        origins = graph.native_scalar_origins
        yield (origins, "case.py", reads[4]), {}
        yield (origins, "case.py", reads[11]), {}


def _producer_sources():
    """核对原 Git 语料身份；独立于运行时规则。"""
    paths = {
        "engine/knowledge_graph_query.py": (
            ROOT / "test_support/fixtures/outcome_guard/int_before.txt",
            "2271349cb9a36347f9a9cac6af2478cd4be677ec118c60b3005245e4362c2861",
        ),
        "engine/utils.py": (
            FIXTURES / "bulk_utils.txt",
            "20136bcac35e77d3c679a25d870eb0a64f2ab9c0884d14933c8af29835020a42",
        ),
        "engine/chunk_expander.py": (
            FIXTURES / "window_expander.txt",
            "96d9700c252fde28a5132bda6fed7745a9001e2985bc4d06b527c3cc118df5ea",
        ),
        "engine/engine.py": (
            FIXTURES / "window_consumer.txt",
            "3a9bed053d0d8aa5b07d3f51fb7cc6279be0b9c34da80b55316fc40c9a6bece1",
        ),
        "engine/query/file_query.py": (
            FIXTURES / "file_query.txt",
            "3ccbe71dd3ca5f3a507c136c276e5abb041d24cf38bd8ef3de96909bb90336d0",
        ),
    }
    for path, (artifact, digest) in paths.items():
        raw = artifact.read_bytes()
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("真实源码身份不一致: " + path)
        yield path, raw


def storage_producer_inputs():
    """Supply the original corpus and replay its two independent edits."""
    with TemporaryDirectory(prefix="rqg-storage-producer-") as directory:
        root = Path(directory) / "src"
        for path, raw in _producer_sources():
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
        path = "engine/knowledge_graph_query.py"
        selected = {
            path,
            "engine/chunk_expander.py",
            "engine/engine.py",
            "engine/query/file_query.py",
        }

        cache = Path(directory) / "warm"
        yield from _graph_input(root, cache, selected)
        yield from _graph_input(root, cache, selected)
        original = (root / path).read_text()
        (root / path).write_text(
            original.replace(
                "bulk_index_docs(self.http, self.kg_index, batch)",
                "bulk_index_docs(self.http, self.other_index, batch)",
            )
        )
        yield from _graph_input(root, cache, selected)
        yield from _graph_input(root, Path(directory) / "cold", selected)
        (root / path).write_text(
            original.replace(
                '"_source": ["doc_id", "chunk_id", "doc_type", "head"',
                '"_source": ["doc_id", "doc_type", "head"',
            )
        )
        yield from _graph_input(root, cache, selected)
