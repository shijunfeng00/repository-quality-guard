"""Observe constructor write/read provenance and existing field solver work."""

import hashlib
import json
import os
from collections import Counter
from dataclasses import asdict
from unittest.mock import patch

from runtime.src import constructor_read_order, field_must_flow
from runtime.src.analysis_snapshot import worktree_analysis_snapshot
from runtime.src.config import GuardConfig
from runtime.src.relation_graph import RepositoryRelationGraph, normalized_topology
from runtime.src.scanner import RepositoryScanner
from test_support.native_schema_support import audit_workspace
from test_support.worktree_content_inputs import _init_git


def _class_source(name, first_write, last_write, alias_escapes=False):
    handoff = (
        "        alias = self\n        publish(alias)\n"
        if alias_escapes
        else "        reminder = 0\n        other = 1\n"
    )
    return (
        f"class {name}:\n"
        "    def __init__(self):\n"
        f"        self.{first_write} = 1\n"
        "        observed = self.record\n"
        f"        self.{last_write} = 2\n"
        "    def read(self):\n"
        "        return self.record\n"
        "    def handoff(self, publish):\n"
        f"{handoff}"
    )


def _phase(project, config):
    snapshot = worktree_analysis_snapshot(project, config)
    observed_rules = []
    solver_paths = Counter()
    real_rule = constructor_read_order.constructor_read_order_findings
    real_solver = field_must_flow._Flow.statements

    def measure_rule(source, selected_paths=None):
        observed_rules.extend(sorted(selected_paths or source.paths))
        return real_rule(source, selected_paths)

    def measure_solver(self, statements, state):
        for relative in {fact.path.as_posix() for fact in self.facts.values()}:
            solver_paths[relative] += 1
        return real_solver(self, statements, state)

    graph = RepositoryRelationGraph(snapshot)
    with (
        patch.object(
            constructor_read_order, "constructor_read_order_findings", measure_rule
        ),
        patch.object(field_must_flow._Flow, "statements", measure_solver),
    ):
        topology = normalized_topology(graph, quality_config=config)
        report = RepositoryScanner(project, config, snapshot, topology=topology).scan()
    fields = [
        {**asdict(item), "path": item.path.as_posix()}
        for item in topology.field_initializations
    ]
    return {
        "report": report.to_dict(),
        "field_rows": fields,
        "field_coverage": dict(Counter(item["verdict"] for item in fields)),
        "constructor_rule_paths": observed_rules,
        "field_solver_calls_by_path": dict(solver_paths),
        "relation_reused": graph.reused_paths,
    }


def _summary(phase):
    rows = phase["field_rows"]
    findings = [item for item in phase["report"]["findings"] if item["code"] == "QG210"]
    return {
        "field_verdicts": {
            f"{row['path']}:{row['line']}": [row["verdict"], list(row["witness_lines"])]
            for row in rows
        },
        "coverage": phase["field_coverage"],
        "qg210": {
            f"{item['path']}:{item['line']}": {
                "severity": item["severity"],
                "confidence": item["confidence"],
                "evidence": item["evidence"],
            }
            for item in findings
        },
        "constructor_rule_paths": phase["constructor_rule_paths"],
        "field_solver_calls_by_path": phase["field_solver_calls_by_path"],
        "relation_reused": phase["relation_reused"],
    }


def field_incremental_observation():
    """Compare sourced read anchors, lost MUST facts and the unchanged neighbor."""
    initial = _class_source("Container", "record", "record")
    later_write = _class_source("Container", "other", "record")
    absent_write = _class_source("Container", "other", "other")
    escaped = _class_source("Container", "record", "record", alias_escapes=True)
    config = GuardConfig(jobs=1)
    with audit_workspace() as workspace:
        project = workspace / "project"
        project.mkdir()
        active = project / "container.py"
        active.write_text(initial, encoding="utf-8")
        (project / "neighbor.py").write_text(
            _class_source("Neighbor", "other", "record"), encoding="utf-8"
        )
        _init_git(project)
        current = {}
        cold = {}
        for label, source in (
            ("initial", initial),
            ("later_write", later_write),
            ("absent_write", absent_write),
            ("alias_escapes", escaped),
        ):
            active.write_text(source, encoding="utf-8")
            current[label] = _phase(project, config)
            with patch.dict(
                os.environ,
                {"REPO_QUALITY_GUARD_CACHE_DIR": str(workspace / f"cold-{label}")},
            ):
                cold[label] = _phase(project, config)

    result = {
        "phases": {key: _summary(value) for key, value in current.items()},
        "source_anchors_fixed": all(
            source.splitlines()[3] == "        observed = self.record"
            and source.splitlines()[6] == "        return self.record"
            for source in (initial, later_write, absent_write, escaped)
        ),
        "later_write_source_sha256": hashlib.sha256(later_write.encode()).hexdigest(),
        "cold_equal": {
            label: all(
                phase[section] == cold[label][section]
                for section in ("report", "field_rows", "field_coverage")
            )
            for label, phase in current.items()
        },
    }
    print(json.dumps(result, ensure_ascii=False))
    return result
