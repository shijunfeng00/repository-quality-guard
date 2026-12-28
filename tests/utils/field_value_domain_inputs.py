"""独立字段值域输入与实际拓扑查询入口。"""

from collections.abc import Iterator
from pathlib import Path
from tempfile import TemporaryDirectory

from runtime.src.analysis_snapshot import directory_analysis_snapshot
from runtime.src.config import GuardConfig
from runtime.src.relation_graph import RepositoryRelationGraph
from runtime.src.topology_facts import RepositoryTopology


def field_topology_input(source: str) -> Iterator[tuple[tuple, dict]]:
    """Prepare one independent field-flow graph for the canonical projection.

    Args:
        source: Unchanged Python program under test.

    Yields:
        The production topology projection arguments while the sample exists.
    """
    with TemporaryDirectory(prefix="rqg-field-domain-") as directory:
        root = Path(directory)
        (root / "model.py").write_text(source, encoding="utf-8")
        config = GuardConfig(jobs=1)
        graph = RepositoryRelationGraph(directory_analysis_snapshot(root, config))
        yield (graph,), {"quality_config": config}


def observed_field_domains(topology: RepositoryTopology):
    """Read all field-flow observations, including source coordinates.

    Args:
        topology: Topology returned by the actual projection.

    Returns:
        Source-ordered member, assignment witnesses, and value-domain rows.
    """
    return tuple(
        (fact.line, fact.member, fact.verdict, fact.value_domain, fact.witness_lines)
        for fact in topology.field_initializations
    )
