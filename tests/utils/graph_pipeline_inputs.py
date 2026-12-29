"""Source revisions and observation setup for the shared Graph pipeline."""

import hashlib
import json
import os
import sys
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from runtime.src import multilang
from runtime.src.analysis_snapshot import directory_analysis_snapshot
from runtime.src.config import GuardConfig
from runtime.src.relation_graph import RepositoryRelationGraph
from tests.utils.graph_analysis_work import observe_analysis_work


PARAMETER_SOURCE = """def owner(flag):
    def provide():
        if flag:
            return 'a'
        return 'b'
    def forward(value):
        return value
    def local(value=None):
        if value is None:
            return 'missing'
        return value
    local(provide())
    local(forward('a'))


def unknown(flag, external):
    def provide():
        if flag:
            return 'a'
    def local(value=None):
        if value is None:
            return 'missing'
        return value
    local(provide())
    local(external())


def mixed(flag):
    def provide():
        if flag:
            return 'a'
    def local(value=None):
        if value is None:
            return 'missing'
        return value
    local(provide())


def rebind():
    def local(value=None):
        value = None
        if value is None:
            return 'missing'
        return value
    local('a')


def dynamic():
    def produce():
        return 1
    def local(value=None):
        if value is None:
            return 'missing'
        return value
    vars()
    local(produce())
"""


def cache_path(path):
    """Keep the selected cache active while the runner measures each invocation."""
    return patch.dict(os.environ, {"REPO_QUALITY_GUARD_CACHE_DIR": str(path)})


def parameter_inputs():
    """Reuse a cache across one source edit, then open a fresh comparison cache."""
    with TemporaryDirectory(prefix="rqg-parameter-pipeline-") as directory:
        root = Path(directory) / "repo"
        root.mkdir()
        source = root / "source.py"
        source.write_text(PARAMETER_SOURCE)
        (root / "stable.py").write_text("def stable():\n    return 7\n")
        with observe_analysis_work():
            with cache_path(Path(directory) / "warm"):
                for _ in range(2):
                    yield (
                        (
                            RepositoryRelationGraph(
                                directory_analysis_snapshot(root, GuardConfig())
                            ),
                        ),
                        {},
                    )
                source.write_text(
                    PARAMETER_SOURCE.replace(
                        "    local(forward('a'))", "    local(None)\n    local()"
                    )
                )
                yield (
                    (
                        RepositoryRelationGraph(
                            directory_analysis_snapshot(root, GuardConfig())
                        ),
                    ),
                    {},
                )
            with cache_path(Path(directory) / "cold"):
                yield (
                    (
                        RepositoryRelationGraph(
                            directory_analysis_snapshot(root, GuardConfig())
                        ),
                    ),
                    {},
                )


def parameter_signature(rows):
    """Project diagnostic identity while retaining full rows for cache comparisons."""
    return sorted(
        (row.symbol, row.evidence["parameter"], row.evidence["semantic_review_kind"])
        for row in rows
        if row.code == "QG247"
    )


def typed_field_inputs():
    """Apply schema requiredness and field CFG changes between warm and cold scans."""
    with TemporaryDirectory(prefix="rqg-typed-field-") as directory:
        root = Path(directory) / "repo"
        root.mkdir()
        schema = root / "schema.py"
        schema.write_text(
            "from typing import TypedDict\nclass Record(TypedDict):\n    key: int\n"
        )
        (root / "reader.py").write_text(
            "from schema import Record\ndef read(record: Record):\n    return record.get('key', 0)\n"
        )
        field = root / "field.py"
        field.write_text(
            "class Model:\n    def __init__(self):\n        self.value = 1\n    def get(self):\n        return self.value\n"
        )
        (root / "other.py").write_text(
            "class Other:\n    def __init__(self):\n        self.other = 2\n    def get(self):\n        return self.other\n"
        )
        config = GuardConfig()
        with observe_analysis_work():
            with cache_path(Path(directory) / "warm"):
                for _ in range(2):
                    yield (
                        (
                            RepositoryRelationGraph(
                                directory_analysis_snapshot(root, config)
                            ),
                        ),
                        {"quality_config": config},
                    )
                schema.write_text(
                    "from typing import TypedDict\nclass Record(TypedDict, total=False):\n    key: int\n"
                )
                field.write_text(
                    "class Model:\n    def __init__(self):\n        pass\n    def get(self):\n        return self.value\n"
                )
                yield (
                    (
                        RepositoryRelationGraph(
                            directory_analysis_snapshot(root, config)
                        ),
                    ),
                    {"quality_config": config},
                )
            with cache_path(Path(directory) / "cold"):
                yield (
                    (
                        RepositoryRelationGraph(
                            directory_analysis_snapshot(root, config)
                        ),
                    ),
                    {"quality_config": config},
                )


def script_sources(root):
    """Build the original two projects and yield before and after the three-file delta."""
    for project in ("alpha", "beta"):
        (root / project).mkdir(parents=True)
        (root / project / "tsconfig.json").write_text("{}")
    duplicate = (
        "export function sample(x: number) {\n const y = x + 1;\n return y * 2;\n}\n"
    )
    giant = (
        "export function giant(x: number) {\n" + " x += 1;\n" * 501 + " return x;\n}\n"
    )
    (root / "alpha/a.ts").write_text(duplicate + giant)
    (root / "alpha/b.ts").write_text(duplicate)
    (root / "beta/b.ts").write_text("export function other() { return 3; }")
    yield
    (root / "alpha/b.ts").unlink()
    (root / "alpha/a.ts").write_text(
        duplicate
        + duplicate
        + giant.replace(" return x;", " x += 1;\n" * 25 + " return x;")
    )
    (root / "alpha/c.ts").write_text("export function newFunction() { return 9; }")
    yield


