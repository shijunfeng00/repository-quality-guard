"""Ruff lint/formatter worktree reuse with independent cold and INDEX oracles."""

from rqgtest import CaseConfig, TestCase

from test_support.ruff_incremental_inputs import ruff_incremental_observation


class IncrementalRuffWorktreeCase(TestCase):
    """Keep unchanged diagnostics and run the real Ruff only for changed sources."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return ruff_incremental_observation

    def get_input_data(self):
        yield ((),)

    def get_output_data(self):
        yield True

    def equals(self, expected, actual):
        lint_or_format = [
            row["args"]
            for row in actual["edits"]["commands"]
            if "--show-files" not in row["args"]
        ]
        return (
            expected
            and actual["version"] == "ruff 0.15.20"
            and all(
                actual[label]["matches_cold"]
                for label in (
                    "first",
                    "unchanged",
                    "edits",
                    "topology",
                    "changed_profile",
                )
            )
            and all(
                "--show-files" in row["args"] for row in actual["unchanged"]["commands"]
            )
            and len(lint_or_format) == 2
            and [argv[0] for argv in lint_or_format] == ["check", "format"]
            and all(argv[-3:] == ["--", "a.py", "b.py"] for argv in lint_or_format)
            and ("retained.py", "RUF:F821") in actual["edits"]["findings"]
            and ("a.py", "RUF:F401") not in actual["edits"]["findings"]
            and ("relocated.py", "RUF:F821") in actual["topology"]["findings"]
            and not any(
                path in {"moved.py", "dropped.py"}
                for path, _ in actual["topology"]["findings"]
            )
            and actual["config_length_and_mtime"]
            and all(
                code != "RUF:F821" for _, code in actual["changed_profile"]["findings"]
            )
            and "Ruff lint" in actual["failure"]["error"]
            and len(actual["staged"]) == 1
            and "ONLY_IN_INDEX" in actual["staged"][0]["message"]
            and not actual["normal"]
        )
