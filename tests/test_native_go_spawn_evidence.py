"""Preserve source-bound Go spawn facts and their open scheduling boundary."""

from pathlib import Path
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase

from runtime.src.evidence_lookup import query_graph


class NativeGoSpawnEvidenceCase(TestCase):
    """Ordinary calls and Go detached calls retain distinct native identities."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return query_graph

    def get_input_data(self):
        source = (
            "package main\n"
            "func worker(x int) {}\n"
            "func dispatch(x int) {\n"
            "    worker(x)\n"
            "    go worker(x)\n"
            "    go func() { worker(x) }()\n"
            "}\n"
        )
        with TemporaryDirectory(prefix="rqg-native-go-spawn-") as directory:
            root = Path(directory)
            (root / "sample.go").write_text(source, encoding="utf-8")
            yield (
                (root, "flow-state"),
                {"file": "sample.go"},
            )

    def get_output_data(self):
        yield {
            4: ("ordinary", "same_evaluation"),
            5: ("detached", "different_task"),
            6: ("detached", "different_task"),
        }

    def equals(self, expected, actual):
        native = actual.coverage["native_semantics"]
        procedures = [
            p
            for p in native["procedures"]
            if p["identity"]["source"]["declaration_segments"]
            == ["sample.go", "dispatch"]
            and len(p["calls"]) == 3
        ]
        if len(procedures) != 1 or not procedures[0]["identity"]["snapshot_match"]:
            return False
        proc = procedures[0]
        observed = {
            c["source"]["source_range"]["start_line"]: (
                c["invocation_mode"],
                c["execution_timing"],
            )
            for c in proc["calls"]
        }
        spawn_gaps = [g for g in proc["gaps"] if g["capability"] == "concurrent_spawn"]
        return (
            observed == expected
            and len(spawn_gaps) >= 2
            and native["capabilities"]["concurrent_spawn"] != "complete"
            and all(
                c["dispatch"]["coverage"] == "exhaustive"
                and c["dispatch"]["outcome"] == "complete"
                for c in proc["calls"]
            )
        )
