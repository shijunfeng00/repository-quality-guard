"""Source snapshots and observations for the script project cache cases."""

import hashlib
import json
import os
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from runtime.src import multilang
from runtime.src.analysis_snapshot import LanguageUnit, RepositoryAnalysisSnapshot

_AGGREGATE_RECEIVER = ContextVar("script_aggregate_receiver")
_TRANSPORT_CALLS = ContextVar("script_cache_transport_calls")


def _base_items():
    base = [
        {
            "path": "src/a.ts",
            "language": "typescript",
            "source": "export function leaf() { return 1; }",
        },
        {
            "path": "src/b.ts",
            "language": "typescript",
            "source": "import {leaf} from './a'; import {missing} from './missing'; export function caller() { return leaf(); }",
        },
        {
            "path": "tsconfig.json",
            "language": "typescript-config",
            "source": '{"compilerOptions": {"strict": true}}',
        },
    ]
    return base


def node_driver_inputs():
    """Supply the actual parser command and isolated cache configurations."""
    parser = Path(multilang.__file__).resolve().with_name("multilang_parser.js")
    with TemporaryDirectory(prefix="rqg-script-project-") as directory:
        env = dict(
            os.environ,
            RQG_SCRIPT_PROJECT_CACHE=directory,
            RQG_SCRIPT_CACHE_TRACE="1",
            RQG_SCRIPT_READSET_TRACE="1",
        )
        env.pop("NODE_OPTIONS", None)
        no_cache = dict(env)
        no_cache.pop("RQG_SCRIPT_PROJECT_CACHE")
        base = _base_items()

        def command(items, environment=env, *, check=True):
            return (
                None,
                (["node", str(parser)],),
                {
                    "input": json.dumps(items),
                    "text": True,
                    "capture_output": True,
                    "env": environment,
                    "check": check,
                },
            )

        yield command(base)
        yield command(base)
        changed = [dict(row) for row in base]
        changed[0]["source"] = changed[0]["source"].replace("1", "2")
        yield command(changed)
        yield command(base)
        configured = [dict(row) for row in base]
        configured[2]["source"] = '{"compilerOptions": {"strict": false}}'
        yield command(configured)
        with_missing = [
            *base,
            {
                "path": "src/missing.ts",
                "language": "typescript",
                "source": "export const missing = 1;",
            },
        ]
        yield command(with_missing)
        yield command(with_missing, no_cache)
        extended = [dict(row) for row in base]
        extended[1]["source"] = "export function caller() { return GLOBAL; }"
        extended[2]["source"] = '{"extends": "./base.json"}'
        extended.append(
            {
                "path": "base.json",
                "language": "typescript-config",
                "source": '{"compilerOptions": {"strict": true}}',
            }
        )
        extended.append(
            {
                "path": "globals.d.ts",
                "language": "typescript",
                "source": "declare const GLOBAL: string;",
            }
        )
        yield command(extended)
        global_changed = [dict(row) for row in extended]
        global_changed[-1]["source"] = "declare const GLOBAL: number;"
        yield command(global_changed, no_cache)
        yield command({"snapshots": [extended, global_changed]}, no_cache)
        extended[3]["source"] = '{"compilerOptions": {"strict": false}}'
        extended[-1]["source"] = "declare const GLOBAL: number;"
        yield command(extended)
        yield command(base, no_cache)
        yield command({"snapshots": [base, changed, []]}, no_cache)
        rebound = [dict(row) for row in base]
        rebound[0]["source"] = "export const leaf = 1;"
        yield command(rebound, no_cache)
        yield command({"snapshots": [base, rebound]}, no_cache)
        yield command({"snapshots": [base, [base[0], base[0]]]}, no_cache, check=False)
        content_dir = Path(directory) / "syntax"
        content_dir.mkdir()
        content_env = dict(no_cache, RQG_SCRIPT_CONTENT_CACHE=str(content_dir))
        three = [
            *base,
            {
                "path": "src/c.ts",
                "language": "typescript",
                "source": "export function extra() { return 3; }",
            },
        ]
        yield command(three, content_env)
        content_changed = [dict(row) for row in three]
        content_changed[0]["source"] = content_changed[0]["source"].replace("1", "4")
        content_changed[-1]["source"] = content_changed[-1]["source"].replace("3", "5")
        yield command(content_changed, content_env)
        yield command(content_changed, no_cache)
        independent = [
            {
                "path": "alpha/tsconfig.json",
                "language": "typescript-config",
                "source": "{}",
            },
            {
                "path": "beta/tsconfig.json",
                "language": "typescript-config",
                "source": "{}",
            },
            {
                "path": "alpha/a.ts",
                "language": "typescript",
                "source": "export function alpha() { return 1; }",
            },
            {
                "path": "beta/b.ts",
                "language": "typescript",
                "source": "export function beta() { return 2; }",
            },
        ]
        yield command(independent)
        independent_change = [dict(row) for row in independent]
        independent_change[2]["source"] = "export function alpha() { return 3; }"
        yield command(independent_change)
        yield command(independent_change, no_cache)
        linked = [dict(row) for row in independent]
        linked[-1]["source"] = (
            "import {alpha} from '../alpha/a'; "
            "export function beta() { return alpha(); }"
        )
        yield command(linked)
        linked_change = [dict(row) for row in linked]
        linked_change[2]["source"] = "export const alpha = 1;"
        yield command(linked_change)
        yield command(linked_change, no_cache)
        shared = [dict(row) for row in independent]
        shared[0]["source"] = shared[1]["source"] = '{"extends": "../base.json"}'
        shared.append(
            {
                "path": "base.json",
                "language": "typescript-config",
                "source": '{"compilerOptions": {"strict": true}}',
            }
        )
        yield command(shared)
        shared_change = [dict(row) for row in shared]
        shared_change[-1]["source"] = '{"compilerOptions": {"strict": false}}'
        yield command(shared_change)
        yield command(shared_change, no_cache)
        missing = [dict(row) for row in independent]
        missing[-1]["source"] = (
            "import {newFn} from '../alpha/new'; "
            "export function beta() { return newFn(); }"
        )
        yield command(missing)
        present = [
            *missing,
            {
                "path": "alpha/new.ts",
                "language": "typescript",
                "source": "export function newFn() { return 42; }",
            },
        ]
        yield command(present)
        yield command(present, no_cache)


