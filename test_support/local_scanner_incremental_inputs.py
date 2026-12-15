"""Work-count and public Finding oracles for local scanner fact partitions."""

import ast
import json
import os
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import patch

from runtime.src import (
    constructor_read_order,
    exception_handler_rule_objects,
    partial_commit_flow,
)
from runtime.src.analysis_snapshot import worktree_analysis_snapshot
from runtime.src.config import GuardConfig
from runtime.src.facts import FactsCollector
from runtime.src.scanner import RepositoryScanner
from runtime.src.topology_facts import UsageEdge, UsageKind, python_topology
from test_support.native_schema_support import audit_workspace
from test_support.worktree_content_inputs import _init_git


def _run(root, config, topology=None):
    """Observe only real visits and original rule evaluations around public scan."""
    snapshot = worktree_analysis_snapshot(root, config)
    visited, material, rule_calls = [], [], {}
    real_visit = FactsCollector.visit
    real_parse = RepositoryScanner._parse_files

    def visit(self, node):
        if isinstance(node, ast.Module):
            visited.append(self.facts.path.as_posix())
        return real_visit(self, node)

    def capture(self, paths):
        facts = real_parse(self, paths)
        material.extend(facts)
        return facts

    def measure(key, real_rule):
        def invoke(snapshot, selected_paths=None):
            rule_calls.setdefault(key, []).append(
                sorted(selected_paths or snapshot.paths)
            )
            return real_rule(snapshot, selected_paths)

        return invoke

    with (
        patch.object(FactsCollector, "visit", visit),
        patch.object(RepositoryScanner, "_parse_files", capture),
        patch.object(
            partial_commit_flow,
            "partial_commit_findings",
            measure("partial_commit", partial_commit_flow.partial_commit_findings),
        ),
        patch.object(
            constructor_read_order,
            "constructor_read_order_findings",
            measure(
                "constructor", constructor_read_order.constructor_read_order_findings
            ),
        ),
        patch.object(
            exception_handler_rule_objects,
            "exception_handler_rule_findings",
            measure(
                "handlers",
                exception_handler_rule_objects.exception_handler_rule_findings,
            ),
        ),
    ):
        report = RepositoryScanner(root, config, snapshot, topology=topology).scan()
    return report.to_dict(), sorted(visited), rule_calls, material


def _source(name, unsafe):
    before = "        seen = self.loaded\n" if unsafe else ""
    after = "" if unsafe else "        seen = self.loaded\n"
    return (
        f"class {name}:\n"
        "    def __init__(self):\n"
        f"{before}        self.loaded = 0\n{after}"
        "    def value(self):\n"
        "        return self.loaded\n"
    )


def _write(root, name, source):
    (root / name).write_text(source, encoding="utf-8")


def _facts(material):
    return {
        item.path.as_posix(): {
            "definitions": [
                (definition.symbol_id, definition.calls, definition.references)
                for definition in item.definitions
            ],
            "usages": [asdict(usage) for usage in item.usages],
            "findings": [finding.to_dict() for finding in item.findings],
            "native_boolean_flow": dict(item.native_boolean_flow),
        }
        for item in material
    }


def _paths(report, code):
    return sorted({item["path"] for item in report["findings"] if item["code"] == code})


def local_scanner_observation():
    """Two independent body edits swap QG210 owners; clean owners stay complete."""
    with audit_workspace() as workspace:
        project = workspace / "project"
        project.mkdir()
        _write(project, "alpha.py", _source("Alpha", True))
        _write(project, "beta.py", _source("Beta", False))
        _write(
            project,
            "stable.py",
            _source("Stable", True)
            + """
def remove(item):
    return item.pop("key", None)

def call():
    return remove({})
""",
        )
        _init_git(project)
        config = GuardConfig(jobs=1)
        initial, initial_work, initial_rules, initial_facts = _run(project, config)
        stable = next(item for item in initial_facts if item.path == Path("stable.py"))
        for definition in stable.definitions:
            definition.calls = 999
            definition.references = 999
        stable.usages.clear()
        stable.native_boolean_flow[(1, 1)] = "stale"
        stable.findings[0].evidence["bad_cache_marker"] = True
        warm, warm_work, warm_rules, warm_facts = _run(project, config)

        _write(project, "alpha.py", _source("Alpha", False))
        _write(project, "beta.py", _source("Beta", True))
        edited, edited_work, edited_rules, edited_facts = _run(project, config)
        revised_config = config.with_overrides(strict_get=False)
        configured, config_work, config_rules, _ = _run(project, revised_config)

        with patch.dict(
            os.environ,
            {"REPO_QUALITY_GUARD_CACHE_DIR": str(workspace / "cold-cache")},
        ):
            cold, cold_work, cold_rules, cold_facts = _run(project, config)
            cold_config, _, _, _ = _run(project, revised_config)
        warm_facts_by_path = _facts(warm_facts)
        edited_facts_by_path = _facts(edited_facts)
        result = {
            "visits": [initial_work, warm_work, edited_work, config_work, cold_work],
            "local_rules": [
                initial_rules,
                warm_rules,
                edited_rules,
                config_rules,
                cold_rules,
            ],
            "constructor_initial": _paths(initial, "QG210"),
            "constructor_edited": _paths(edited, "QG210"),
            "strict_fallback": _paths(edited, "QG025"),
            "relaxed_fallback": _paths(configured, "QG025"),
            "initial_and_warm_equal": initial == warm,
            "edited_and_isolated_cold_equal": edited == cold,
            "configured_and_isolated_cold_equal": configured == cold_config,
            "raw_facts_equal_cold": edited_facts_by_path == _facts(cold_facts),
            "mutable_state_released": (
                warm_facts_by_path["stable.py"] == edited_facts_by_path["stable.py"]
                and not warm_facts_by_path["stable.py"]["native_boolean_flow"]
                and all(
                    calls < 999 and refs < 999
                    for _, calls, refs in warm_facts_by_path["stable.py"]["definitions"]
                )
            ),
        }
    print(json.dumps(result, ensure_ascii=False))
    return result


def local_dependency_observation():
    """The same AST with changed resolved inheritance re-evaluates its real QG rule."""
    with audit_workspace() as workspace:
        project = workspace / "project"
        project.mkdir()
        _write(
            project,
            "adapter.py",
            """
from third_party import Base


class Adapter(Base):
    def has_feature(self):
        return hasattr(self, "feature")
""",
        )
        _init_git(project)
        config = GuardConfig(jobs=1)
        unresolved = python_topology([], [])
        edge = UsageEdge(
            "adapter.Adapter",
            "external:third_party.Base",
            UsageKind.INHERITANCE,
            Path("adapter.py"),
            5,
        )
        resolved = replace(unresolved, edges=(edge,))
        before, first_work, _, _ = _run(project, config, unresolved)
        after, changed_work, _, _ = _run(project, config, resolved)
        warm, warm_work, _, _ = _run(project, config, resolved)

    def ownership(report):
        return [
            (
                row["evidence"]["contract_ownership"],
                row["evidence"]["ownership_evidence"],
            )
            for row in report["findings"]
            if row["code"] == "QG005"
        ]

    result = {
        "visits": [first_work, changed_work, warm_work],
        "before": ownership(before),
        "after": ownership(after),
        "equal_warm": warm == after,
    }
    print(json.dumps(result, ensure_ascii=False))
    return result
