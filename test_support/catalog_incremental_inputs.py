"""Independent Git fixtures for the native API catalog and BM25 lifecycle."""

import json
import os
import time
from dataclasses import asdict
from unittest.mock import patch

from runtime.src.api_catalog import build_api_catalog, search_api_catalog
from runtime.src.config import GuardConfig
from test_support.native_schema_support import audit_workspace
from test_support.worktree_content_inputs import _init_git


def _catalog(path):
    return json.loads((path / "catalog.json").read_text(encoding="utf-8"))


def _text(path, value):
    path.write_text(value, encoding="utf-8")


def _replace_mtime(path, old, new):
    status = path.stat()
    content = path.read_text(encoding="utf-8")
    changed = content.replace(old, new)
    if len(content) != len(changed) or content == changed:
        raise ValueError("Fixture requires a distinct equal-length mutation")
    _text(path, changed)
    os.utime(path, ns=(status.st_atime_ns, status.st_mtime_ns))
    after = path.stat()
    return (
        status.st_ctime_ns < after.st_ctime_ns
        and status.st_mtime_ns == after.st_mtime_ns
    )


def _metrics(row):
    keys = (
        "mode",
        "changed_files",
        "hashed_files",
        "metadata_paths",
        "source_read_bytes",
        "native_declarations_queries",
        "enrichment_records_reused",
        "enrichment_records_updated",
        "enrichment_worktree_reads",
        "enrichment_cache_reads",
        "python_enrichment_files",
        "index_added_records",
        "index_removed_records",
        "index_reused_records",
    )
    return {
        key: row.get(key, row.get("refresh_mode", 0) if key == "mode" else 0)
        for key in keys
    }


def catalog_observation():
    """Produce live, incrementally refreshed, and clean catalog/search observations."""
    queries = ("treasure", "launch", "memento", "vanishing", "journey", "gibberish")
    sources = {
        "alpha.py": (
            'def treasure() -> int:\n    """Treasure vault."""\n    return 7\n'
        ),
        "beta.py": (
            'def launch(name: str) -> str:\n    """Launch a small rocket."""\n'
            "    return name\n"
        ),
        "removed.py": (
            'def vanishing() -> int:\n    """Vanishing coin."""\n    return 1\n'
        ),
        "unchanged.py": (
            'def journey() -> int:\n    """Journey planner."""\n    return 8\n'
        ),
        "exports.py": "from removed import vanishing\n\n__all__ = ['vanishing']\n",
        "pyproject.toml": "[tool.repo_quality_guard]\n",
    }
    with audit_workspace() as workspace:
        root = workspace / "project"
        root.mkdir()
        output = workspace / "catalog"
        cold_output = workspace / "cold-catalog"
        for name, source in sources.items():
            _text(root / name, source)
        _init_git(root)
        config = GuardConfig()
        initial = build_api_catalog(root, output, config)
        _, noop = search_api_catalog(root, output, config, "treasure")
        identity = [
            _replace_mtime(root / "alpha.py", "return 7", "return 9"),
            _replace_mtime(root / "beta.py", "small", "large"),
        ]
        time.sleep(0.06)
        edited = build_api_catalog(root, output, config)
        changed_documents = _catalog(output)["records"]
        (root / "removed.py").unlink()
        (root / "alpha.py").rename(root / "memento.py")
        _text(
            root / "exports.py",
            "from memento import treasure\n\n__all__ = ['treasure']\n",
        )
        _text(
            root / "new.py",
            'def memento() -> int:\n    """A memento."""\n    return 6\n',
        )
        time.sleep(0.06)
        paths = build_api_catalog(root, output, config)
        _text(
            root / "pyproject.toml", "[tool.repo_quality_guard]\n# metadata mutation\n"
        )
        time.sleep(0.06)
        configured = build_api_catalog(root, output, config)
        final = _catalog(output)
        hits = []
        for query in queries:
            actual, work = search_api_catalog(root, output, config, query)
            hits.append(([asdict(item) for item in actual], work))

        with patch.dict(
            os.environ,
            {"REPO_QUALITY_GUARD_CACHE_DIR": str(workspace / "cold-cache")},
        ):
            cold = build_api_catalog(root, cold_output, config)
            cold_catalog = _catalog(cold_output)
            cold_hits = [
                [
                    asdict(item)
                    for item in search_api_catalog(root, cold_output, config, query)[0]
                ]
                for query in queries
            ]
    return {
        "initial": _metrics(initial),
        "noop": _metrics(noop),
        "edited": _metrics(edited),
        "paths": _metrics(paths),
        "configured": _metrics(configured),
        "cold": _metrics(cold),
        "ctime_changed_mtime_equal": identity,
        "changed_documents": {
            row["path"]: {"doc": row["docstring"], "signature": row["signature"]}
            for row in changed_documents
        },
        "catalog_full_equal": final == cold_catalog,
        "catalog_differences": [
            field for field in final if final[field] != cold_catalog[field]
        ],
        "final_paths": sorted(final["files"]),
        "ranked_symbols": [
            [item["record"]["symbol"] for item in actual] for actual, _ in hits
        ],
        "ranked_scores": [[item["score"] for item in actual] for actual, _ in hits],
        "scores_equal": [
            actual == expected
            for (actual, _), expected in zip(hits, cold_hits, strict=True)
        ],
        "warm_query_work": [_metrics(work) for _, work in hits],
    }


def observed_catalog():
    result = catalog_observation()
    print(json.dumps(result, ensure_ascii=False))
    return result
