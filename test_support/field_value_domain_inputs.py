"""独立字段值域输入与实际拓扑查询入口。"""

from pathlib import Path
from tempfile import TemporaryDirectory

from runtime.src.analysis_snapshot import directory_analysis_snapshot
from runtime.src.config import GuardConfig
from runtime.src.relation_graph import RepositoryRelationGraph, normalized_topology


def observe_field_value_domains(source: str):
    """读取实际源码拓扑，返回所有字段读取的值域、赋值见证和源码坐标。"""
    with TemporaryDirectory(prefix="rqg-field-domain-") as directory:
        root = Path(directory)
        (root / "model.py").write_text(source, encoding="utf-8")
        config = GuardConfig(jobs=1)
        snapshot = directory_analysis_snapshot(root, config)
        topology = normalized_topology(
            RepositoryRelationGraph(snapshot), quality_config=config
        )
        return tuple(
            (
                fact.line,
                fact.member,
                fact.verdict,
                fact.value_domain,
                fact.witness_lines,
            )
            for fact in topology.field_initializations
        )
