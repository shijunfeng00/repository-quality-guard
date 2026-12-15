"""Keep written caller coverage separate from implicit and external entry scope."""

import argparse
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase

from runtime.src import evidence_lookup
from runtime.src.evidence_lookup import query_graph


class NativeEntryCoverageCase(TestCase):
    """Compare the common entry evidence for Go, Rust and reflective Python."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """Call the existing public incoming-relation query."""
        return query_graph

    def get_input_data(self):
        """Include both native-recognized and runtime-open entry points."""
        with TemporaryDirectory(prefix="rqg-go-entry-") as directory:
            root = Path(directory)
            (root / "go.mod").write_text("module example.com/probe\n\ngo 1.22\n")
            (root / "main.go").write_text(
                "package main\nfunc target() {}\nfunc main() { target() }\n"
            )
            for name in ("example.com/probe.target", "example.com/probe.main"):
                yield ((root, "calls"), {"direction": "incoming", "target_fqn": name})
        with TemporaryDirectory(prefix="rqg-rust-entry-") as directory:
            root = Path(directory)
            (root / "main.rs").write_text("fn target() {}\nfn main() { target(); }\n")
            yield ((root, "calls"), {"direction": "incoming", "target_fqn": "target"})
        with TemporaryDirectory(prefix="rqg-python-entry-") as directory:
            root = Path(directory)
            (root / "probe.py").write_text(
                "def target():\n    return 1\n"
                "def direct():\n    return target()\n"
                "def reflective(name):\n    return globals()[name]()\n"
            )
            yield (
                (root, "calls"),
                {"direction": "incoming", "target_fqn": "probe.target"},
            )

    def get_output_data(self):
        """Written completeness never implies the external entry inventory is closed."""
        yield ("complete", False, 1)
        yield ("complete", True, 0)
        yield ("complete", None, 1)
        yield ("unknown", None, 1)

    def equals(self, expected, actual):
        """Check the scope, source association and native facts separately."""
        entry_rows = actual.coverage.get("entry_coverage", [])
        if len(entry_rows) != 1:
            return False
        entry = entry_rows[0]
        target = actual.coverage["target_coverage"][0]
        written, implicit, count = expected
        return (
            entry["declaration_id"] == target["target_id"]
            and entry["source_snapshot_sha256"] == actual.snapshot["sha256"]
            and len(entry["source_sha256"]) == 64
            and entry["written_caller_inventory"]
            == target["caller_inventory"]
            == written
            and entry["implicit_runtime_entry"] is implicit
            and entry["entry_inventory"] == "open"
            and len(actual.records) == count
        )


class ContractEntryCoverageCase(TestCase):
    """Contract evidence exposes the native entry boundary for its analyzed targets."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """Call the public contract-evidence query."""
        return evidence_lookup.execute_query

    def get_input_data(self):
        """A written caller delivers a value within an open workspace."""
        source = (
            "from typing import TypedDict\n\n"
            "class Payload(TypedDict):\n    id: int\n\n"
            "def produce() -> Payload:\n"
            '    return {"id": 1}\n\n'
            "def consume(data: Payload):\n"
            "    return data\n\n"
            "def dispatch():\n    return consume(produce())\n"
        )
        with TemporaryDirectory(prefix="rqg-contract-entry-coverage-") as directory:
            (Path(directory) / "sample.py").write_text(source, encoding="utf-8")
            parser = argparse.ArgumentParser()
            evidence_lookup.add_arguments(parser)
            arguments = parser.parse_args(
                [
                    "--contract-evidence",
                    "--repo",
                    directory,
                    "--file",
                    "sample.py",
                    "--symbol",
                    "sample.consume",
                ]
            )
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                yield ((arguments,), {})

    def get_output_data(self):
        """The external and implicit boundaries remain open."""
        yield True

    def equals(self, expected, actual):
        """Match the target and SourceSnapshot without closing all paths."""
        if actual != 0:
            return False
        document = json.loads(sys.stdout.getvalue())
        closure = document["coverage"]["usage_closure"]
        entries = closure.get("entry_coverage", [])
        target = closure["target_declaration_id"]
        rows = [row for row in entries if row["declaration_id"] == target]
        if len(rows) != 1:
            return False
        row = rows[0]
        return (
            row["source_snapshot_sha256"] == document["source_snapshot"]["sha256"]
            and row["entry_inventory"] == "open"
            and row["implicit_runtime_entry"] is None
            and closure["whole_program_unused"] == "NOT_PROVEN"
            and closure["all_path_must"] == "NOT_PROVEN"
        ) is expected


class CrossLanguageCallbackCoverageCase(TestCase):
    """Reconcile native caller sites with callable arguments in the same source."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return query_graph

    def get_input_data(self):
        fixtures = (
            (
                "go",
                "main.go",
                "package main\nfunc target() int { return 1 }\n"
                "func submit(work func() int) int { return work() }\n"
                "func main() { submit(target); target() }\n",
                "example.com/probe.target",
            ),
            (
                "rust",
                "main.rs",
                "fn target() -> i32 { 1 }\n"
                "fn submit(work: fn() -> i32) -> i32 { work() }\n"
                "fn main() { submit(target); target(); }\n",
                "target",
            ),
            (
                "python",
                "probe.py",
                "def target():\n    return 1\n"
                "def submit(work):\n    return work() if callable(work) else work\n"
                "def launch():\n    return submit(target)\n"
                "def direct():\n    return submit(target())\n"
                "def shadowed(target):\n    return submit(target)\n"
                "def reflect(name):\n    return globals()[name]()\n",
                "probe.target",
            ),
        )
        for kind, file, source, target in fixtures:
            with TemporaryDirectory(prefix=f"rqg-{kind}-callbacks-") as directory:
                root = Path(directory)
                if kind == "go":
                    (root / "go.mod").write_text(
                        "module example.com/probe\n\ngo 1.22\n"
                    )
                (root / file).write_text(source, encoding="utf-8")
                yield ((root, "calls"), {"direction": "incoming", "target_fqn": target})

    def get_output_data(self):
        yield ("main.go", "incomplete")
        yield ("main.rs", "incomplete")
        yield ("probe.py", "unknown")

    def equals(self, expected, actual):
        path, inventory = expected
        entries = actual.coverage.get("entry_coverage", [])
        if len(entries) != 1:
            return False
        entry = entries[0]
        references = entry.get("callable_argument_references", [])
        if len(references) != 1 or len(actual.records) != 1:
            return False
        ref = references[0]
        written = actual.records[0]["call_range"]
        return (
            entry["written_caller_inventory"] == inventory
            and entry["written_caller_scope"] is None
            and entry["entry_inventory"] == "open"
            and "callable_passed_as_argument" in entry["open_reasons"]
            and ref["source_path"] == path
            and ref["source_sha256"] == entry["source_sha256"]
            and ref["argument_position"] == 0
            and ref["source_range"]["end_byte"] - ref["source_range"]["start_byte"] == 6
            and ref["call_range"]["end_byte"] < written["start_byte"]
        )


