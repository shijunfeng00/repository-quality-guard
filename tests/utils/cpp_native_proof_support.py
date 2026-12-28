"""Source fixtures for independent C++ evidence and QG168 checks."""

from pathlib import Path
from tempfile import TemporaryDirectory

from runtime.src.analysis_snapshot import directory_analysis_snapshot
from runtime.src.config import GuardConfig
from runtime.src.cpp_topology import native_certified_cpp_calls


def source_consumption_projects(*, include_unverified=True):
    """Provide the chain and the original reference and overload counterexamples."""
    body = (
        "static int bottom(int x) { return x + 1; }\n"
        "static int middle(int x) { return bottom(x); }\n"
        "static int top(int x) { return middle(x); }\n"
        "int run(int x) { return top(x); }\n"
    )
    sources = (body,)
    if include_unverified:
        sources += (
            body + "auto ptr = &middle;\n",
            body + "static int middle(double x) { return 0; }\n",
            "#ifdef ENABLE\n" + body + "#endif\n",
            body.replace("return top(x);", "auto ptr = &middle; return top(x);"),
        )
    for source in sources:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "entry.cpp").write_text(source)
            yield root


def call_proof_projects(*, include_unverified=True):
    """Provide the original single, duplicate, and open C++ call sites."""
    statements = ("return _first(x);", "_first(x); return _first(x);")
    if include_unverified:
        statements += ("return _first(x) + _first(x + 1);",)
    for statement in statements:
        with TemporaryDirectory(prefix="rqg-cpp-native-evidence-") as directory:
            root = Path(directory)
            (root / "main.cpp").write_text(
                "static int _third(int x) { return x + 1; }\n"
                "static int _second(int x) { return _third(x); }\n"
                "static int _first(int x) { return _second(x); }\n"
                f"int entry(int x) {{ {statement} }}\n",
                encoding="utf-8",
            )
            yield root


def cpp_snapshot_inputs(projects):
    """Feed fixture snapshots directly to the native proof provider."""
    for root in projects:
        yield ((directory_analysis_snapshot(root, GuardConfig()),), {})


def cpp_rule_inputs(projects):
    """Provide QG168 with certified topologies from the independently chosen inputs."""
    for root in projects:
        config = GuardConfig()
        result = native_certified_cpp_calls(directory_analysis_snapshot(root, config))
        if result is None:
            raise AssertionError(f"Graph did not certify the expected fixture: {root}")
        topology, _ = result
        yield ((root, config, topology), {})
