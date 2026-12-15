"""Test support for native/Clang call-proof observations."""

from runtime.src.analysis_snapshot import directory_analysis_snapshot
from runtime.src.call_chain_rules import single_use_chain_findings
from runtime.src.config import GuardConfig
from runtime.src.cpp_topology import native_certified_cpp_calls


def inspect_project(root):
    """Observe the real native/Clang graph and existing rule together.

    Args:
        root: Project directory containing the C++ source and build inputs.

    Returns:
        Native call and QG168 finding counts, or None if proof is unavailable.
    """
    config = GuardConfig()
    result = native_certified_cpp_calls(directory_analysis_snapshot(root, config))
    if result is None:
        return None
    graph, receipt = result
    return len(receipt["calls"]), len(single_use_chain_findings(root, config, graph))
