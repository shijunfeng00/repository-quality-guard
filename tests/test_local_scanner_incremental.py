"""Incremental Python fact material, source-rule work and semantic invalidation."""

from rqgtest import CaseConfig, TestCase

from test_support.local_scanner_incremental_inputs import (
    local_dependency_observation,
    local_scanner_observation,
)


class IncrementalLocalScannerCase(TestCase):
    """Two body edits visit two modules and retain every unchanged Finding."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return local_scanner_observation

    def get_input_data(self):
        yield ((),)

    def get_output_data(self):
        yield True

    def equals(self, expected, actual):
        all_paths = ["alpha.py", "beta.py", "stable.py"]
        edited = ["alpha.py", "beta.py"]
        all_rules = ("partial_commit", "constructor", "handlers")
        return (
            expected
            and actual["visits"] == [all_paths, [], edited, all_paths, all_paths]
            and actual["local_rules"]
            == [
                {name: [all_paths] for name in all_rules},
                {},
                {name: [edited] for name in all_rules},
                {},
                {name: [all_paths] for name in all_rules},
            ]
            and actual["constructor_initial"] == ["alpha.py", "stable.py"]
            and actual["constructor_edited"] == ["beta.py", "stable.py"]
            and actual["strict_fallback"] == ["stable.py"]
            and actual["relaxed_fallback"] == []
            and actual["initial_and_warm_equal"]
            and actual["edited_and_isolated_cold_equal"]
            and actual["configured_and_isolated_cold_equal"]
            and actual["raw_facts_equal_cold"]
            and actual["mutable_state_released"]
        )


class IncrementalLocalSemanticReadCase(TestCase):
    """A changed external ancestry invalidates an otherwise unchanged module."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return local_dependency_observation

    def get_input_data(self):
        yield ((),)

    def get_output_data(self):
        yield True

    def equals(self, expected, actual):
        return (
            expected
            and actual["visits"] == [["adapter.py"], ["adapter.py"], []]
            and actual["before"]
            == [("unknown", ["external_base_candidate:third_party.Base"])]
            and actual["after"]
            == [
                (
                    "external_optional",
                    [
                        "external_base_candidate:third_party.Base",
                        "resolved_external_base:third_party.Base",
                    ],
                ),
            ]
            and actual["equal_warm"]
        )
