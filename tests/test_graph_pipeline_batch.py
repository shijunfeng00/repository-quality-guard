"""共享 Graph 参数值域和脚本事实增量的独立需求合同。"""

import hashlib
import os
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from rqgtest import CaseConfig, TestCase

from runtime.src import evidence_parameters, field_must_flow, multilang, typed_consumers
from runtime.src.analysis_snapshot import directory_analysis_snapshot
from runtime.src.config import GuardConfig
from runtime.src.language_coverage import (
    language_coverage_rows,
    zero_config_native_capabilities,
)
from runtime.src.relation_graph import RepositoryRelationGraph, normalized_topology


class ParameterGraphPipelineCase(TestCase):
    """局部返回值域、实际 None 与未修改 owner 增量合同。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        _SOURCE = """def owner(flag):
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

        def _signature(rows):
            """只比较目标公开诊断的语义，保留全部证据字段用于冷暖对拍。"""
            return sorted(
                (
                    row.symbol,
                    row.evidence["parameter"],
                    row.evidence["semantic_review_kind"],
                )
                for row in rows
                if row.code == "QG247"
            )

        def parameter_pipeline():
            """在同一源码快照的 Graph 上运行实际参数合同并检查旧证据失效。"""
            with TemporaryDirectory(prefix="rqg-parameter-pipeline-") as directory:
                root = Path(directory) / "repo"
                root.mkdir()
                (root / "source.py").write_text(_SOURCE)
                (root / "stable.py").write_text("def stable():\n    return 7\n")
                cache = str(Path(directory) / "warm")
                calls = []
                original = evidence_parameters._evaluate_local_default_contracts

                def evaluate(graph, paths):
                    """记录实际访问的 owner，返回原生产实现的结果。"""
                    calls.append(sorted(paths))
                    return original(graph, paths)

                def scan(cache_dir):
                    """使用真实源码、真实关系图、真实缓存 owner。"""
                    with patch.dict(
                        os.environ, {"REPO_QUALITY_GUARD_CACHE_DIR": cache_dir}
                    ):
                        graph = RepositoryRelationGraph(
                            directory_analysis_snapshot(root, GuardConfig())
                        )
                        return evidence_parameters.local_default_contract_findings(
                            graph
                        )

                with patch.object(
                    evidence_parameters, "_evaluate_local_default_contracts", evaluate
                ):
                    first = scan(cache)
                    warm = scan(cache)
                    (root / "source.py").write_text(
                        _SOURCE.replace(
                            "    local(forward('a'))", "    local(None)\n    local()"
                        )
                    )
                    changed = scan(cache)
                    cold = scan(str(Path(directory) / "cold"))
                return (
                    _signature(first),
                    _signature(changed),
                    first == warm,
                    changed == cold,
                    calls,
                )

        return parameter_pipeline

    def get_input_data(self):
        yield (), {}

    def get_output_data(self):
        yield (
            [
                ("mixed.local", "value", "unused_default"),
                ("owner.local", "value", "unreachable_none_guard"),
                ("owner.local", "value", "unused_default"),
                ("rebind.local", "value", "unused_default"),
                ("unknown.local", "value", "unused_default"),
            ],
            [
                ("mixed.local", "value", "unused_default"),
                ("rebind.local", "value", "unused_default"),
                ("unknown.local", "value", "unused_default"),
            ],
            True,
            True,
            [["source.py", "stable.py"], ["source.py"], ["source.py", "stable.py"]],
        )

    def equals(self, expected, actual):
        return expected == actual


