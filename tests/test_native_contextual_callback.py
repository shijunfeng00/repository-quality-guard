"""Contextual callback target evidence is bounded and conditional."""

from pathlib import Path
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase
from runtime.src.evidence_lookup import query_graph


class NativeContextualCallbackCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return query_graph

    def get_input_data(self):
        source = (
            "package main\n"
            "var saved func() int\n"
            "func invoke(work func() int) int { return work() }\n"
            "func ignore(work func() int) int { return 0 }\n"
            "func store(work func() int) { saved = work }\n"
            "func positive() int { local := func() int { return 23 }; return invoke(local) }\n"
            "func noInvoke() int { local := func() int { return 23 }; return ignore(local) }\n"
            "func escaped() { local := func() int { return 23 }; store(local) }\n"
            "func main() { println(positive(), noInvoke()); escaped(); println(saved()) }\n"
        )
        for name, cap in (
            ("positive", 32),
            ("noInvoke", 32),
            ("escaped", 32),
            ("positive", 1),
        ):
            with TemporaryDirectory(prefix="rqg-c32-contextual-") as directory:
                root = Path(directory)
                (root / "go.mod").write_text("module example.com/probe\n\ngo 1.22\n")
                (root / "main.go").write_text(source, encoding="utf-8")
                yield (
                    (root, "calls"),
                    {
                        "file": "main.go",
                        "direction": "outgoing",
                        "target_fqn": f"example.com/probe.{name}",
                        "max_sites": cap,
                    },
                )

    def get_output_data(self):
        yield ("positive", True, False)
        yield ("noInvoke", False, False)
        yield ("escaped", False, False)
        yield ("positive", False, True)

    def equals(self, expected, actual):
        name, positive, clipped = expected
        semantic = actual.coverage["native_semantics"]
        section = semantic.get("contextual_callback_dispatch")
        if section is None:
            return False
        rows = section["receipts"]
        if (
            section["scope"] != "IF_EXACT_CONTEXT_REACHED"
            or section["global_entry"] != "unknown"
        ):
            return False
        if bool(section["truncated"]) != clipped:
            return False
        if not positive:
            return not rows
        return len(rows) == 1 and (
            rows[0]["actual_execution"] == "unknown"
            and rows[0]["proof"] == "proven"
            and rows[0]["completeness"] == "complete"
            and rows[0]["dispatch_coverage"] == "exhaustive"
            and rows[0]["formal_ordinal"] == 0
            and rows[0]["target"]["snapshot_match"]
            and rows[0]["target"]["source"]["declaration_segments"][-2:]
            == [name, "local"]
            and rows[0]["entering_call"]["procedure"]["source"]["declaration_segments"][
                -1
            ]
            == name
            and rows[0]["callback_call"]["procedure"]["source"]["declaration_segments"][
                -1
            ]
            == "invoke"
            and rows[0]["actual"]["procedure"]["snapshot_match"]
            and rows[0]["creation"]["procedure"]["snapshot_match"]
            and rows[0]["binding_provenance"]
            and all(
                r["proven"] and r["complete"] for r in rows[0]["binding_provenance"]
            )
        )
