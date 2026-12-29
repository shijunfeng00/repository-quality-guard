"""真实 RAG 转换及独立值域正反例。"""

from pathlib import Path


def conversion_sources():
    """提供固定源码与独立 QG033 位置预期。"""
    original = (
        Path(__file__).resolve().parents[1]
        / "cases/variable_context/rag-knowledge-graph-query.py.txt"
    ).read_text()
    yield (
        "rag.py",
        original,
        [("KnowledgeGraphQuery.fetch_chunks_by_pairs", 448, "builtins.int")],
    )
    yield (
        "rag.py",
        original.replace("set(int(x) for x in cids)", "set(x for x in cids)"),
        [],
    )
    source = """def text_nonempty(text: str):
    return bool(text)

def set_nonempty(values: set[str]):
    return bool(values)

def redundant(flag: bool):
    return bool(flag)

def converted(pairs):
    buckets = {}
    for key, raw in pairs:
        buckets.setdefault(key, []).append(int(raw))
    for key, values in buckets.items():
        result = list(int(value) for value in values)
        print(result)
"""
    yield (
        "sample.py",
        source,
        [("redundant", 8, "builtins.bool"), ("converted", 15, "builtins.int")],
    )
    for body in (
        source.replace("int(raw)", "raw"),
        source.replace(
            "    for key, values in buckets.items():",
            "    consume(buckets)\n    for key, values in buckets.items():",
        ),
        source.replace(
            "        result = list",
            '        values.append("external")\n        result = list',
        ),
        source.replace("def converted(pairs):", "def converted(pairs, int):"),
        source.replace(
            "    for key, values in buckets.items():",
            "    buckets = external()\n    for key, values in buckets.items():",
        ),
        source.replace(
            "    for key, values in buckets.items():",
            "    alias = buckets\n    for key, values in buckets.items():",
        ),
    ):
        yield "sample.py", body, [("redundant", 8, "builtins.bool")]