def _python_snapshots(root):
    base = _base_items()
    changed = [dict(row) for row in base]
    changed[0]["source"] = changed[0]["source"].replace("1", "2")
    for items in (base, changed):
        units = {
            row["path"]: LanguageUnit(row["path"], row["language"], row["source"])
            for row in items
            if row["language"] == "typescript"
        }
        configs = {
            row["path"]: row["source"]
            for row in items
            if row["language"] == "typescript-config"
        }
        yield RepositoryAnalysisSnapshot(
            root, "test", {}, units, script_project_configs=configs
        )


def python_single_inputs():
    """Provide both immutable snapshots to the single-snapshot API."""
    with TemporaryDirectory(prefix="rqg-script-project-") as directory:
        for snapshot in _python_snapshots(Path(directory)):
            yield (snapshot,), {"graph_facts": False}


def python_batch_inputs():
    """Count actual bounded Node calls while the formal batch executes."""
    calls = []
    token = _TRANSPORT_CALLS.set(calls)
    original_run = multilang.run_bounded_command

    def track_run(*args, **kwargs):
        calls.append(args[0])
        return original_run(*args, **kwargs)

    try:
        with (
            TemporaryDirectory(prefix="rqg-script-project-") as directory,
            patch.object(multilang, "run_bounded_command", track_run),
        ):
            yield (list(_python_snapshots(Path(directory))),), {"graph_facts": False}
    finally:
        _TRANSPORT_CALLS.reset(token)


def python_batch_calls():
    """Observe how many commands the actual bounded transport received."""
    return len(_TRANSPORT_CALLS.get())


def aggregate_fact_inputs():
    """Load cold parser facts also checked against live Node results."""
    path = (
        Path(__file__).resolve().parents[1]
        / "fixtures/script_project_aggregate_facts.json"
    )
    return json.loads(path.read_text(encoding="utf-8"))


