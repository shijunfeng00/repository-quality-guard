"""Link native callable references to proved invocations through stable aliases."""

from pathlib import Path
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase

from runtime.src.evidence_lookup import query_graph


class BoundMethodAliasInvocationCase(TestCase):
    """A stable Go method value has native dispatch, while a rebound alias stays open."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return query_graph

    def get_input_data(self):
        for rebound in (False, True):
            source = (
                "package main\n"
                "type Service struct{}\n"
                "func (Service) target() int { return 1 }\n"
                "func (Service) other() int { return 0 }\n"
                "func aliasCall() int {\n"
                "    service := Service{}\n"
                "    alias := service.target\n"
                + ("    alias = service.other\n" if rebound else "\n")
                + "    return alias()\n"
                "}\n"
            )
            with TemporaryDirectory(prefix="rqg-go-method-alias-") as directory:
                root = Path(directory)
                (root / "go.mod").write_text("module example.com/probe\n\ngo 1.22\n")
                (root / "main.go").write_text(source, encoding="utf-8")
                yield (
                    (root, "calls"),
                    {
                        "direction": "incoming",
                        "target_fqn": "example.com/probe.Service.target",
                    },
                )

    def get_output_data(self):
        yield True
        yield False

    def equals(self, expected, actual):
        (entry,) = actual.coverage["entry_coverage"]
        references = entry["reference_invocations"]
        if not (entry["source_snapshot_sha256"] == actual.snapshot["sha256"]):
            return False
        if not (entry["entry_inventory"] == "open"):
            return False
        if entry["written_caller_scope"] is not None:
            return False
        if not (references["native_reference_query_complete"]):
            return False
        if not (references["proven_reference_count"] == 1):
            return False
        if not (not entry["callable_argument_references"]):
            return False
        if not expected:
            if not (references["unclassified_reference_count"] == 1):
                return False
            if not (not references["sites"]):
                return False
            return True
        if not (references["unclassified_reference_count"] == 0):
            return False
        (site,) = references["sites"]
        return (
            site["caller_qualified_name"] == "example.com/probe.aliasCall"
            and site["source_path"] == "main.go"
            and site["source_sha256"] == entry["source_sha256"]
            and site["call_range"]["start_line"] == 9
            and site["dispatch_coverage"] == "exhaustive"
        )


class RepeatedBoundMethodAliasInvocationCase(TestCase):
    """Retain both proved calls reached from one callable reference."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return query_graph

    def get_input_data(self):
        with TemporaryDirectory(prefix="rqg-go-repeated-method-alias-") as directory:
            root = Path(directory)
            (root / "go.mod").write_text("module example.com/probe\n\ngo 1.22\n")
            (root / "main.go").write_text(
                "package main\n"
                "type Service struct{}\n"
                "func (Service) target() int { return 1 }\n"
                "func aliasCall() int {\n"
                "    service := Service{}\n"
                "    alias := service.target\n"
                "    return alias() + alias()\n"
                "}\n",
                encoding="utf-8",
            )
            yield (
                (root, "calls"),
                {
                    "direction": "incoming",
                    "target_fqn": "example.com/probe.Service.target",
                },
            )

    def get_output_data(self):
        yield [(7, 7, "exhaustive"), (7, 7, "exhaustive")]

    def equals(self, expected, actual):
        (entry,) = actual.coverage["entry_coverage"]
        references = entry["reference_invocations"]
        if not (entry["source_snapshot_sha256"] == actual.snapshot["sha256"]):
            return False
        if not (entry["entry_inventory"] == "open"):
            return False
        if entry["written_caller_scope"] is not None:
            return False
        if not (references["native_reference_query_complete"]):
            return False
        if not (references["proven_reference_count"] == 1):
            return False
        if not (references["unclassified_reference_count"] == 0):
            return False
        sites = references["sites"]
        if not (
            len({site["call_range"]["start_byte"] for site in sites}) == len(sites)
        ):
            return False
        return [
            (
                site["call_range"]["start_line"],
                site["call_range"]["end_line"],
                site["dispatch_coverage"],
            )
            for site in sites
            if site["caller_qualified_name"] == "example.com/probe.aliasCall"
            and site["source_path"] == "main.go"
            and site["source_sha256"] == entry["source_sha256"]
        ] == expected


class AliasEscapingUseCase(TestCase):
    """An alias may be called directly and independently passed as a callback."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return query_graph

    def get_input_data(self):
        for escaping in (True, False):
            source = (
                "package main\n"
                "type Service struct{}\n"
                "func (Service) target() int { return 1 }\n"
                "func register(f func() int) { _ = f }\n"
                "func aliasCall() int {\n"
                "    service := Service{}\n"
                "    alias := service.target\n"
                + ("    register(alias)\n" if escaping else "")
                + "    return alias()\n"
                "}\n"
            )
            with TemporaryDirectory(prefix="rqg-go-alias-escape-") as directory:
                root = Path(directory)
                (root / "go.mod").write_text("module example.com/probe\n\ngo 1.22\n")
                (root / "main.go").write_text(source, encoding="utf-8")
                yield (
                    (root, "calls"),
                    {
                        "direction": "incoming",
                        "target_fqn": "example.com/probe.Service.target",
                    },
                )

    def get_output_data(self):
        yield True
        yield False

    def equals(self, escaping, actual):
        (entry,) = actual.coverage["entry_coverage"]
        references = entry["reference_invocations"]
        sites = references["sites"]
        return (
            entry["entry_inventory"] == "open"
            and references["native_reference_query_complete"]
            and references["proven_reference_count"] == 1
            and references["unclassified_reference_count"] == int(escaping)
            and len(sites) == 1
            and sites[0]["caller_qualified_name"] == "example.com/probe.aliasCall"
            and sites[0]["dispatch_coverage"] == "exhaustive"
        )
