"""Exercise the deployment persistence gate using real Git ignore rules."""

from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, StatefulTestCase
from runtime.deploy import _git_persistence_preflight


class DeploymentIgnoreCase(StatefulTestCase):
    """Negated matches allow installation unless a required path is ignored."""

    def __init__(self):
        """Run against temporary Git repositories in the test process."""
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """Use the same guard as runtime deployment."""
        return _git_persistence_preflight

    def get_input_data(self):
        """Cover allowed, excluded and partially excluded skill directories."""
        allow = ".agents/*\n!.agents/skills/\n!.agents/skills/**\n"
        for rules in ("", allow, ".agents/\n", allow + ".agents/skills/**/installed/POLICY.json\n"):
            with TemporaryDirectory() as directory:
                root = Path(directory)
                subprocess.run(["git", "init", "-q", str(root)], check=True)
                (root / ".gitignore").write_text(rules, encoding="utf-8")
                target = root / ".agents/skills/repository-quality-guard"
                yield None, (root, target), {}

    def get_output_data(self):
        """Only the final two fixtures should block deployment."""
        yield None
        yield None
        yield RuntimeError
        yield RuntimeError

    def equals(self, expected, actual):
        """Distinguish intentional refusal from other failures."""
        if expected is None:
            return actual is None
        return isinstance(actual, RuntimeError) and "Git ignore/exclude" in str(actual)