class ScriptGraphPipelineCase(TestCase):
    """脚本持久化聚合与编译器事实身份。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        def _facts(root, cache, receipt):
            """从真实 TypeScript compiler 的同源快照获取事实与执行回执。"""
            with patch.dict(os.environ, {"REPO_QUALITY_GUARD_CACHE_DIR": str(cache)}):
                snapshot = directory_analysis_snapshot(root, GuardConfig())
                rows = multilang._node_facts_batch(
                    [snapshot], graph_facts=False, work_receipts=receipt
                )[0]
                return snapshot, rows

        def _ordered(rows):
            """对拍完整 Finding，而非只核对数量。"""
            return sorted(
                (asdict(row) for row in rows),
                key=lambda row: (row["code"], row["path"], row["line"], row["symbol"]),
            )

        def script_pipeline():
            """真实两项目的新增、移除、同 scope 重名、growth 和 provider identity。"""
            with TemporaryDirectory(prefix="rqg-script-pipeline-") as directory:
                root = Path(directory) / "repo"
                for project in ("alpha", "beta"):
                    (root / project).mkdir(parents=True)
                    (root / project / "tsconfig.json").write_text("{}")
                duplicate = "export function sample(x: number) {\n const y = x + 1;\n return y * 2;\n}\n"
                giant = (
                    "export function giant(x: number) {\n"
                    + " x += 1;\n" * 501
                    + " return x;\n}\n"
                )
                (root / "alpha/a.ts").write_text(duplicate + giant)
                (root / "alpha/b.ts").write_text(duplicate)
                (root / "beta/b.ts").write_text("export function other() { return 3; }")
                cache = Path(directory) / "warm"
                receipt = []
                snap, initial = _facts(root, cache, receipt)
                with patch.dict(
                    os.environ, {"REPO_QUALITY_GUARD_CACHE_DIR": str(cache)}
                ):
                    base = multilang._ScriptAggregateIndex(root, "base")
                    base.update(initial)
                    start = base.duplicate_findings(initial)
                    initial_buckets = base.evaluated_buckets
                    base.save()
                    restored = multilang._ScriptAggregateIndex(root, "base")
                    restored.update(initial)
                    stable = restored.duplicate_findings(initial)
                    warm_metrics = (restored.changed_files, restored.evaluated_buckets)
                _facts(root, cache, receipt)
                (root / "alpha/b.ts").unlink()
                (root / "alpha/a.ts").write_text(
                    duplicate
                    + duplicate
                    + giant.replace(" return x;", " x += 1;\n" * 25 + " return x;")
                )
                (root / "alpha/c.ts").write_text(
                    "export function newFunction() { return 9; }"
                )
                target_snap, target = _facts(root, cache, receipt)
                _, cold = _facts(root, Path(directory) / "cold", [])
                with patch.dict(
                    os.environ, {"REPO_QUALITY_GUARD_CACHE_DIR": str(cache)}
                ):
                    target_index = multilang._ScriptAggregateIndex(root, "base")
                    target_index.update(target)
                    changed = target_index.duplicate_findings(target)
                    growth = target_index.delta_findings(base)
                    target_index.save()
                reference = multilang._ScriptAggregateIndex()
                reference.update(cold)
                ref = reference.duplicate_findings(cold)
                ref_growth = multilang._script_diff_findings(initial, cold)
                syntax = [
                    {
                        "path": row["path"],
                        "language": row["language"],
                        "source_sha256": hashlib.sha256(
                            target_snap.language_units[row["path"]].source.encode()
                        ).hexdigest(),
                        "definitions": row["definitions"],
                        "diagnostics": [],
                    }
                    for row in target
                ]
                pure = language_coverage_rows(
                    target_snap, GuardConfig(), (), {}, {}, syntax
                )
                observed = language_coverage_rows(
                    target_snap, GuardConfig(), (), {}, {}, target
                )
                pure_native = zero_config_native_capabilities(
                    target_snap, pure, {}, {}, syntax
                )
                projects = [
                    [
                        (Path(row["config"]).parent.name, row["status"])
                        for row in batch["projects"]
                    ]
                    for batch in receipt
                ]
                return (
                    sorted(row.code for row in start),
                    sorted(row.code for row in changed),
                    sorted(row.code for row in growth),
                    start == stable,
                    warm_metrics,
                    target_index.changed_files,
                    initial_buckets > 0,
                    target == cold,
                    _ordered(changed) == _ordered(ref),
                    _ordered(growth) == _ordered(ref_growth),
                    pure[0]["status"],
                    observed[0]["status"],
                    pure_native[0]["status"],
                    projects,
                )

        return script_pipeline

    def get_input_data(self):
        yield (), {}

    def get_output_data(self):
        yield (
            ["QG200"],
            ["QG195", "QG200"],
            ["QG196"],
            True,
            (0, 0),
            3,
            True,
            True,
            True,
            True,
            "NOT_MEASURED",
            "COMPILER_BINDINGS_OBSERVED_NOT_RUNTIME_PROOF",
            "NOT_MEASURED",
            [
                [("alpha", "REBUILT"), ("beta", "REBUILT")],
                [("alpha", "REUSED"), ("beta", "REUSED")],
                [("alpha", "REBUILT"), ("beta", "REUSED")],
            ],
        )

    def equals(self, expected, actual):
        return expected == actual


class TypedFieldGraphPipelineCase(TestCase):
    """跨文件 schema 和字段初始化事实的冷暖对拍。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        def typed_field_pipeline():
            """未改消费者随 schema requiredness 失效，未改字段 CFG 分区不重算。"""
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
                cache = str(Path(directory) / "warm")
                field_runs, typed_runs = [], []
                field_evaluate = field_must_flow._evaluate_field_initialization_facts
                typed_evaluate = typed_consumers._evaluate_typed_consumer_facts

                def fields(snapshot, topology, paths):
                    field_runs.append(sorted(paths))
                    return field_evaluate(snapshot, topology, paths)

                def typed(snapshot, topology, bindings, paths, **kwargs):
                    typed_runs.append(sorted(paths))
                    return typed_evaluate(snapshot, topology, bindings, paths, **kwargs)

                def scan(cache_dir):
                    with patch.dict(
                        os.environ, {"REPO_QUALITY_GUARD_CACHE_DIR": cache_dir}
                    ):
                        graph = RepositoryRelationGraph(
                            directory_analysis_snapshot(root, GuardConfig())
                        )
                        topology = normalized_topology(
                            graph, quality_config=GuardConfig()
                        )
                        return topology.typed_consumers, topology.field_initializations

                with (
                    patch.object(
                        field_must_flow, "_evaluate_field_initialization_facts", fields
                    ),
                    patch.object(
                        typed_consumers, "_evaluate_typed_consumer_facts", typed
                    ),
                ):
                    first = scan(cache)
                    warm = scan(cache)
                    schema.write_text(
                        "from typing import TypedDict\nclass Record(TypedDict, total=False):\n    key: int\n"
                    )
                    field.write_text(
                        "class Model:\n    def __init__(self):\n        pass\n    def get(self):\n        return self.value\n"
                    )
                    changed = scan(cache)
                    cold = scan(str(Path(directory) / "cold"))
                return (
                    [(f.field, f.required) for f in first[0]],
                    [(f.field, f.required) for f in changed[0]],
                    [(f.path.as_posix(), f.verdict) for f in first[1]],
                    [(f.path.as_posix(), f.verdict) for f in changed[1]],
                    first == warm,
                    changed == cold,
                    field_runs,
                    typed_runs,
                )

        return typed_field_pipeline

    def get_input_data(self):
        yield (), {}

    def get_output_data(self):
        yield (
            [("key", True)],
            [("key", False)],
            [("field.py", "MUST_AT_READ"), ("other.py", "MUST_AT_READ")],
            [("field.py", "UNKNOWN"), ("other.py", "MUST_AT_READ")],
            True,
            True,
            [["field.py", "other.py"], ["field.py"], ["field.py", "other.py"]],
            [["reader.py"], ["reader.py"], ["reader.py"]],
        )

    def equals(self, expected, actual):
        return expected == actual
