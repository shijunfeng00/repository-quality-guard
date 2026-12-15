"""原生同值来源、跨过程值域和真实存储 Producer 的独立需求合同。"""

import ast
import hashlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from rqgtest import CaseConfig, TestCase

from runtime.src.analysis_snapshot import directory_analysis_snapshot
from runtime.src.config import GuardConfig
from runtime.src.evidence_lookup import query_graph
from runtime.src.evidence_parameters import local_default_contract_findings
from runtime.src.protocol_producer_contract import protocol_output_contracts
from runtime.src.relation_graph import RepositoryRelationGraph


class SourceForwardingPipelineCase(TestCase):
    """调用间真实值域的冷暖一致。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        SOURCE = """def owner():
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

        def source_pipeline():
            """真实源代码跨过程供参，并验证仅修改上游值时撤销旧结论。"""
            with TemporaryDirectory(prefix="rqg-forwarding-") as directory:
                root = Path(directory) / "src"
                root.mkdir()
                file = root / "case.py"
                file.write_text(SOURCE)

                def scan(cache):
                    with patch.dict(
                        os.environ, {"REPO_QUALITY_GUARD_CACHE_DIR": str(cache)}
                    ):
                        graph = RepositoryRelationGraph(
                            directory_analysis_snapshot(root, GuardConfig())
                        )
                        return local_default_contract_findings(graph)

                def keys(rows):
                    return sorted(
                        (row.symbol, row.evidence["semantic_review_kind"])
                        for row in rows
                        if row.code == "QG247"
                    )

                cache = Path(directory) / "warm"
                initial = scan(cache)
                warm = scan(cache)
                file.write_text(
                    SOURCE.replace('consume(relay("ok"))', "consume(relay(None))")
                )
                changed = scan(cache)
                return (
                    keys(initial),
                    keys(changed),
                    initial == warm,
                    changed == scan(Path(directory) / "cold"),
                )

        return source_pipeline

    def get_input_data(self):
        yield (), {}

    def get_output_data(self):
        yield (
            [
                ("mixed.consume", "unused_default"),
                ("owner.consume", "unreachable_none_guard"),
                ("owner.consume", "unused_default"),
            ],
            [("mixed.consume", "unused_default"), ("owner.consume", "unused_default")],
            True,
            True,
        )

    def equals(self, expected, actual):
        return expected == actual


class NativeScalarOriginPipelineCase(TestCase):
    """新编译的原生 provider 交付实际同值凭证。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_input_data(self):
        yield (), {}

    def equals(self, expected, actual):
        return expected == actual

    def get_enterpoint(self):
        NATIVE_SOURCE = """def stable():
    value = "ok"
    copied = value
    return copied


def changed(external):
    value = "ok"
    copied = value
    copied = external
    return copied
"""

        def native_pipeline():
            """真正通过 flow-state 及 Python 原生来源入口，验证复制与重绑的区别。"""
            with TemporaryDirectory(prefix="rqg-native-scalar-") as directory:
                root = Path(directory)
                (root / "case.py").write_text(NATIVE_SOURCE)
                answer = query_graph(
                    root, "flow-state", file="case.py", language="python"
                )
                graph = RepositoryRelationGraph(
                    directory_analysis_snapshot(root, GuardConfig())
                )
                reads = {
                    node.lineno: node
                    for node in ast.walk(graph.snapshot.units["case.py"].tree)
                    if isinstance(node, ast.Return)
                    for node in (node.value,)
                    if isinstance(node, ast.Name)
                }
                stable = graph.native_scalar_origins.lookup("case.py", reads[4])
                changed = graph.native_scalar_origins.lookup("case.py", reads[11])
                return (
                    not answer.query_failed,
                    bool(
                        stable
                        and isinstance(stable[0], ast.Constant)
                        and stable[0].value == "ok"
                        and stable[1]["witness_events"]
                    ),
                    changed is None,
                    any("scalar_value_origins" in row for row in answer.records),
                )

        return native_pipeline

    def get_output_data(self):
        yield (True, True, True, True)


class StorageProducerPipelineCase(TestCase):
    """原始语料和独立变化对照，保留外部协议开放边界。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_input_data(self):
        yield (), {}

    def equals(self, expected, actual):
        return expected == actual

    def get_enterpoint(self):
        ROOT = Path(__file__).resolve().parents[1]

        FIXTURES = ROOT / "test_support/fixtures/protocol_producer"

        def producer_sources():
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

        def producer_pipeline():
            """真实写入、投影和消费链；索引变化、投影变化和合法窗口不会被串联。"""
            with TemporaryDirectory(prefix="rqg-storage-producer-") as directory:
                root = Path(directory) / "src"
                for path, raw in producer_sources():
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

                def scan(cache):
                    with patch.dict(
                        os.environ, {"REPO_QUALITY_GUARD_CACHE_DIR": str(cache)}
                    ):
                        graph = RepositoryRelationGraph(
                            directory_analysis_snapshot(root, GuardConfig())
                        )
                        return protocol_output_contracts(graph, selected)

                cache = Path(directory) / "warm"
                initial = scan(cache)
                warm = scan(cache)
                row = initial[(path, 631, 31, "ts", "chunk_id")]
                original = (root / path).read_text()
                (root / path).write_text(
                    original.replace(
                        "bulk_index_docs(self.http, self.kg_index, batch)",
                        "bulk_index_docs(self.http, self.other_index, batch)",
                    )
                )
                changed = scan(cache)
                cold = scan(Path(directory) / "cold")
                (root / path).write_text(
                    original.replace(
                        '"_source": ["doc_id", "chunk_id", "doc_type", "head"',
                        '"_source": ["doc_id", "doc_type", "head"',
                    )
                )
                projection_changed = scan(cache)
                return (
                    len(initial),
                    row["projected_writer_common_fields"],
                    len(row["producer_writes"]),
                    row["default_expression"],
                    [item["condition"] for item in row["consumer_conditions"]],
                    row["business_obligation"],
                    initial == warm,
                    changed == cold,
                    not changed,
                    not projection_changed,
                )

        return producer_pipeline

    def get_output_data(self):
        yield (
            1,
            ["chunk_id", "doc_id", "doc_type"],
            2,
            "-1",
            ["did and cid >= 0"],
            "UNKNOWN_EXTERNAL_DATA_AND_EFFECTS",
            True,
            True,
            True,
            True,
        )
