"""Full semantic snapshot cache: real TypeScript subprocesses and content changes."""

from rqgtest import CaseConfig, TestCase
from test_support.script_project_cache_probe import exercise_project_cache


class ScriptProjectSnapshotCacheCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return exercise_project_cache

    def get_input_data(self):
        yield (), {}

    def get_output_data(self):
        yield (
            ["miss", "hit", "miss", "hit", "miss"],
            True, True, True, True, True, True, True, True, True, True, True, True, True, True, True, True, True, True, True, "src/a.ts", 1,
        )

    def equals(self, expected, actual):
        return expected == actual
