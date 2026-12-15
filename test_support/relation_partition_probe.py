"""Cross-check edits, removals, shadowing and inheritance against fresh graphs."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import os

from runtime.src.analysis_snapshot import directory_analysis_snapshot
from runtime.src.config import GuardConfig
from runtime.src.relation_graph import RepositoryRelationGraph
from runtime.src.source_call_contracts import (
    SourceBoundCallRule,
    source_bound_call_findings,
)


def exercise_partitions():
    """Observe work at the actual material, resolver and source-call boundaries."""
    with TemporaryDirectory() as directory:
        base = Path(directory)
        root = base / "project"
        root.mkdir()

        def write(name, text):
            (root / (name + ".py")).write_text(text)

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
        observations = []

        def check(label):
            rebound = set()
            original = RepositoryRelationGraph._resolve_expr

            def observe(graph, module, caller, expression):
                rebound.add(module)
                return original(graph, module, caller, expression)

            with patch.dict(
                os.environ, REPO_QUALITY_GUARD_CACHE_DIR=str(base / "warm")
            ):
                snapshot = directory_analysis_snapshot(root, GuardConfig())
                with patch.object(RepositoryRelationGraph, "_resolve_expr", observe):
                    current = RepositoryRelationGraph(snapshot)
                findings = source_bound_call_findings(snapshot)
            with patch.dict(os.environ, REPO_QUALITY_GUARD_CACHE_DIR=str(base / label)):
                fresh = directory_analysis_snapshot(root, GuardConfig())
                cold = RepositoryRelationGraph(fresh)
                expected = tuple(SourceBoundCallRule().evaluate(fresh))
            if (current.nodes, current.edges, current.topology_source, findings) != (
                cold.nodes,
                cold.edges,
                cold.topology_source,
                expected,
            ):
                raise AssertionError(f"cold parity: {label}")
            if not current.unresolved_source_calls("dynamic.run"):
                raise AssertionError("opaque callback became certain")
            observations.append(
                (
                    label,
                    sorted(current.collected_paths),
                    sorted(rebound),
                    sorted({f.path for f in findings if f.code == "QG209"}),
                    sum(edge.kind == "OVERRIDES" for edge in current.edges),
                )
            )

        check("initial")
        check("unchanged")
        write("lib", "def take(value): return value\n")
        write(
            "parent",
            "def data(): return 2\nclass Base:\n    def renamed(self): return data()\n",
        )
        check("two_edits")
        (root / "lib.py").rename(root / "other.py")
        (root / "parent.py").unlink()
        check("removal")
        write("public", "from other import take\n")
        check("reexport")
        write("lib", "def take(value=5): return value\n")
        check("previously_missing")
        write("client", "from public import take\ndef run(take): return take()\n")
        check("shadow")
        return observations