class WrittenReferenceInvocationsCase(TestCase):
    """Check reference-backed callers without claiming closed runtime entry."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return query_graph

    def get_input_data(self):
        for open_entry in (False, True):
            with TemporaryDirectory(prefix="rqg-written-callers-") as directory:
                root = Path(directory)
                (root / "service.py").write_text(
                    "def consume():\n    return 1\n", encoding="utf-8"
                )
                (root / "client.py").write_text(
                    "from service import consume as run\n"
                    "def direct():\n    return run() + run()\n"
                    "run()\n"
                    + (
                        "def receive(work):\n    return work\n"
                        "def forward():\n    return receive(run)\n"
                        "def shadow(run):\n    return run()\n"
                        "def reflective(name):\n"
                        "    from importlib import import_module\n"
                        "    return getattr(import_module('service'), name)()\n"
                        if open_entry
                        else ""
                    ),
                    encoding="utf-8",
                )
                yield (
                    (root, "calls"),
                    {"direction": "incoming", "target_fqn": "service.consume"},
                )

    def get_output_data(self):
        yield (3, 0)
        yield (4, 1)

    def equals(self, expected, actual):
        (entry,) = actual.coverage["entry_coverage"]
        evidence = entry.get("reference_invocations")
        if evidence is None:
            return False
        sites = evidence["sites"]
        spans = {
            (site["call_range"]["start_line"], site["call_range"]["start_byte"])
            for site in sites
        }
        return (
            entry["entry_inventory"] == "open"
            and entry["source_snapshot_sha256"] == actual.snapshot["sha256"]
            and entry["written_caller_inventory"] == "unknown"
            and evidence["proven_reference_count"] == expected[0]
            and evidence["unclassified_reference_count"] == 0
            and len(entry["callable_argument_references"]) == expected[1]
            and len(sites) == len(spans) == 3
            and sorted(line for line, _ in spans) == [3, 3, 4]
            and {row["caller_qualified_name"] for row in sites}
            == {"client", "client.direct"}
            and all(
                site["source_path"] == "client.py"
                and site["dispatch_coverage"] == "exhaustive"
                for site in sites
            )
        )


class CallableAliasCoverageCase(TestCase):
    """An indexed function reference does not certify the alias's callers."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return query_graph

    def get_input_data(self):
        fixtures = (
            (
                "main.go",
                "package main\nfunc target() int { return 1 }\n"
                "func aliasCall() int { alias := target; return alias() }\n",
                "example.com/probe.target",
            ),
            (
                "main.rs",
                "fn target() -> i32 { 1 }\n"
                "fn alias_call() -> i32 { let alias = target; alias() }\n",
                "target",
            ),
            (
                "probe.py",
                "def target():\n    return 1\n"
                "def alias_call():\n    alias = target\n    return alias()\n",
                "probe.target",
            ),
        )
        for file, source, target in fixtures:
            with TemporaryDirectory(prefix="rqg-callable-alias-") as directory:
                root = Path(directory)
                if file == "main.go":
                    (root / "go.mod").write_text(
                        "module example.com/probe\n\ngo 1.22\n"
                    )
                (root / file).write_text(source, encoding="utf-8")
                yield ((root, "calls"), {"direction": "incoming", "target_fqn": target})

    def get_output_data(self):
        yield ("incomplete", True)
        yield ("incomplete", True)
        yield ("unknown", None)

    def equals(self, expected, actual):
        (entry,) = actual.coverage["entry_coverage"]
        references = entry["reference_invocations"]
        inventory, reference_query_complete = expected
        return (
            entry["written_caller_inventory"] == inventory
            and entry["written_caller_scope"] is None
            and entry["entry_inventory"] == "open"
            and "unclassified_callable_reference" in entry["open_reasons"]
            and references["proven_reference_count"] == 1
            and references["unclassified_reference_count"] == 1
            and (
                reference_query_complete is None
                or references["native_reference_query_complete"]
                is reference_query_complete
            )
            and not references["sites"]
            and not entry["callable_argument_references"]
        )


