"""Public Catalog and BM25 tests using declarations from a real native provider."""

from rqgtest import CaseConfig, TestCase

from test_support.catalog_incremental_inputs import observed_catalog


class IncrementalNativeCatalogCase(TestCase):
    """Read two changed files, reuse enrichment and retain cold-equivalent search."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return observed_catalog

    def get_input_data(self):
        yield ((),)

    def get_output_data(self):
        yield True

    def equals(self, expected, actual):
        edited = actual["edited"]
        configured = actual["configured"]
        return (
            expected
            and actual["ctime_changed_mtime_equal"] == [True, True]
            and actual["noop"]["hashed_files"] == 0
            and actual["noop"]["native_declarations_queries"] == 0
            and edited["changed_files"] == edited["hashed_files"] == 2
            and edited["enrichment_worktree_reads"] == 0
            and edited["native_declarations_queries"] == 2
            and edited["python_enrichment_files"] == 2
            and edited["enrichment_records_reused"] >= 2
            and edited["index_added_records"] == edited["index_removed_records"] == 1
            and actual["changed_documents"]["beta.py"]["doc"]
            == "Launch a large rocket."
            and actual["changed_documents"]["beta.py"]["signature"]
            == "launch(name: str) -> str"
            and configured["changed_files"] == 0
            and configured["hashed_files"] == 1
            and configured["native_declarations_queries"] == 2
            and actual["catalog_full_equal"]
            and actual["final_paths"]
            == ["beta.py", "exports.py", "memento.py", "new.py", "unchanged.py"]
            and actual["ranked_symbols"][0][0] == "memento.treasure"
            and actual["ranked_symbols"][1][0] == "beta.launch"
            and actual["ranked_symbols"][3] == actual["ranked_symbols"][5] == []
            and all(actual["scores_equal"])
            and all(
                row["index_added_records"] == row["index_removed_records"] == 0
                and row["index_reused_records"] >= 4
                and row["hashed_files"] == 0
                for row in actual["warm_query_work"]
            )
        )
