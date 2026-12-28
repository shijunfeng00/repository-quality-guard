"""Prepare the original sequence of repository edits and isolate cache roots."""

from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from runtime.src.model import Finding
from runtime.src.relation_graph import RepositoryRelationGraph


GRAPH_EXPECTED = (
    (
        "initial",
        [
            "child.py",
            "client.py",
            "direct.py",
            "dynamic.py",
            "lib.py",
            "parent.py",
            "public.py",
            "unrelated.py",
        ],
        ["child", "client", "direct", "dynamic", "lib", "parent", "unrelated"],
        1,
    ),
    ("unchanged", [], [], 1),
    (
        "two_edits",
        ["lib.py", "parent.py"],
        ["child", "client", "direct", "lib", "parent"],
        0,
    ),
    ("removal", ["other.py"], ["child", "client", "direct", "other"], 0),
    ("reexport", ["public.py"], ["client"], 0),
    ("previously_missing", ["lib.py"], ["direct", "lib"], 0),
    ("shadow", ["client.py"], ["client"], 0),
)

# Both production QG209 entrances must return the same complete finding at the
# only positive revision. The original warm/cold probe recorded this evidence.
MISSING_ARGUMENT = Finding(
    code="QG209",
    severity="warning",
    confidence="medium",
    path="direct.py",
    line=2,
    column=20,
    symbol="lib.take",
    message="仓库内唯一源码函数声明与调用实参不匹配；运行时重绑定仍开放。",
    suggestion="核对真实入口与调用契约；本规则不证明动态派发封闭。",
    evidence={
        "kind": "UNIQUE_SOURCE_CALL",
        "capability": "SOURCE_UNIQUE_MODULE_DECLARATION_OPEN_RUNTIME",
        "dispatch": "OPEN_WORLD",
        "caller_sha256": "4e64a627a19c1c3ca8cf8aa638916642522e5bffde9d7787d9bfb776659c9f2b",
        "callee_sha256": "8acd5cd81c9c1e470dfd2020f4de13a9850e57e26fca2b22ebace9d6626171c5",
        "callee_path": "lib.py",
        "signature_conflict": "missing a required argument: 'value'",
    },
    source="source-bound-call-contract",
)


def partition_revisions():
    """Yield warm and cold cache locations for each original source revision."""
    with TemporaryDirectory() as directory:
        base = Path(directory)
        root = base / "project"
        root.mkdir()

        def write(name, source):
            (root / (name + ".py")).write_text(source, encoding="utf-8")

        write("lib", "def take(value=1): return value\n")
        write("public", "from lib import take\n")
        write("client", "from public import take\ndef run(): return take()\n")
        write("direct", "from lib import take\ndef call(): return take()\n")
        write("unrelated", "def stable(): return 2\ndef call(): return stable()\n")
        write(
            "parent",
            "def data(): return 1\nclass Base:\n    def run(self): return data()\n",
        )
        write(
            "child",
            "from parent import Base\nclass Derived(Base):\n    def run(self): return super().run()\n",
        )
        write("dynamic", "def run(cb): return cb()\n")

        def revision(label):
            return root, base / "warm", base / label

        yield revision("initial")
        yield revision("unchanged")
        write("lib", "def take(value): return value\n")
        write(
            "parent",
            "def data(): return 2\nclass Base:\n    def renamed(self): return data()\n",
        )
        yield revision("two_edits")
        (root / "lib.py").rename(root / "other.py")
        (root / "parent.py").unlink()
        yield revision("removal")
        write("public", "from other import take\n")
        yield revision("reexport")
        write("lib", "def take(value=5): return value\n")
        yield revision("previously_missing")
        write("client", "from public import take\ndef run(take): return take()\n")
        yield revision("shadow")


relation_rebindings = ContextVar("relation_rebindings")


@contextmanager
def observe_graph_resolution():
    """Record module work while the runner invokes the real warm graph constructor."""
    rebound = set()
    original = RepositoryRelationGraph._resolve_expr

    def observe(graph, module, caller, expression):
        rebound.add(module)
        return original(graph, module, caller, expression)

    token = relation_rebindings.set(rebound)
    try:
        with patch.object(RepositoryRelationGraph, "_resolve_expr", observe):
            yield
    finally:
        relation_rebindings.reset(token)
