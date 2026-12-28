"""Independent Git fixtures for the native API catalog and BM25 lifecycle."""

import io
import json
from contextlib import redirect_stdout
from contextvars import ContextVar
from pathlib import Path
import os
import time
from unittest.mock import patch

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


QUERIES = ("treasure", "launch", "memento", "vanishing", "journey", "gibberish")
CATALOG_PHASES = (
    "initial",
    "noop",
    "edited",
    "paths",
    "configured",
    *(f"warm:{query}" for query in QUERIES),
    "cold",
    *(f"cold:{query}" for query in QUERIES),
)
_CATALOG_CONTEXT = ContextVar("catalog_cli_context")


def catalog_inputs():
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
        state = {"warm_hits": {}, "output": output, "cold_output": cold_output}
        source_root = Path(__file__).resolve().parents[2]

        def invocation(action, target, query=None):
            args = ["api", action]
            if query is not None:
                args.append(query)
            args.extend(("--repo", str(root), "--output", str(target), "--json"))
            stream = io.StringIO()
            token = _CATALOG_CONTEXT.set((state, stream))
            try:
                with redirect_stdout(stream):
                    yield ((args,), {"root": source_root})
            finally:
                _CATALOG_CONTEXT.reset(token)

        yield from invocation("build", output)
        yield from invocation("search", output, "treasure")
        state["identity"] = [
            _replace_mtime(root / "alpha.py", "return 7", "return 9"),
            _replace_mtime(root / "beta.py", "small", "large"),
        ]
        time.sleep(0.06)
        yield from invocation("build", output)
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
        yield from invocation("build", output)
        _text(
            root / "pyproject.toml", "[tool.repo_quality_guard]\n# metadata mutation\n"
        )
        time.sleep(0.06)
        yield from invocation("build", output)
        for query in QUERIES:
            yield from invocation("search", output, query)
        with patch.dict(
            os.environ, {"REPO_QUALITY_GUARD_CACHE_DIR": str(workspace / "cold-cache")}
        ):
            yield from invocation("build", cold_output)
            for query in QUERIES:
                yield from invocation("search", cold_output, query)


def catalog_matches(phase, exit_code):
    state, stream = _CATALOG_CONTEXT.get()
    build = phase in {"initial", "edited", "paths", "configured", "cold"}
    if exit_code not in ((0, 6) if build else (0,)):
        return False
    result = json.loads(stream.getvalue())
    if phase == "initial" or phase == "paths":
        return True
    if phase == "noop":
        metrics = _metrics(result["metrics"])
        return (
            metrics["hashed_files"] == 0 and metrics["native_declarations_queries"] == 0
        )
    if phase == "edited":
        row = _metrics(result)
        documents = {
            item["path"]: {"doc": item["docstring"], "signature": item["signature"]}
            for item in _catalog(state["output"])["records"]
        }
        return (
            state["identity"] == [True, True]
            and row["changed_files"] == row["hashed_files"] == 2
            and row["enrichment_worktree_reads"] == 0
            and row["native_declarations_queries"] == 2
            and row["python_enrichment_files"] == 2
            and row["enrichment_records_reused"] >= 2
            and row["index_added_records"] == row["index_removed_records"] == 1
            and documents["beta.py"]["doc"] == "Launch a large rocket."
            and documents["beta.py"]["signature"] == "launch(name: str) -> str"
        )
    if phase == "configured":
        row = _metrics(result)
        final = _catalog(state["output"])
        state["final"] = final
        return (
            row["changed_files"] == 0
            and row["hashed_files"] == 1
            and row["native_declarations_queries"] == 2
            and sorted(final["files"])
            == ["beta.py", "exports.py", "memento.py", "new.py", "unchanged.py"]
        )
    if phase == "cold":
        return state["final"] == _catalog(state["cold_output"])
    kind, query = phase.split(":", 1)
    hits = result["hits"]
    if kind == "cold":
        return hits == state["warm_hits"][query]
    state["warm_hits"][query] = hits
    row = _metrics(result["metrics"])
    symbols = [item["record"]["symbol"] for item in hits]
    rank_ok = (
        bool(symbols) and symbols[0] == "memento.treasure"
        if query == "treasure"
        else bool(symbols) and symbols[0] == "beta.launch"
        if query == "launch"
        else not symbols
        if query in ("vanishing", "gibberish")
        else True
    )
    return (
        rank_ok
        and row["index_added_records"] == row["index_removed_records"] == 0
        and row["index_reused_records"] >= 4
        and row["hashed_files"] == 0
    )