def script_batches():
    """Replay initial, warm, target and cold TypeScript-project facts."""
    with TemporaryDirectory(prefix="rqg-script-pipeline-") as directory:
        root = Path(directory) / "repo"
        revisions = script_sources(root)
        next(revisions)
        receipt = []
        SCRIPT_RECEIPTS.set(receipt)
        with cache_path(Path(directory) / "warm"):
            for _ in range(2):
                yield (
                    ([directory_analysis_snapshot(root, GuardConfig())],),
                    {
                        "graph_facts": False,
                        "work_receipts": receipt,
                    },
                )
            next(revisions)
            yield (
                ([directory_analysis_snapshot(root, GuardConfig())],),
                {
                    "graph_facts": False,
                    "work_receipts": receipt,
                },
            )
        with cache_path(Path(directory) / "cold"):
            yield (
                ([directory_analysis_snapshot(root, GuardConfig())],),
                {
                    "graph_facts": False,
                    "work_receipts": [],
                },
            )


SCRIPT_RECEIPTS = ContextVar("script_batch_receipts")
AGGREGATE_INSTANCE = ContextVar("script_aggregate_instance")


def script_facts():
    """Load captured compiler facts, expanding the giant function's repeated shape."""
    path = (
        Path(__file__).resolve().parents[1] / "fixtures/script_graph_batch_facts.json"
    )
    facts = json.loads(path.read_text())
    for stage in ("initial", "target"):
        for row in facts[stage]:
            for definition in row["definitions"]:
                if isinstance(definition["shape"], list):
                    prefix, repeat, count, suffix = definition["shape"]
                    definition["shape"] = prefix + repeat * count + suffix
    return facts


def script_fact_projection(rows):
    """Compare fixture semantics independently of the installed compiler executable."""
    return [
        {
            key: value
            for key, value in row.items()
            if key not in {"toolchain_id", "provider_version", "invocation_digest"}
        }
        for row in rows
    ]


def ordered_script_findings(rows):
    """Sort complete finding payloads by their diagnostic identity."""
    return sorted(
        (asdict(row) for row in rows),
        key=lambda row: (row["code"], row["path"], row["line"], row["symbol"]),
    )


@contextmanager
def observe_script_aggregate():
    """Expose the constructed receiver so the oracle can check its work counters."""
    constructor = multilang._ScriptAggregateIndex.__init__.__code__
    previous = sys.getprofile()
    token = AGGREGATE_INSTANCE.set(None)

    def capture(frame, event, argument):
        if event == "return" and frame.f_code is constructor:
            AGGREGATE_INSTANCE.set(frame.f_locals["self"])
        if previous is not None:
            previous(frame, event, argument)

    sys.setprofile(capture)
    try:
        yield
    finally:
        sys.setprofile(previous)
        AGGREGATE_INSTANCE.reset(token)


def script_aggregate_inputs():
    """Drive one real index through save, reload, update and fresh rebuild."""
    facts = script_facts()
    initial, target = facts["initial"], facts["target"]
    with TemporaryDirectory(prefix="rqg-script-aggregate-") as directory:
        root = Path(directory) / "repo"
        root.mkdir()
        with cache_path(Path(directory) / "warm"), observe_script_aggregate():
            yield (root, "base"), {}
            yield "update", (initial,), {}
            yield "duplicate_findings", (initial,), {}
            yield "save", (), {}
            base = deepcopy(AGGREGATE_INSTANCE.get())
            yield "__init__", (root, "base"), {}
            yield "update", (initial,), {}
            yield "duplicate_findings", (initial,), {}
            yield "__init__", (root, "base"), {}
            yield "update", (target,), {}
            yield "duplicate_findings", (target,), {}
            yield "delta_findings", (base,), {}
            yield "save", (), {}
            yield "__init__", (), {}
            yield "update", (target,), {}
            yield "duplicate_findings", (target,), {}


def script_growth_inputs():
    """Scan the original growth revisions with fresh parser and rule caches."""
    with TemporaryDirectory(prefix="rqg-script-growth-") as directory:
        root = Path(directory) / "repo"
        config = GuardConfig()
        revisions = script_sources(root)
        next(revisions)
        base = directory_analysis_snapshot(root, config)
        next(revisions)
        target = directory_analysis_snapshot(root, config)
        with cache_path(Path(directory) / "cold"):
            yield (target, config, base), {}


def script_coverage_input():
    """Build the snapshot and the observed and syntax-only compiler projections."""
    with TemporaryDirectory(prefix="rqg-script-coverage-") as directory:
        root = Path(directory) / "repo"
        for _ in script_sources(root):
            pass
        target = script_facts()["target"]
        snapshot = directory_analysis_snapshot(root, GuardConfig())
        syntax = [
            {
                "path": row["path"],
                "language": row["language"],
                "source_sha256": hashlib.sha256(
                    snapshot.language_units[row["path"]].source.encode()
                ).hexdigest(),
                "definitions": row["definitions"],
                "diagnostics": [],
            }
            for row in target
        ]
        yield snapshot, syntax, target
