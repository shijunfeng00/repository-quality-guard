"""Normalize Repository Quality Guard bootstrap configuration at one process boundary."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from runtime.install_tools import dependency_cache


@dataclass(frozen=True, slots=True)
class BootstrapSettings:
    """Resolved bootstrap policy and subprocess environment.

    Instances are immutable handoff objects shared by bootstrap and parser callers.
    """

    environment: dict[str, str]
    cache_root: Path
    node_modules: str | None
    python_index_url: str | None
    npm_registry: str | None
    offline_only: bool
    install_system_dependencies: bool


def node_parser_environment() -> dict[str, str]:
    """Return a subprocess environment containing the resolved Node parser root.

    Returns:
        Copy of the current environment with ``RQG_NODE_MODULES`` resolved.

    Raises:
        RuntimeError: The locked Node parser dependency is unavailable.
    """
    node_modules = os.getenv("RQG_NODE_MODULES")
    if not node_modules:
        raise RuntimeError(
            "锁定 Node parser 依赖尚未安装；"
            "请运行 runtime/install_dependencies.py 或重新 deploy Skill。"
        )
    environment = dict(os.environ)
    environment["RQG_NODE_MODULES"] = node_modules
    return environment


def analysis_provider_overrides() -> tuple[str | None, str | None]:
    """Read explicit provider overrides at the process configuration boundary.

    Returns:
        The Python compiler entry and Node runtime options, in that order.
    """
    return os.getenv("RQG_PYRIGHT_ENTRY"), os.getenv("NODE_OPTIONS")


def load_bootstrap_settings(
    force_offline: bool = False, force_system_install: bool = False
) -> BootstrapSettings:
    """Resolve optional process inputs into one typed bootstrap contract.

    Args:
        force_offline: Force use of local dependency media without network access.
        force_system_install: Allow the explicit system-dependency installation path.

    Returns:
        Immutable bootstrap settings resolved from arguments and process environment.
    """
    environment = dict(os.environ)
    return BootstrapSettings(
        environment=environment,
        cache_root=dependency_cache(),
        node_modules=os.getenv("RQG_NODE_MODULES"),
        python_index_url=os.getenv("PIP_INDEX_URL"),
        npm_registry=os.getenv("NPM_CONFIG_REGISTRY"),
        offline_only=force_offline or os.getenv("RQG_OFFLINE_ONLY") == "1",
        install_system_dependencies=(
            force_system_install or os.getenv("RQG_INSTALL_SYSTEM_DEPS") == "1"
        ),
    )
