"""Verify relation graph parity, partition work and complete QG209 findings."""

import os
from unittest.mock import patch

from rqgtest import CaseConfig, TestCase

from runtime.src.analysis_snapshot import directory_analysis_snapshot
from runtime.src.config import GuardConfig
from runtime.src.relation_graph import RepositoryRelationGraph
from runtime.src.source_call_contracts import (
    SourceBoundCallRule,
    source_bound_call_findings,
)
from tests.utils.relation_partition_inputs import (
    GRAPH_EXPECTED,
    MISSING_ARGUMENT,
    partition_revisions,
    observe_graph_resolution,
    relation_rebindings,
)


class RelationPartitionGraphCase(TestCase):
    """Compare every warm graph with an independent cold graph and track work."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return RepositoryRelationGraph

    def get_input_data(self):
        for root, warm, cold in partition_revisions():
            with (
                patch.dict(os.environ, REPO_QUALITY_GUARD_CACHE_DIR=str(warm)),
                observe_graph_resolution(),
            ):
                yield (directory_analysis_snapshot(root, GuardConfig()),), {}
            with patch.dict(os.environ, REPO_QUALITY_GUARD_CACHE_DIR=str(cold)):
                yield (directory_analysis_snapshot(root, GuardConfig()),), {}

    def get_output_data(self):
        for stage in GRAPH_EXPECTED:
            observation = {}
            yield stage, observation, False
            yield stage, observation, True

    def equals(self, expected, actual):
        stage, observation, cold = expected
        _, collected, rebound, override_count = stage
        graph = (actual.nodes, actual.edges, actual.topology_source)
        if cold:
            return graph == observation["graph"]
        observation["graph"] = graph
        return (
            bool(actual.unresolved_source_calls("dynamic.run"))
            and sorted(actual.collected_paths) == collected
            and sorted(relation_rebindings.get()) == rebound
            and sum(edge.kind == "OVERRIDES" for edge in actual.edges) == override_count
        )


class WarmSourceCallPartitionCase(TestCase):
    """The incremental QG209 consumer returns the complete expected findings."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return source_bound_call_findings

    def get_input_data(self):
        for root, warm, _ in partition_revisions():
            with patch.dict(os.environ, REPO_QUALITY_GUARD_CACHE_DIR=str(warm)):
                yield (directory_analysis_snapshot(root, GuardConfig()),), {}

    def get_output_data(self):
        for label, *_ in GRAPH_EXPECTED:
            yield (MISSING_ARGUMENT,) if label == "two_edits" else ()

    def equals(self, expected, actual):
        return actual == expected


class ColdSourceCallPartitionCase(TestCase):
    """The independent cold QG209 rule agrees with the same finding oracle."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return SourceBoundCallRule.evaluate

    def get_input_data(self):
        for root, _, cold in partition_revisions():
            with patch.dict(os.environ, REPO_QUALITY_GUARD_CACHE_DIR=str(cold)):
                yield (
                    (
                        SourceBoundCallRule(),
                        directory_analysis_snapshot(root, GuardConfig()),
                    ),
                    {},
                )

    def get_output_data(self):
        for label, *_ in GRAPH_EXPECTED:
            yield (MISSING_ARGUMENT,) if label == "two_edits" else ()

    def equals(self, expected, actual):
        return tuple(actual) == expected
