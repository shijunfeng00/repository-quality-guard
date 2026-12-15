"""书面调用域可以闭合，递归、逃逸、预算和外部运行时边界必须独立保留。"""

from pathlib import Path
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase
from runtime.src.evidence_lookup import query_graph


class WrittenInvocationDomainCase(TestCase):
    """依据源码调用位置和绑定语义核验公开范围证书，不修改旧调用清单合同。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return query_graph

    def get_input_data(self):
        direct = "def target():\n    return 1\ndef caller():\n    return target() + target()\n"
        cases = (
            ({"sample.py": direct}, "sample.target", {}),
            ({"sample.py": "def target():\n    return 1\n"}, "sample.target", {}),
            ({"sample.py": "def target(n):\n    return target(n - 1) if n else 1\n"}, "sample.target", {}),
            ({"service.py": "def target():\n    return 1\n",
              "client.py": "from service import target\ndef caller():\n    return target()\n"},
             "service.target", {}),
            ({"sample.py": direct + "def dynamic(name):\n    return globals()[name]()\n"}, "sample.target", {}),
            ({"sample.py": "def target():\n    return 1\ndef expose():\n    return target\n"}, "sample.target", {}),
            ({"sample.py": "def target():\n    return 1\ndef handoff(callback):\n    return callback\ndef caller():\n    return handoff(target)\n"},
             "sample.target", {}),
            ({"service.py": "def target():\n    return 1\n",
              "client.py": "import service\ndef caller():\n    return service.target()\n"},
             "service.target", {}),
            ({"service.py": "def target():\n    return 1\n",
              "client.py": "from service import target as invoke\ndef caller():\n    return invoke()\n"},
             "service.target", {}),
            ({"service.py": "def target():\n    return 1\n",
              "first.py": "from service import target\ndef first():\n    return target()\n",
              "second.py": "from service import target\ndef second():\n    return target()\n"},
             "service.target", {"max_files": 1}),
            ({"service.py": "def target():\n    return 1\n",
              "client.py": "from service import target as invoke\ndef caller(invoke):\n    return invoke()\n"},
             "service.target", {}),
            ({"service.py": "def target():\n    return 1\n",
              "client.py": "from service import target as invoke\ndef replacement():\n    return 2\nif unknown:\n    invoke = replacement\ndef caller():\n    return invoke()\n"},
             "service.target", {}),
            ({"service.py": "def target():\n    return 1\n",
              "first.py": "from service import target as invoke\ndef first():\n    return invoke()\n",
              "second.py": "from service import target as invoke\ndef second():\n    return invoke()\n"},
             "service.target", {"max_files": 1}),
            ({"service.py": "def target():\n    return 1\n",
              "client.py": "from service import target as invoke\ndef caller():\n    return invoke()\ndef dynamic(name):\n    return globals()[name]()\n"},
             "service.target", {}),
        )
        for files, target, limits in cases:
            with TemporaryDirectory(prefix="rqg-written-invocations-") as directory:
                root = Path(directory)
                for filename, source in files.items():
                    (root / filename).write_text(source, encoding="utf-8")
                yield (root, "calls"), {"direction": "incoming", "target_fqn": target, **limits}

    def get_output_data(self):
        yield "complete", False, {("sample.py", "sample.caller", 4)}, 2, None, True, 0
        yield "complete", True, set(), 0, None, True, 0
        yield "complete", False, {("sample.py", "sample.target", 2)}, 1, None, True, 0
        yield "complete", False, {("client.py", "client.caller", 3)}, 1, None, True, 0
        yield "complete", False, {("sample.py", "sample.caller", 4)}, 2, None, True, 0
        yield "open", False, set(), 0, "unclassified_callable_reference", None, 0
        yield "open", False, set(), 0, "callable_argument_escape", None, 0
        yield "open", False, {("client.py", "client.caller", 3)}, 1, "written_call_dispatch_open", None, 0
        yield "complete", False, {("client.py", "client.caller", 3)}, 1, None, False, 1
        yield "open", False, None, 1, "native_reference_query_incomplete", None, 0
        yield "complete", True, set(), 0, None, False, 1
        yield "open", False, set(), 0, "native_selected_inverse_incomplete", False, 1
        yield "open", False, None, 1, "native_reference_query_incomplete", None, 0
        yield "complete", False, {("client.py", "client.caller", 3)}, 1, None, False, 1

    def equals(self, expected, actual):
        status, closed_empty, expected_sites, count, reason, reference_complete, alias_count = expected
        entry, = actual.coverage["entry_coverage"]
        if "written_invocation_coverage" not in entry:
            return False
        certificate = entry["written_invocation_coverage"]
        sites = certificate["sites"]
        aliases = certificate["excluded_import_alias_bindings"]
        locations = {(site["source_path"], site["caller_qualified_name"],
                      site["call_range"]["start_line"]) for site in sites}
        return (
            certificate["domain"] == "selected_native_binding_references"
            and certificate["status"] == status
            and certificate["closed_empty"] is closed_empty
            and certificate["source_snapshot_sha256"] == actual.snapshot["sha256"]
            and certificate["target_declaration_id"] == entry["declaration_id"]
            and certificate["target_source_sha256"] == entry["source_sha256"]
            and certificate["execution"] == {
                "cancelled": False,
                "soft_deadline_passed": False,
                "semantic_request_stopped": False,
            }
            and (reason != "native_reference_query_incomplete"
                 or (certificate["reference_query_completion"] == "candidate_files_budget_exhausted"
                     and certificate["candidate_files_truncated"]
                     and not certificate["native_reference_admission_complete"]
                     and certificate["max_files"] == 1))
            and (reference_complete is None
                 or certificate["native_reference_query_complete"] is reference_complete)
            and len(aliases) == alias_count
            and all(alias["source_path"] == "client.py"
                    and alias["source_range"]["start_byte"] == 30
                    and alias["source_range"]["end_byte"] == 36
                    and len(alias["source_sha256"]) == 64
                    and alias["native_role"] == "import_alias"
                    and alias["native_class"] == "non_reference"
                    for alias in aliases)
            and entry["entry_inventory"] == "open"
            and entry["written_caller_inventory"] == "unknown"
            and entry["written_caller_scope"] is None
            and "external_and_reflective_entries_not_certified" in entry["open_reasons"]
            and certificate["excluded_entry_domains"] == [
                "external_runtime_entries",
                "reflection_and_unrepresented_implicit_invocations",
                "runtime_binding_mutations_outside_selected_environment",
            ]
            and ((expected_sites is None and len(sites) <= count)
                 or (locations == expected_sites and len(sites) == count))
            and ((reason is None and not certificate["open_reasons"]
                  and certificate["native_inverse_complete"]
                  and certificate["native_reference_admission_complete"]
                  and certificate["reference_query_completion"] == "complete"
                  and not certificate["candidate_files_truncated"]
                  and not certificate["source_bytes_truncated"]
                  and not certificate["result_truncated"]
                  and certificate["native_generation"] is not None
                  and all(site["dispatch_coverage"] == "exhaustive" for site in sites))
                 or reason in certificate["open_reasons"])
            and len({(site["source_path"], site["call_range"]["start_byte"],
                      site["caller_declaration_id"]) for site in sites}) == len(sites)
        )
