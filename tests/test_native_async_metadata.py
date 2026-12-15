"""Expose the native invocation contract separately from runtime coverage."""

from pathlib import Path
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase

from runtime.src.evidence_lookup import query_graph


class NativeInvocationMetadataCase(TestCase):
    """Keep deferred, immediate and lexical procedure facts distinct."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """Query the public native semantic projection."""
        return query_graph

    def get_input_data(self):
        """Use an async function and its nested async callee beside a sync function."""
        source = (
            "async def outer(value):\n"
            "    async def inner():\n"
            "        return value\n"
            "    return await inner()\n\n"
            "def ordinary(value):\n"
            "    return value\n"
        )
        with TemporaryDirectory(prefix="rqg-native-async-procedure-") as directory:
            root = Path(directory)
            (root / "sample.py").write_text(source, encoding="utf-8")
            yield (
                (root, "flow-state"),
                {"file": "sample.py"},
            )

    def get_output_data(self):
        """Expected native invocation attributes for the exact declarations."""
        yield {
            ("sample.py", "outer"): (True, False, "deferred"),
            ("sample.py", "outer", "inner"): (True, False, "deferred"),
            ("sample.py", "ordinary"): (False, False, "immediate"),
        }

    def equals(self, expected, actual):
        """Compare native attributes with the same snapshot and open async coverage."""
        native = actual.coverage["native_semantics"]
        rows = {
            tuple(row["identity"]["source"]["declaration_segments"]): row
            for row in native["procedures"]
        }
        if not expected.keys() <= rows.keys():
            return False
        observed = {}
        for key in expected:
            row = rows[key]
            if not row["identity"]["snapshot_match"] or "properties" not in row:
                return False
            properties = row["properties"]
            observed[key] = (
                properties["is_async"],
                properties["is_generator"],
                properties["invocation"],
            )
        outer = rows[("sample.py", "outer")]
        inner = rows[("sample.py", "outer", "inner")]
        return (
            observed == expected
            and inner["lexical_parent_id"] == outer["identity"]["procedure_id"]
            and native["capabilities"]["async_suspend_resume"] != "complete"
        )
