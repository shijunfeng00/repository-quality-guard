"""Exercise the external native store through the public Graph and API entries."""

import os
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch

from rqgtest import CaseConfig, TestCase
from runtime.src.api_catalog import search_api_catalog
from runtime.src.config import GuardConfig
from runtime.src.evidence_lookup import query_graph


class ExternalGraphStoreCase(TestCase):
    """Changes and separate roots are reconciled while the store stays outside."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return query_graph

    def get_input_data(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            with patch.dict(os.environ, {"REPO_QUALITY_GUARD_CACHE_DIR": str(base / "cache")}):
                os.environ.pop("BIFROST_CACHE_DIR", None)
                os.environ.pop("BIFROST_CACHE_ROOT", None)
                one, two = base / "one", base / "two"
                for root in (one, two):
                    root.mkdir()
                    subprocess.run(["git", "init", "-q", str(root)], check=True)
                    (root / "x.py").write_text("def first():\n    pass\n")
                yield ((one, "declarations"),)
                yield ((two, "declarations"),)
                (one / "x.py").unlink()
                (one / "y.py").write_text("def second():\n    pass\n")
                yield ((one, "declarations"),)
                yield ((two, "declarations"),)

    def get_output_data(self):
        yield {"x.py"}, 1
        yield {"x.py"}, 2
        yield {"y.py"}, 2
        yield {"x.py"}, 2

    def equals(self, expected, actual):
        paths, count = expected
        base = Path(os.environ["REPO_QUALITY_GUARD_CACHE_DIR"]).parent
        native = base / "cache" / "api-graph"
        return (
            {row["source_path"] for row in actual.records} == paths
            and len([path for path in native.iterdir() if path.name.startswith(("one-", "two-"))]) == count
            and not (base / "one" / ".bifrost").exists()
            and not (base / "two" / ".bifrost").exists()
        )


class ExternalApiStoreCase(TestCase):
    """API uses an explicitly selected native directory like Graph."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return search_api_catalog

    def get_input_data(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "project"
            root.mkdir()
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            (root / "x.py").write_text("def exported():\n    pass\n")
            subprocess.run(["git", "add", "x.py"], cwd=root, check=True)
            with patch.dict(os.environ, {"REPO_QUALITY_GUARD_CACHE_DIR": str(base / "cache"),
                                         "BIFROST_CACHE_DIR": str(base / "explicit")}):
                os.environ.pop("BIFROST_CACHE_ROOT", None)
                yield ((root, base / "output", GuardConfig.load(root), "exported"),)

    def get_output_data(self):
        yield "exported"

    def equals(self, expected, actual):
        hits, _ = actual
        base = Path(os.environ["REPO_QUALITY_GUARD_CACHE_DIR"]).parent
        return (
            any(hit.record.symbol.endswith(expected) for hit in hits)
            and (base / "explicit").is_dir()
            and not (base / "cache" / "api-graph").exists()
            and not (base / "project" / ".bifrost").exists()
        )
