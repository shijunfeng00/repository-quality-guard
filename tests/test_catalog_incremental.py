"""Public Catalog and BM25 tests using declarations from a real native provider."""

from rqgtest import CaseConfig, TestCase

from scripts.rqg import main
from tests.utils.catalog_incremental_inputs import (
    CATALOG_PHASES,
    catalog_inputs,
    catalog_matches,
)


class IncrementalNativeCatalogCase(TestCase):
    """Read two changed files, reuse enrichment and retain cold-equivalent search."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return main

    def get_input_data(self):
        yield from catalog_inputs()

    def get_output_data(self):
        yield from CATALOG_PHASES

    def equals(self, expected, actual):
        return catalog_matches(expected, actual)