class WrittenWorkspaceCertificateCase(TestCase):
    """Certify the written Rust callers only after both files are inspected."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return query_graph

    def get_input_data(self):
        with TemporaryDirectory(prefix="rqg-written-workspace-") as directory:
            root = Path(directory)
            (root / "main.rs").write_text(
                "mod routed;\npub fn target() -> i32 { 2 }\n"
                "fn first() -> i32 { target() }\n",
                encoding="utf-8",
            )
            (root / "routed.rs").write_text(
                "pub fn second() -> i32 { crate::target() }\n", encoding="utf-8"
            )
            for max_files in (None, 1):
                yield (
                    (root, "calls"),
                    {
                        "direction": "incoming",
                        "target_fqn": "target",
                        "max_files": max_files,
                    },
                )

    def get_output_data(self):
        yield ("complete", {"kind": "whole_workspace"}, {"main.rs", "routed.rs"})
        yield ("incomplete", None, {"main.rs"})

    def equals(self, expected, actual):
        (entry,) = actual.coverage["entry_coverage"]
        inventory, scope, paths = expected
        return (
            entry["source_snapshot_sha256"] == actual.snapshot["sha256"]
            and entry["entry_inventory"] == "open"
            and entry["written_caller_inventory"] == inventory
            and entry["written_caller_scope"] == scope
            and {row["source_path"] for row in actual.records} == paths
            and all(row["proof"] == "proven" for row in actual.records)
        )
