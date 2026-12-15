import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from runtime.src import multilang
from runtime.src.analysis_snapshot import LanguageUnit, RepositoryAnalysisSnapshot

def exercise_project_cache():
    parser = Path(__file__).resolve().parents[1] / "runtime/src/multilang_parser.js"
    with TemporaryDirectory(prefix="rqg-script-project-") as directory:
        env = dict(os.environ, RQG_SCRIPT_PROJECT_CACHE=directory, RQG_SCRIPT_CACHE_TRACE="1", RQG_SCRIPT_READSET_TRACE="1")
        env.pop("NODE_OPTIONS", None)
        base = [
            {"path": "src/a.ts", "language": "typescript",
             "source": "export function leaf() { return 1; }"},
            {"path": "src/b.ts", "language": "typescript",
             "source": "import {leaf} from './a'; import {missing} from './missing'; export function caller() { return leaf(); }"},
            {"path": "tsconfig.json", "language": "typescript-config",
             "source": '{"compilerOptions": {"strict": true}}'},
        ]

        def run(items, environment=env):
            result = subprocess.run(
                ["node", str(parser)], input=json.dumps(items), text=True,
                capture_output=True, env=environment, check=True,
            )
            return json.loads(result.stdout), json.loads(result.stderr)

        cold, first = run(base)
        warm, second = run(base)
        changed = [dict(row) for row in base]
        changed[0]["source"] = changed[0]["source"].replace("1", "2")
        changed_facts, third = run(changed)
        restored, fourth = run(base)
        configured = [dict(row) for row in base]
        configured[2]["source"] = '{"compilerOptions": {"strict": false}}'
        _, fifth = run(configured)
        with_missing = [*base, {"path": "src/missing.ts", "language": "typescript",
                                "source": "export const missing = 1;"}]
        added_facts, added = run(with_missing)
        uncached_added, _ = run(with_missing, {k: v for k, v in env.items()
                                               if k != "RQG_SCRIPT_PROJECT_CACHE"})
        extended = [dict(row) for row in base]
        extended[1]["source"] = "export function caller() { return GLOBAL; }"
        extended[2]["source"] = '{"extends": "./base.json"}'
        extended.append({"path": "base.json", "language": "typescript-config",
                         "source": '{"compilerOptions": {"strict": true}}'})
        extended.append({"path": "globals.d.ts", "language": "typescript",
                         "source": "declare const GLOBAL: string;"})
        extended_facts, extended_cold = run(extended)
        global_changed = [dict(row) for row in extended]
        global_changed[-1]["source"] = "declare const GLOBAL: number;"
        global_facts, _ = run(global_changed, {k: v for k, v in env.items()
                                                if k != "RQG_SCRIPT_PROJECT_CACHE"})
        global_batch = subprocess.run(
            ["node", str(parser)],
            input=json.dumps({"snapshots": [extended, global_changed]}),
            text=True, capture_output=True,
            env={k: v for k, v in env.items() if k != "RQG_SCRIPT_PROJECT_CACHE"},
            check=True,
        )
        extended[3]["source"] = '{"compilerOptions": {"strict": false}}'
        extended[-1]["source"] = "declare const GLOBAL: number;"
        _, extended_changed = run(extended)
        # Disable the cache to establish an independently generated full result.
        no_cache = dict(env)
        no_cache.pop("RQG_SCRIPT_PROJECT_CACHE")
        fresh, _ = run(base, no_cache)
        batch = subprocess.run(
            ["node", str(parser)], input=json.dumps({"snapshots": [base, changed, []]}),
            text=True, capture_output=True, env=no_cache, check=True,
        )
        batch_facts = json.loads(batch.stdout)
        batch_work = [json.loads(line) for line in batch.stderr.splitlines()]
        rebound = [dict(row) for row in base]
        rebound[0]["source"] = "export const leaf = 1;"
        rebound_cold, _ = run(rebound, no_cache)
        rebound_batch = subprocess.run(
            ["node", str(parser)], input=json.dumps({"snapshots": [base, rebound]}),
            text=True, capture_output=True, env=no_cache, check=True,
        )
        failed = subprocess.run(
            ["node", str(parser)],
            input=json.dumps({"snapshots": [base, [base[0], base[0]]]}),
            text=True, capture_output=True, env=no_cache,
        )
        def snapshot(items):
            units = {row["path"]: LanguageUnit(row["path"], row["language"], row["source"])
                     for row in items if row["language"] == "typescript"}
            configs = {row["path"]: row["source"] for row in items
                       if row["language"] == "typescript-config"}
            return RepositoryAnalysisSnapshot(Path(directory), "test", {}, units,
                                              script_project_configs=configs)

        first_snapshot, changed_snapshot = snapshot(base), snapshot(changed)
        expected_first = multilang.node_facts(first_snapshot, graph_facts=False)
        expected_changed = multilang.node_facts(changed_snapshot, graph_facts=False)
        original_run = multilang.run_bounded_command
        calls = []
        def track_run(*args, **kwargs):
            calls.append(args[0])
            return original_run(*args, **kwargs)
        multilang.run_bounded_command = track_run
        try:
            actual_batch = multilang._node_facts_batch(
                [first_snapshot, changed_snapshot], graph_facts=False)
        finally:
            multilang.run_bounded_command = original_run
        content_dir = Path(directory) / "syntax"
        content_dir.mkdir()
        content_env = dict(no_cache, RQG_SCRIPT_CONTENT_CACHE=str(content_dir))
        three = [*base, {"path": "src/c.ts", "language": "typescript",
                         "source": "export function extra() { return 3; }"}]
        content_cold, content_first = run(three, content_env)
        content_changed = [dict(row) for row in three]
        content_changed[0]["source"] = content_changed[0]["source"].replace("1", "4")
        content_changed[-1]["source"] = content_changed[-1]["source"].replace("3", "5")
        content_warm, content_second = run(content_changed, content_env)
        content_reference, _ = run(content_changed, no_cache)
        independent = [
            {"path": "alpha/tsconfig.json", "language": "typescript-config", "source": "{}"},
            {"path": "beta/tsconfig.json", "language": "typescript-config", "source": "{}"},
            {"path": "alpha/a.ts", "language": "typescript",
             "source": "export function alpha() { return 1; }"},
            {"path": "beta/b.ts", "language": "typescript",
             "source": "export function beta() { return 2; }"},
        ]
        _, independent_first = run(independent)
        independent_change = [dict(row) for row in independent]
        independent_change[2]["source"] = "export function alpha() { return 3; }"
        independent_facts, independent_second = run(independent_change)
        independent_cold, _ = run(independent_change, no_cache)
        linked = [dict(row) for row in independent]
        linked[-1]["source"] = ("import {alpha} from '../alpha/a'; "
                                "export function beta() { return alpha(); }")
        run(linked)
        linked_change = [dict(row) for row in linked]
        linked_change[2]["source"] = "export const alpha = 1;"
        linked_facts, linked_work = run(linked_change)
        linked_cold, _ = run(linked_change, no_cache)
        linked_target = linked_facts[-1]["definitions"][0]["callsites"][0]["target"]
        shared = [dict(row) for row in independent]
        shared[0]["source"] = shared[1]["source"] = '{"extends": "../base.json"}'
        shared.append({"path": "base.json", "language": "typescript-config",
                       "source": '{"compilerOptions": {"strict": true}}'})
        run(shared)
        shared_change = [dict(row) for row in shared]
        shared_change[-1]["source"] = '{"compilerOptions": {"strict": false}}'
        shared_facts, shared_work = run(shared_change)
        shared_cold, _ = run(shared_change, no_cache)
        missing = [dict(row) for row in independent]
        missing[-1]["source"] = ("import {newFn} from '../alpha/new'; "
                                 "export function beta() { return newFn(); }")
        missing_before, _ = run(missing)
        present = [*missing, {"path": "alpha/new.ts", "language": "typescript",
                              "source": "export function newFn() { return 42; }"}]
        present_facts, present_work = run(present)
        present_cold, _ = run(present, no_cache)
        aggregate = multilang._ScriptAggregateIndex()
        aggregate.update(independent_cold)
        aggregate.update(linked_cold)
        rebuilt = multilang._ScriptAggregateIndex()
        rebuilt.update(linked_cold)
        aggregate_matches = (
            aggregate.flat == rebuilt.flat
            and aggregate.duplicate_findings(linked_cold) == rebuilt.duplicate_findings(linked_cold)
            and aggregate.changed_files == 2
        )
        aggregate.update(independent_cold[:1])
        rebuilt = multilang._ScriptAggregateIndex()
        rebuilt.update(independent_cold[:1])
        aggregate_matches = (aggregate_matches and aggregate.flat == rebuilt.flat
                             and aggregate.duplicate_findings(independent_cold[:1])
                             == rebuilt.duplicate_findings(independent_cold[:1]))
        binding = cold[1]["definitions"][0]["callsites"][0]["target"]
        reads = first["readsets"][0]["reads"]
        negative = any(row["operation"] == "fileExists" and
                       "missing" in row["arguments"][0] and row["result"] is False
                       for row in reads)
        property_scope = any(row["operation"] == "propertyScope" and
                             any(path.endswith("/src/a.ts") for path in row["result"])
                             for row in reads)
        return (
            [row["script_project_cache"] for row in (first, second, third, fourth, fifth)],
            first["programs"] > 0 and first["source_parses"] > 0
            and first["property_collections"] > 0,
            all(row["programs"] == row["source_parses"] == row["property_collections"] == 0
                for row in (second, fourth)),
            cold == warm == restored == fresh,
            cold != changed_facts,
            negative and property_scope and first["readsets"] == second["readsets"],
            added["script_project_cache"] == "miss" and added_facts == uncached_added
            and any(row["operation"] == "fileExists" and row["result"] is True
                    and row["arguments"][0].endswith("/src/missing.ts")
                    for row in added["readsets"][0]["reads"]),
            extended_cold["script_project_cache"] == "miss"
            and extended_changed["script_project_cache"] == "miss"
            and any(row["operation"] == "readFile" and row["result"] is not None
                    and row["arguments"][0].endswith("/base.json")
                    for row in extended_cold["readsets"][0]["reads"])
            and any(path.endswith("/globals.d.ts")
                    for row in extended_cold["readsets"][0]["reads"]
                    if row["operation"] == "propertyScope" for path in row["result"]),
            batch_facts == [fresh, changed_facts, []],
            aggregate_matches,
            json.loads(rebound_batch.stdout)[1] == rebound_cold
            and rebound_cold[1]["definitions"][0]["callsites"][0]["target"] is None,
            json.loads(global_batch.stdout) == [extended_facts, global_facts]
            and extended_facts != global_facts,
            batch_work[0]["source_parses"] == 2
            and batch_work[1]["source_parses"] == 1
            and batch_work[1]["source_reuses"] >= 1
            and batch_work[1]["programs"] == 1
            and batch_work[1]["property_collections"] == 1,
            len(calls) == 1 and actual_batch == [expected_first, expected_changed],
            independent_first["project_misses"] == 2
            and independent_second["project_hits"] == 1
            and independent_second["project_misses"] == 1
            and independent_second["programs"] == 1
            and independent_facts == independent_cold,
            linked_work["project_misses"] == 2 and linked_work["project_hits"] == 0
            and linked_facts == linked_cold and linked_target is None,
            shared_work["project_misses"] == 2 and shared_work["project_hits"] == 0
            and shared_facts == shared_cold,
            present_work["project_misses"] == 2 and present_facts == present_cold
            and missing_before[-1]["definitions"][0]["callsites"][0]["target"] is None
            and present_facts[1]["definitions"][0]["callsites"][0]["target"]["path"]
            == "alpha/new.ts",
            content_first["syntax_collections"] == 3
            and content_second["syntax_collections"] == 2
            and content_second["source_parses"] == 3
            and content_second["programs"] == 1
            and content_warm == content_reference,
            failed.returncode != 0 and failed.stdout == "",
            binding["path"], binding["line"],
        )
