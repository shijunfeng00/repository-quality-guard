"""Full semantic snapshot cache: real TypeScript subprocesses and content changes."""

import json
import subprocess

from rqgtest import CaseConfig, StatefulTestCase, TestCase

from runtime.src import multilang
from tests.utils.script_project_cache_inputs import (
    BUILD_COUNTERS,
    PYTHON_FACT_DIGESTS,
    ParserOracle,
    added_file,
    aggregate_fact_inputs,
    aggregate_update_inputs,
    aggregate_update_state,
    batch_work,
    changed_project,
    cold_project,
    extended_project,
    fact_digest,
    global_batch,
    linked_project,
    node_driver_inputs,
    present_file,
    python_batch_calls,
    python_batch_inputs,
    python_single_inputs,
    rebound_batch,
    warm_project,
)


class ScriptProjectSnapshotCacheCase(StatefulTestCase):
    """Compare real Node facts and trace receipts across cache transitions."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return subprocess.run

    def get_input_data(self):
        yield from node_driver_inputs()

    def get_output_data(self):
        observations = {}
        fixture = aggregate_fact_inputs()
        warm_trace = dict.fromkeys(BUILD_COUNTERS, 0)
        warm_trace["script_project_cache"] = "hit"
        miss = {"script_project_cache": "miss"}
        all_projects_miss = {"project_misses": 2, "project_hits": 0}
        for oracle in (
            ParserOracle("cold", miss, inspect=cold_project),
            ParserOracle("warm", warm_trace, "cold", warm_project),
            ParserOracle("changed", miss, inspect=changed_project),
            ParserOracle("restored", warm_trace, "cold"),
            ParserOracle("configured", miss),
            ParserOracle("added", miss, inspect=added_file),
            ParserOracle("added_cold", same_facts_as="added"),
            ParserOracle("extended", miss, inspect=extended_project),
            ParserOracle("global_changed"),
            ParserOracle("global_batch", inspect=global_batch, batch=True),
            ParserOracle("extended_changed", miss),
            ParserOracle("fresh", same_facts_as="cold"),
            ParserOracle("batch", inspect=batch_work, batch=True),
            ParserOracle("rebound"),
            ParserOracle("rebound_batch", inspect=rebound_batch, batch=True),
            ParserOracle("invalid_batch"),
            ParserOracle("content_cold", {"syntax_collections": 3}),
            ParserOracle(
                "content_warm",
                {"syntax_collections": 2, "source_parses": 3, "programs": 1},
            ),
            ParserOracle("content_reference", same_facts_as="content_warm"),
            ParserOracle("independent", {"project_misses": 2}),
            ParserOracle(
                "independent_changed",
                {"project_hits": 1, "project_misses": 1, "programs": 1},
            ),
            ParserOracle(
                "independent_cold",
                same_facts_as="independent_changed",
                aggregate_fixture="independent",
            ),
            ParserOracle("linked"),
            ParserOracle("linked_changed", all_projects_miss, inspect=linked_project),
            ParserOracle(
                "linked_cold",
                same_facts_as="linked_changed",
                aggregate_fixture="linked",
            ),
            ParserOracle("shared"),
            ParserOracle("shared_changed", all_projects_miss),
            ParserOracle("shared_cold", same_facts_as="shared_changed"),
            ParserOracle("missing"),
            ParserOracle("present", {"project_misses": 2}, inspect=present_file),
            ParserOracle("present_cold", same_facts_as="present"),
        ):
            yield oracle, observations, fixture

    def equals(self, expected, actual):
        oracle, observations, fixture = expected
        if oracle.stage == "invalid_batch":
            return actual.returncode != 0 and actual.stdout == ""
        facts = json.loads(actual.stdout)
        work = (
            [json.loads(line) for line in actual.stderr.splitlines()]
            if oracle.batch
            else json.loads(actual.stderr)
        )
        observations[oracle.stage] = facts, work
        return (
            actual.returncode == 0
            and all(work[key] == value for key, value in (oracle.trace or {}).items())
            and (
                oracle.same_facts_as is None
                or facts == observations[oracle.same_facts_as][0]
            )
            and (
                oracle.aggregate_fixture is None
                or facts == fixture[oracle.aggregate_fixture]
            )
            and (oracle.inspect is None or oracle.inspect(observations))
        )


class ScriptProjectSingleFactsCase(TestCase):
    """The Python singleton bridge returns the full raw facts of each snapshot."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return multilang.node_facts

    def get_input_data(self):
        yield from python_single_inputs()

    def get_output_data(self):
        yield from PYTHON_FACT_DIGESTS

    def equals(self, expected, actual):
        return fact_digest(actual) == expected


class ScriptProjectBatchFactsCase(TestCase):
    """The Python batch bridge returns the same ordered facts in one Node command."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return multilang._node_facts_batch

    def get_input_data(self):
        yield from python_batch_inputs()

    def get_output_data(self):
        yield PYTHON_FACT_DIGESTS

    def equals(self, expected, actual):
        return python_batch_calls() == 1 and tuple(map(fact_digest, actual)) == expected


class ScriptProjectAggregateUpdateCase(StatefulTestCase):
    """Incremental update and removal produce the same flat state as a rebuild."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return multilang._ScriptAggregateIndex.update

    def get_input_data(self):
        yield from aggregate_update_inputs()

    def get_output_data(self):
        observations = {}
        yield "initial", observations
        yield "replacement", observations
        yield "replacement_rebuilt", observations
        yield "removal", observations
        yield "removal_rebuilt", observations

    def equals(self, expected, actual):
        stage, observations = expected
        flat, changed_files = aggregate_update_state()
        if stage.endswith("_rebuilt"):
            return (
                actual is None and flat == observations[stage.removesuffix("_rebuilt")]
            )
        observations[stage] = flat
        return actual is None and (stage != "replacement" or changed_files == 2)


class ScriptProjectAggregateDuplicateCase(StatefulTestCase):
    """Compare incremental and rebuilt duplicate findings for both fact revisions."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return multilang._ScriptAggregateIndex

    def get_input_data(self):
        facts = aggregate_fact_inputs()
        independent, linked = facts["independent"], facts["linked"]
        remaining = independent[:1]
        yield (), {}
        yield "update", (independent,), {}
        yield "update", (linked,), {}
        yield "duplicate_findings", (linked,), {}
        yield "update", (remaining,), {}
        yield "duplicate_findings", (remaining,), {}
        yield "__init__", (), {}
        yield "update", (linked,), {}
        yield "duplicate_findings", (linked,), {}
        yield "__init__", (), {}
        yield "update", (remaining,), {}
        yield "duplicate_findings", (remaining,), {}

    def get_output_data(self):
        observations = {}
        for stage in (
            None,
            None,
            "replacement",
            None,
            "removal",
            None,
            None,
            "replacement_rebuilt",
            None,
            None,
            "removal_rebuilt",
        ):
            yield stage, observations

    def equals(self, expected, actual):
        stage, observations = expected
        if stage is None:
            return actual is None
        if stage.endswith("_rebuilt"):
            return actual == observations[stage.removesuffix("_rebuilt")]
        observations[stage] = actual
        return isinstance(actual, list)
