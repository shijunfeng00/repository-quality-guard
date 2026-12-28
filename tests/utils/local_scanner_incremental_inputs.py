"""Work-count and public Finding oracles for local scanner fact partitions."""

import ast
import os
from contextlib import contextmanager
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


@contextmanager
def scanner_probe():
    """Record scanner visits, material and rule work without executing a scan."""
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
        yield visited, rule_calls, material


def _run(root, config, topology=None):
    """Observe only real visits and original rule evaluations around public scan."""
    snapshot = worktree_analysis_snapshot(root, config)
    with scanner_probe() as (visited, rule_calls, material):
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


def prepare_local_scans():
    """Yield each original incremental or isolated cold scan as a sample."""
    global _local_scan_state
    _local_scan_state = {"samples": {}}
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
        revised_config = config.with_overrides(strict_get=False)
        for label in ("initial", "warm", "edited", "configured", "cold", "cold_config"):
            if label == "warm":
                initial_facts = _local_scan_state["samples"]["initial"]["material"]
                stable = next(item for item in initial_facts if item.path == Path("stable.py"))
                for definition in stable.definitions:
                    definition.calls = 999
                    definition.references = 999
                stable.usages.clear()
                stable.native_boolean_flow[(1, 1)] = "stale"
                stable.findings[0].evidence["bad_cache_marker"] = True
            elif label == "edited":
                _write(project, "alpha.py", _source("Alpha", False))
                _write(project, "beta.py", _source("Beta", True))
            selected_config = revised_config if label in ("configured", "cold_config") else config
            environment = (
                {"REPO_QUALITY_GUARD_CACHE_DIR": str(workspace / "cold-cache")}
                if label in ("cold", "cold_config") else {}
            )
            with patch.dict(os.environ, environment):
                snapshot = worktree_analysis_snapshot(project, selected_config)
                with scanner_probe() as (visits, rules, material):
                    _local_scan_state["sample"] = label, visits, rules, material
                    yield ((RepositoryScanner(project, selected_config, snapshot),), {})


def record_local_scan(expected, report):
    """Retain one observed scan and project the complete original oracle."""
    label, visits, rules, material = _local_scan_state["sample"]
    if label != expected:
        return False, None
    samples = _local_scan_state["samples"]
    samples[label] = {
        "report": report.to_dict(), "visits": sorted(visits),
        "rules": dict(rules), "material": material,
    }
    if label != "cold_config":
        return True, None
    initial = samples["initial"]
    warm = samples["warm"]
    edited = samples["edited"]
    configured = samples["configured"]
    cold = samples["cold"]
    cold_config = samples["cold_config"]
    warm_facts = _facts(warm["material"])
    edited_facts = _facts(edited["material"])
    return True, {
        "visits": [samples[name]["visits"] for name in
                   ("initial", "warm", "edited", "configured", "cold")],
        "local_rules": [samples[name]["rules"] for name in
                        ("initial", "warm", "edited", "configured", "cold")],
        "constructor_initial": _paths(initial["report"], "QG210"),
        "constructor_edited": _paths(edited["report"], "QG210"),
        "strict_fallback": _paths(edited["report"], "QG025"),
        "relaxed_fallback": _paths(configured["report"], "QG025"),
        "initial_and_warm_equal": initial["report"] == warm["report"],
        "edited_and_isolated_cold_equal": edited["report"] == cold["report"],
        "configured_and_isolated_cold_equal": configured["report"] == cold_config["report"],
        "raw_facts_equal_cold": edited_facts == _facts(cold["material"]),
        "mutable_state_released": (
            warm_facts["stable.py"] == edited_facts["stable.py"]
            and not warm_facts["stable.py"]["native_boolean_flow"]
            and all(
                calls < 999 and refs < 999
                for _, calls, refs in warm_facts["stable.py"]["definitions"]
            )
        ),
    }


def prepare_local_dependency():
    """Yield each production scan as a separate measured sample."""
    global _dependency_state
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
        _dependency_state = {"reports": [], "visits": []}
        real_visit = FactsCollector.visit

        def visit(self, node):
            if isinstance(node, ast.Module):
                _dependency_state["visits"].append(self.facts.path.as_posix())
            return real_visit(self, node)

        for topology in (unresolved, resolved, resolved):
            _dependency_state["visits"] = []
            snapshot = worktree_analysis_snapshot(project, config)
            scanner = RepositoryScanner(project, config, snapshot, topology=topology)
            with patch.object(FactsCollector, "visit", visit):
                yield ((scanner,), {})


def compare_local_dependency(expected, report):
    """Check stage visits, ownership and the final unchanged report."""
    visits, ownership, equal_previous = expected
    result = report.to_dict()
    observed = [
        (row["evidence"]["contract_ownership"], row["evidence"]["ownership_evidence"])
        for row in result["findings"]
        if row["code"] == "QG005"
    ]
    previous = _dependency_state["reports"]
    equal = not equal_previous or (bool(previous) and result == previous[-1])
    previous.append(result)
    return sorted(_dependency_state["visits"]) == visits and observed == ownership and equal
