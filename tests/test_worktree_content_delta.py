"""Actual Git worktree read counts and public audit path-removal contracts."""

from rqgtest import CaseConfig, TestCase

from runtime.src.analysis_snapshot import worktree_analysis_snapshot
from runtime.src.scan_snapshot import scan_target_cached
from test_support.worktree_content_inputs import (
    fallback_inputs,
    fallback_measurement,
    readset_inputs,
    readset_matches,
    removal_audit_inputs,
    removal_audit_matches,
    removal_snapshot_inputs,
    removal_snapshot_matches,
)


class WorktreeContentReadsetCase(TestCase):
    """On ext4, a 10k-file committed tree reads/parses 10000, 0, then 2 units."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return worktree_analysis_snapshot

    def get_input_data(self):
        yield from readset_inputs()

    def get_output_data(self):
        yield from ("cold_start", "unchanged", "two_changes", "cold_final")

    def equals(self, expected, actual):
        return readset_matches(expected, actual)


class WorktreePathRemovalCase(TestCase):
    """Deleted and renamed files retire findings across warm and cold audits."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return scan_target_cached

    def get_input_data(self):
        yield from removal_audit_inputs()

    def get_output_data(self):
        yield from (
            "initial",
            "normal",
            "warm_normal",
            "staged",
            "cold_staged",
            "cold_normal",
        )

    def equals(self, expected, actual):
        _, report, _, _, _ = actual
        return removal_audit_matches(expected, report)


class WorktreeRemovalSourceCase(TestCase):
    """Removal and rename update the source graph without reparsing the moved body."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return worktree_analysis_snapshot

    def get_input_data(self):
        yield from removal_snapshot_inputs()

    def get_output_data(self):
        yield "initial"
        yield "edited"

    def equals(self, expected, actual):
        if expected == "initial":
            return actual.paths == (
                "client.py",
                "disappears.py",
                "exported.py",
                "old.py",
            )
        return expected == "edited" and removal_snapshot_matches(actual)


class WorktreeSymlinkFallbackCase(TestCase):
    """Read symlink targets and paths with a symlink parent on every observation."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return worktree_analysis_snapshot

    def get_input_data(self):
        yield from fallback_inputs()

    def get_output_data(self):
        yield "first"
        yield "changed"

    def equals(self, expected, actual):
        if expected == "first":
            return dict(actual.worktree_reads.fallback_files) == {"symlink": 1}
        opened, parsed = fallback_measurement()
        return (
            expected == "changed"
            and dict(actual.worktree_reads.fallback_files)
            == {"symlink": 1, "symlink_ancestor": 1}
            and opened == ["link.py", "nested/item.py"]
            and not parsed
            and actual.units["nested/item.py"].source == "value = 2\n"
            and actual.units["link.py"].source == "value = 1\n"
        )
