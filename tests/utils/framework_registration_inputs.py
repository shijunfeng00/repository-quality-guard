"""提供独立注册合同及源码输入，通过生产 Scanner 验证实际 helper 判定。"""

from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from tempfile import TemporaryDirectory

from runtime.src.analysis_snapshot import directory_analysis_snapshot
from runtime.src.config import GuardConfig
from runtime.src.python_dependency_facts import StaticPythonDependencyResolver
from runtime.src.relation_graph import RepositoryRelationGraph, normalized_topology
from runtime.src.scanner import RepositoryScanner


_TOPOLOGY = ContextVar("framework_registration_topology")


@contextmanager
def prepare_framework_registration(source: str, dependency: bool, shadow: bool):
    """Prepare the offline project for the scan and comparison."""
    with TemporaryDirectory(prefix="rqg-framework-") as directory:
        parent = Path(directory)
        root = parent / "repo"
        root.mkdir()
        (root / "sample.py").write_text(source, encoding="utf-8")
        if shadow:
            (root / "pydantic.py").write_text(
                "def field_validator(*args):\n    return lambda f: f\n",
                encoding="utf-8",
            )
        deps = parent / "dependencies"
        deps.mkdir()
        if dependency:
            for relative, content in (
                ("pydantic/main.pyi", "class BaseModel: ...\n"),
                (
                    "pydantic/functional_validators.pyi",
                    "def field_validator(*fields: str, mode: str = 'after'): ...\ndef model_validator(*, mode: str): ...\n",
                ),
                (
                    "sqlalchemy/event/api.pyi",
                    "def listens_for(target, identifier: str): ...\n",
                ),
                (
                    "sqlalchemy/pool/events.pyi",
                    "class PoolEvents:\n    def connect(self, connection, record): ...\n",
                ),
            ):
                path = deps / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
        config = GuardConfig(require_docstrings=False)
        snapshot = directory_analysis_snapshot(root, config)
        topology = normalized_topology(
            RepositoryRelationGraph(snapshot),
            StaticPythonDependencyResolver((deps,)),
            quality_config=config,
        )
        token = _TOPOLOGY.set(topology)
        try:
            yield RepositoryScanner(root, config, snapshot, topology)
        finally:
            _TOPOLOGY.reset(token)


def registration_observation(report):
    """Extract the original rule and protocol edge evidence."""
    topology = _TOPOLOGY.get()
    found = any(
        f.code == "QG001" and f.symbol.rsplit(".", 1)[-1] in {"_hook", "hook"}
        for f in report.findings
    )
    targets = sorted(
        edge.target_id
        for edge in topology.edges
        if edge.kind == "protocol_hook"
        and edge.source_id.rsplit(".", 1)[-1] in {"_hook", "hook"}
    )
    return found, targets



MODEL_SOURCE = """from pydantic import BaseModel, field_validator as validate
class Route(BaseModel):
    value: int
    @validate('value')
    @classmethod
    def _hook(cls, value):
        return value
"""
SQL_SOURCE = """from sqlalchemy import event as events
from sqlalchemy.ext.asyncio import create_async_engine

def setup(url):
    engine = create_async_engine(url)
    @events.listens_for(engine.sync_engine, 'connect')
    def _hook(connection, record):
        connection.close()
    return engine
"""