def aggregate_update_inputs():
    """Provide independent aggregate receivers for incremental and clean updates."""
    facts = aggregate_fact_inputs()
    incremental = multilang._ScriptAggregateIndex()
    rebuilt = multilang._ScriptAggregateIndex()
    after_removal = multilang._ScriptAggregateIndex()
    for receiver, rows in (
        (incremental, facts["independent"]),
        (incremental, facts["linked"]),
        (rebuilt, facts["linked"]),
        (incremental, facts["independent"][:1]),
        (after_removal, facts["independent"][:1]),
    ):
        token = _AGGREGATE_RECEIVER.set(receiver)
        try:
            yield receiver, (rows,), {}
        finally:
            _AGGREGATE_RECEIVER.reset(token)


def aggregate_update_state():
    """Observe the current aggregate receiver after its measured update."""
    receiver = _AGGREGATE_RECEIVER.get()
    return receiver.flat.copy(), receiver.changed_files


BUILD_COUNTERS = ("programs", "source_parses", "property_collections")
PYTHON_FACT_DIGESTS = (
    "058ec3c3451901a5254a84b7117cafbb7c4bb59dc277456bd5147a3ec246bdfc",
    "f86d5903ae5bc9f21dd1b6d0d7d01c9b8a73b92ef73985bf5fba7ab5062293fd",
)


def fact_digest(facts):
    """Cover the entire parser payload independently of JSON object key order."""
    return hashlib.sha256(
        json.dumps(facts, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _first_call_target(facts, file_index=1):
    return facts[file_index]["definitions"][0]["callsites"][0]["target"]


def cold_project(observations):
    facts, work = observations["cold"]
    target = _first_call_target(facts)
    reads = work["readsets"][0]["reads"]
    return (
        all(work[counter] > 0 for counter in BUILD_COUNTERS)
        and target["path"] == "src/a.ts"
        and target["line"] == 1
        and any(
            row["operation"] == "fileExists"
            and "missing" in row["arguments"][0]
            and row["result"] is False
            for row in reads
        )
        and any(
            row["operation"] == "propertyScope"
            and any(path.endswith("/src/a.ts") for path in row["result"])
            for row in reads
        )
    )


def warm_project(observations):
    return observations["warm"][1]["readsets"] == observations["cold"][1]["readsets"]


def changed_project(observations):
    return observations["changed"][0] != observations["cold"][0]


def added_file(observations):
    return any(
        row["operation"] == "fileExists"
        and row["result"] is True
        and row["arguments"][0].endswith("/src/missing.ts")
        for row in observations["added"][1]["readsets"][0]["reads"]
    )


def extended_project(observations):
    reads = observations["extended"][1]["readsets"][0]["reads"]
    return any(
        row["operation"] == "readFile"
        and row["result"] is not None
        and row["arguments"][0].endswith("/base.json")
        for row in reads
    ) and any(
        path.endswith("/globals.d.ts")
        for row in reads
        if row["operation"] == "propertyScope"
        for path in row["result"]
    )


def global_batch(observations):
    facts, _ = observations["global_batch"]
    extended = observations["extended"][0]
    changed = observations["global_changed"][0]
    return facts == [extended, changed] and extended != changed


def batch_work(observations):
    facts, work = observations["batch"]
    return (
        facts == [observations["fresh"][0], observations["changed"][0], []]
        and work[0]["source_parses"] == 2
        and work[1]["source_parses"] == 1
        and work[1]["source_reuses"] >= 1
        and work[1]["programs"] == 1
        and work[1]["property_collections"] == 1
    )


def rebound_batch(observations):
    rebound, _ = observations["rebound"]
    return (
        observations["rebound_batch"][0][1] == rebound
        and _first_call_target(rebound) is None
    )


def linked_project(observations):
    return _first_call_target(observations["linked_changed"][0], -1) is None


def present_file(observations):
    return (
        _first_call_target(observations["missing"][0], -1) is None
        and _first_call_target(observations["present"][0])["path"] == "alpha/new.ts"
    )


@dataclass(frozen=True)
class ParserOracle:
    stage: str
    trace: dict | None = None
    same_facts_as: str | None = None
    inspect: Callable[[dict], bool] | None = None
    batch: bool = False
    aggregate_fixture: str | None = None
