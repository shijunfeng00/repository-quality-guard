"""Ruff lint/formatter worktree reuse with independent cold and INDEX oracles."""

from rqgtest import CaseConfig, StatefulTestCase, TestCase

from runtime.src.ruff_runner import RuffRunner
from runtime.src.scan_snapshot import scan_target_cached
from tests.utils.ruff_incremental_inputs import (
    RUFF_PHASES,
    ruff_finding_records,
    ruff_revision_inputs,
    ruff_stage_evidence,
    ruff_worktree_stages,
)


class IncrementalRuffWorktreeCase(StatefulTestCase):
    """Run real incremental and cold Ruff operations in order over one cache."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return RuffRunner.run

    def get_input_data(self):
        yield from ruff_worktree_stages()

    def get_output_data(self):
        for phase in RUFF_PHASES:
            yield phase
            yield "cold"
        yield RuntimeError

    def equals(self, expected, actual):
        state = ruff_stage_evidence()
        if expected is RuntimeError:
            return isinstance(actual, RuntimeError) and "Ruff lint" in str(actual)
        records = ruff_finding_records(actual)
        if expected == "cold":
            return records == state.warm_findings
        state.warm_findings = records
        if state.version != "ruff 0.15.20":
            return False
        findings = {(row["path"], row["code"]) for row in records}
        if expected == "unchanged":
            return all("--show-files" in args for args, _ in state.commands)
        if expected == "edits":
            args = [argv for argv, _ in state.commands if "--show-files" not in argv]
            return (
                [argv[0] for argv in args] == ["check", "format"]
                and all(argv[-3:] == ["--", "a.py", "b.py"] for argv in args)
                and ("retained.py", "RUF:F821") in findings
                and ("a.py", "RUF:F401") not in findings
            )
        if expected == "topology":
            return ("relocated.py", "RUF:F821") in findings and not any(
                path in {"moved.py", "dropped.py"} for path, _ in findings
            )
        if expected == "changed_profile":
            return state.unchanged_config_metadata and all(
                code != "RUF:F821" for _, code in findings
            )
        return expected == "first"


class RuffRevisionBoundaryCase(TestCase):
    """Distinguish index Ruff failures from current working-tree diagnostics."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return scan_target_cached

    def get_input_data(self):
        yield from ruff_revision_inputs()

    def get_output_data(self):
        yield ()
        yield ("ONLY_IN_INDEX",)
        yield ()

    def equals(self, expected, actual):
        _, report, _, _, _ = actual
        messages = [
            row.message
            for row in report.findings
            if row.path == "staged.py" and row.code == "RUF:F821"
        ]
        return len(expected) == len(messages) and all(
            wanted in seen for wanted, seen in zip(expected, messages, strict=True)
        )
