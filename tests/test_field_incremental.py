"""Observe actual QG210 and field-initialization coverage after source updates."""

from rqgtest import CaseConfig, TestCase

from test_support.field_incremental_inputs import field_incremental_observation


class FieldWriteInvalidationCase(TestCase):
    """Unchanged reads lose earlier initialization evidence after writes or escape."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return field_incremental_observation

    def get_input_data(self):
        yield ((),)

    def get_output_data(self):
        yield True

    def equals(self, expected, actual):
        phases = actual["phases"]
        first = phases["initial"]
        later = phases["later_write"]
        removed = phases["absent_write"]
        escaped = phases["alias_escapes"]
        initial_read, method_read = "container.py:4", "container.py:7"
        neighbor = "neighbor.py:4"
        reported_late = later["qg210"].get(initial_read, {})
        evidence = reported_late.get("evidence", {})
        return (
            expected
            and actual["source_anchors_fixed"]
            and all(actual["cold_equal"].values())
            and first["field_verdicts"][initial_read] == ["MUST_AT_READ", [3]]
            and first["field_verdicts"][method_read] == ["MUST_AT_READ", [5]]
            and initial_read not in first["qg210"]
            and later["field_verdicts"][initial_read] == ["UNKNOWN", []]
            and later["field_verdicts"][method_read] == ["MUST_AT_READ", [5]]
            and reported_late["severity"] == "warning"
            and reported_late["confidence"] == "medium"
            and evidence["first_write_line"] == 5
            and evidence["source_sha256"] == actual["later_write_source_sha256"]
            and removed["field_verdicts"][method_read] == ["UNKNOWN", []]
            and escaped["field_verdicts"][method_read] == ["UNKNOWN", []]
            and initial_read not in removed["qg210"]
            and initial_read not in escaped["qg210"]
            and all(
                phase["qg210"][neighbor] == first["qg210"][neighbor]
                for phase in phases.values()
            )
            and all(
                phase["constructor_rule_paths"] == ["container.py"]
                and "neighbor.py" in phase["relation_reused"]
                for phase in (later, removed, escaped)
            )
        )
