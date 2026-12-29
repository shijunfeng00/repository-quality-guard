"""Prepare the sealed source bundle for the deployment persistence case."""

from contextvars import ContextVar
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

from runtime import deploy
from runtime.src.integrity import seal_release_tree


destination = ContextVar("deploy_ignore_destination")


def _prepare_bundle(bundle):
    """Seal a bundle with local dependency preparation for this Git contract."""
    source = Path(deploy.__file__).resolve().parents[1]
    for relative in (
        "SKILL.md",
        "metadata/RELEASE.lock",
        "runtime/dependencies.lock.json",
        "runtime/src/evidence_graph.py",
        "runtime/src/evidence_lookup.py",
        "runtime/src/integrity.py",
        "runtime/src/profile_api.py",
        "runtime/src/workflow.py",
        "scripts/git_hook_install.py",
        "scripts/quality_guard.py",
        "templates/AGENTS.template.md",
    ):
        destination = bundle / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / relative, destination)
    (bundle / "runtime/install_dependencies.py").write_text(
        "def graph_source_identity(bundle):\n"
        "    return 'local-test-bundle'\n\n"
        "def prepare_runtime_dependencies(bundle, *, prune_managed):\n"
        "    pass\n",
        encoding="utf-8",
    )
    seal_release_tree(bundle, "skill")


def deploy_ignore_inputs():
    """Supply a sealed source and four real Git destinations."""
    allow = ".agents/*\n!.agents/skills/\n!.agents/skills/**\n"
    with TemporaryDirectory() as directory:
        directory = Path(directory)
        bundle = directory / "bundle"
        _prepare_bundle(bundle)
        rulesets = (
            "",
            allow,
            ".agents/\n",
            allow + ".agents/skills/**/installed/POLICY.json\n",
        )
        for index, rules in enumerate(rulesets):
            root = directory / f"repo-{index}"
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            (root / ".gitignore").write_text(rules, encoding="utf-8")
            target = root / ".agents/skills/repository-quality-guard"
            token = destination.set(target)
            try:
                yield None, (bundle, target), {}
            finally:
                destination.reset(token)
