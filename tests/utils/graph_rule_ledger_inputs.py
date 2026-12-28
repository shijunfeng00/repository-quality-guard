"""Repository and cache revisions for graph rule ledger measurement."""

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from runtime.src.analysis_snapshot import directory_analysis_snapshot
from runtime.src.config import GuardConfig
from runtime.src.python_dependency_facts import StaticPythonDependencyResolver
from runtime.src.relation_graph import RepositoryRelationGraph
from test_support.framework_registration_inputs import MODEL_SOURCE, SQL_SOURCE
from test_support.helper_usage_source import helper_usage_source
from tests.utils.graph_pipeline_inputs import cache_path


REQUIRED_SCHEMA = (
    "from typing import TypedDict\nclass Record(TypedDict):\n    key: int\n"
)
OPTIONAL_SCHEMA = "from typing import TypedDict\nclass Record(TypedDict, total=False):\n    key: int\n"
CALLER = "from helper import _helper\ndef entry(value):\n    return _helper(value)\n"
RETAINED = "def retained(x):\n    return x.get('x', None)\n"
CONTRACTS = {
    "pydantic/main.pyi": "class BaseModel: ...\n",
    "pydantic/functional_validators.pyi": "def field_validator(*fields: str, mode: str = 'after'): ...\n",
    "sqlalchemy/event/api.pyi": "def listens_for(target, identifier: str): ...\n",
    "sqlalchemy/pool/events.pyi": "class PoolEvents:\n    def connect(self, connection, record): ...\n",
}
HOOK_CONTRACTS = ("pydantic/functional_validators.pyi", "sqlalchemy/event/api.pyi")


def graph_ledger_revisions():
    """Replay requiredness, caller multiplicity and producer deletion in one repository."""
    with TemporaryDirectory(prefix="rqg-rule-ledger-") as directory:
        base = Path(directory)
        root = base / "repo"
        root.mkdir()
        schema = root / "schema.py"
        producer = root / "producer.py"
        caller = root / "caller.py"
        schema.write_text(REQUIRED_SCHEMA)
        producer.write_text(
            "from schema import Record\ndef make() -> Record:\n    return {}\n"
        )
        (root / "reader.py").write_text(
            "from schema import Record\ndef read(record: Record):\n    return record.get('key', 0)\n"
        )
        (root / "helper.py").write_text("def _helper(value):\n    return value + 1\n")
        caller.write_text(CALLER)
        (root / "chains.py").write_text(helper_usage_source("once"))
        (root / "stable.py").write_text(RETAINED)
        yield root, base / "warm"
        yield root, base / "warm"
        schema.write_text(OPTIONAL_SCHEMA)
        caller.write_text(
            CALLER.replace("_helper(value)\n", "_helper(value) + _helper(value)\n")
        )
        yield root, base / "warm"
        yield root, base / "cold"
        schema.write_text(REQUIRED_SCHEMA)
        producer.unlink()
        (root / "chains.py").write_text(helper_usage_source("callback"))
        yield root, base / "warm"
        yield root, base / "cold-deleted"


def graph_ledger_inputs():
    """Keep the current cache active until the runner has measured the sample."""
    for root, cache in graph_ledger_revisions():
        config = GuardConfig()
        with cache_path(cache):
            snapshot = directory_analysis_snapshot(root, config)
            yield snapshot, RepositoryRelationGraph(snapshot), config


def registration_ledger_revisions():
    """Revoke and restore external registration identities without touching source."""
    with TemporaryDirectory(prefix="rqg-registration-ledger-") as directory:
        base = Path(directory)
        root = base / "repo"
        root.mkdir()
        deps = base / "deps"
        deps.mkdir()
        (root / "model.py").write_text(MODEL_SOURCE)
        (root / "sql.py").write_text(SQL_SOURCE)
        (root / "stable.py").write_text(RETAINED)
        for relative, content in CONTRACTS.items():
            path = deps / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        yield root, deps, base / "warm"
        yield root, deps, base / "warm"
        for relative in HOOK_CONTRACTS:
            (deps / relative).unlink()
        yield root, deps, base / "warm"
        yield root, deps, base / "cold"
        for relative in HOOK_CONTRACTS:
            (deps / relative).write_text(CONTRACTS[relative])
        yield root, deps, base / "warm"


def registration_ledger_inputs():
    """Build the snapshot, graph and external resolver for each registry revision."""
    for root, deps, cache in registration_ledger_revisions():
        config = GuardConfig(require_docstrings=False)
        with cache_path(cache):
            snapshot = directory_analysis_snapshot(root, config)
            yield (
                snapshot,
                RepositoryRelationGraph(snapshot),
                config,
                StaticPythonDependencyResolver((deps,)),
            )


def report_comparison(report):
    """Validate run receipts and remove only their per-execution identity."""
    result = deepcopy(report)
    for row in result["findings"]:
        native = row["evidence"].get("native_schema_reference")
        if native is not None:
            receipt = native.pop("provider_run_sha256")
            if len(receipt) != 64 or len(bytes.fromhex(receipt)) != 32:
                raise ValueError("原生运行身份无效")
    return result


def target_findings(findings, code, path):
    """Select diagnostic payloads for one rule and source path."""
    return [row for row in findings if row["code"] == code and row["path"] == path]
