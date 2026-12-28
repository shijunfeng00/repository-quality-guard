"""None 消费合同。通过真实源码图和 SEM 验证两类证据。"""

from pathlib import Path
from tempfile import TemporaryDirectory

from runtime.src.analysis_snapshot import directory_analysis_snapshot
from runtime.src.config import GuardConfig
from runtime.src.relation_graph import RepositoryRelationGraph
from runtime.src.semantic_review import annotate_semantic_review


def guard_graph_input(source):
    """Prepare the unchanged input for the production default-contract analysis.

    Args:
        source: Python program containing the guarded parameter consumer.

    Yields:
        The actual repository source graph while the sandbox is alive.
    """
    with TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "case.py").write_text(source, encoding="utf-8")
        graph = RepositoryRelationGraph(
            directory_analysis_snapshot(root, GuardConfig())
        )
        yield (graph,), {}


def observed_guards(findings):
    """Read the guarded-parameter evidence from the produced QG247 findings.

    Args:
        findings: The output of the actual default-contract analysis.

    Returns:
        Sorted tuples of parameter, evidence kind, status and branch.
    """
    rows = annotate_semantic_review(findings)
    return sorted(
        (
            row.evidence["parameter"],
            row.evidence["semantic_review_kind"],
            row.evidence["status"],
            row.evidence["none_branch"],
        )
        for row in rows
        if row.code == "QG247" and "guard_span" in row.evidence
    )


def examples():
    declared = [("v", "declared_non_null_guard", "DECLARED_NON_NULL_ONLY", "body")]
    actual = [("v", "unreachable_none_guard", "CLOSED_LOCAL_NON_NONE", "body")]
    for annotation, calls, expected in (
        (": str", "use(None); use(x)", []),
        (": str", "use(x); use(None)", []),
        (": str", "use(x); use(None); return use", []),
        (": str = None", "use(); use(x)", []),
        (": str", "use(None if x else 'ok'); use(x)", []),
        (": str", "use(x)", declared),
        ("", "use(*x)", []),
        ("", "use(v=None); use(v=x)", []),
        (": str", "use(v=None); use(v=x)", []),
        (": str | None", "use(x)", []),
        ("", "use('ok')", actual),
        ("", "use('ok'); use(None)", []),
        ("", "use('ok'); return use", []),
    ):
        yield (
            (
                f"def owner(x):\n    def use(v{annotation}):\n"
                "        if v is None: return 'missing'\n"
                f"        return v\n    {calls}\n"
            ),
            expected,
        )
    fixtures = (
        Path(__file__).resolve().parents[2] / "test_support/fixtures/default_contract"
    )
    yield (
        (fixtures / "rag.py.txt").read_text(),
        [
            (key, "unreachable_none_guard", "CLOSED_LOCAL_NON_NONE", "else")
            for key in ("message", "status")
        ],
    )
    yield (fixtures / "agent.py.txt").read_text(), []
