"""Exercise Python analyzer scope and mixed-language session reuse."""

from __future__ import annotations

import json
import os
from pathlib import Path


def _session_queries():
    """Describe the ordered project-wide and Python-scoped Graph requests."""
    import_query = ["imports"]
    declarations_query = ["declarations"]
    references_query = [
        "references",
        "--target-fqn",
        "typing.Mapping",
        "--file",
        "typing.py",
    ]
    flow_query = ["flow-state", "--file", "app.py"]
    scope = ["--language", "python"]
    return {
        "full_imports": import_query,
        "full_declarations": declarations_query,
        "full_references": references_query,
        "full_flow": flow_query,
        "python_imports": [*import_query, *scope],
        "file_imports": [*import_query, "--file", "app.py", *scope],
        "python_declarations": [*declarations_query, *scope],
        "python_references": [*references_query, *scope],
        "python_flow": [*flow_query, *scope],
        "later_typescript": ["flow-state", "--file", "other.ts"],
        "later_imports": import_query,
        "unsupported_language": ["imports", "--language", "rust"],
        "unsupported_command": ["calls", *scope],
        "outside_python": ["flow-state", "--file", "other.ts", *scope],
    }


def scoped_import_session_input(root: Path):
    """Provide the native session command and its original JSONL requests."""
    binary = os.environ["RQG_GRAPH_CLI"]
    queries = _session_queries()
    return (
        ([binary, "session", "--repo", str(root)],),
        {
            "input": "".join(
                json.dumps({"id": key, "argv": query}) + "\n"
                for key, query in queries.items()
            ),
            "capture_output": True,
            "text": True,
            "check": True,
            "timeout": 90,
        },
    )


def check_scoped_imports(run):
    """Compare scoped and workspace Graph facts from the same native session."""
    queries = _session_queries()
    answers = [json.loads(line) for line in run.stdout.splitlines()]
    if [answer["id"] for answer in answers] != list(queries):
        return False
    if any("error" not in answer for answer in answers[-3:]):
        return False
    if any("error" in answer for answer in answers[:-3]):
        return False
    documents = {answer["id"]: answer["result"] for answer in answers[:-3]}
    full = documents["full_imports"]
    scoped = documents["python_imports"]
    declarations = documents["full_declarations"]
    python_declarations = documents["python_declarations"]
    references = documents["full_references"]
    python_references = documents["python_references"]
    local = [
        row
        for row in scoped["imports"]
        if row["source_path"] == "app.py" and row["local_name"] == "typing"
    ]
    return all(
        (
            [row for row in full["imports"] if row["language"] == "python"]
            == scoped["imports"],
            full["imports"] == documents["later_imports"]["imports"],
            [row for row in scoped["imports"] if row["source_path"] == "app.py"]
            == documents["file_imports"]["imports"],
            scoped["workspace"]["language_scope"] == "python",
            scoped["workspace"]["files_total"] == full["workspace"]["files_total"],
            scoped["workspace"]["files_queried"] < full["workspace"]["files_queried"],
            all(row["language"] == "python" for row in scoped["files"]),
            all(
                "python"
                in documents[f"python_{operation}"]["provider_run"]["query_scope"]
                for operation in ("imports", "declarations", "references", "flow")
            ),
            len(local) == 1 and local[0]["resolution"]["status"] == "local",
            local[0]["resolution"]["target_files"] == ["typing.py"],
            len({doc["source_snapshot"]["sha256"] for doc in documents.values()}) == 1,
            {file["path"] for file in declarations["files"]}
            == {file["path"] for file in python_declarations["files"]},
            any(
                row["source_path"] == "other.ts" for row in declarations["declarations"]
            ),
            [
                row
                for row in declarations["declarations"]
                if row["source_path"].endswith(".py")
            ]
            == python_declarations["declarations"],
            references["targets"] == python_references["targets"],
            bool(references["result"]["hits"]),
            references["result"]["hits"] == python_references["result"]["hits"],
            python_references["result"]["proof_authority_certified"] is True,
            documents["full_flow"]["procedures"]
            == documents["python_flow"]["procedures"],
            documents["later_typescript"]["query"]["file"] == "other.ts",
        )
    )
