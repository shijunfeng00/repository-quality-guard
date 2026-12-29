"""Exercise deployment persistence using real Git ignore rules."""

from rqgtest import CaseConfig, StatefulTestCase

from runtime.deploy import deploy
from tests.utils.deploy_ignore_inputs import deploy_ignore_inputs, destination


class DeploymentIgnoreCase(StatefulTestCase):
    """Negated matches allow installation unless a required path is ignored."""

    def __init__(self):
        """Run against temporary Git repositories in the test process."""
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """Exercise the public installer through activation or refusal."""
        return deploy

    def get_input_data(self):
        """Cover allowed, excluded and partially excluded skill directories."""
        yield from deploy_ignore_inputs()

    def get_output_data(self):
        """Only the final two fixtures should block deployment."""
        yield None
        yield None
        yield RuntimeError
        yield RuntimeError

    def equals(self, expected, actual):
        """Check activation or refusal before the destination is created."""
        target = destination.get()
        policy = target / "installed/POLICY.json"
        if expected is None:
            return isinstance(actual, str) and len(actual) == 20 and policy.is_file()
        return (
            isinstance(actual, expected)
            and "Git ignore/exclude" in str(actual)
            and not target.exists()
        )
