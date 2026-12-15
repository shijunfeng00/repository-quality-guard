"""真实公开 Audit 的不可变 Git 基线、范围选择和并发源码拒绝合同。"""

from rqgtest import CaseConfig, StatefulTestCase

from scripts.quality_guard import main
from test_support.git_revision_fixture import (
    full_cli_revision_inputs,
    git_audit_observation,
    inflight_revision_inputs,
    revision_identity_inputs,
    revision_report_matches,
)


class ImmutableGitRevisionIdentityCase(StatefulTestCase):
    """HEAD/SHA/tag 保留提交 A；INDEX 不混入未暂存源码。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return main

    def get_input_data(self):
        yield from revision_identity_inputs()

    def get_output_data(self):
        for _phase in ("alias", "full_sha", "tag"):
            yield "WORKTREE", 2, {"later.py"}, set()
        yield "reject_syntax", {"staged.py"}
        yield "reject_syntax", {"staged.py", "worktree.py", "untracked.py"}
        yield "INDEX", 3, {"later.py", "staged.py"}, set()
        yield (
            "WORKTREE",
            5,
            {"later.py", "staged.py", "worktree.py", "untracked.py"},
            set(),
        )

    def equals(self, expected, actual):
        observation = git_audit_observation(actual)
        if expected[0] == "reject_syntax":
            return (
                actual == 2
                and observation["report"] is None
                and all(
                    f"Failed to parse {path}:" in observation["stderr"]
                    for path in expected[1]
                )
            )
        target, files, changed, syntax_errors = expected
        if not revision_report_matches(
            observation, target=target, files=files, changed=changed
        ):
            return False
        findings = observation["report"]["scan"]["findings"]
        return {
            row["path"] for row in findings if row["code"] == "QG001"
        } == syntax_errors


class ImmutableGitRevisionFullCliCase(StatefulTestCase):
    """冷/热命令和旧 SHA/tag 的最终结果一致，无效基线明确失败。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return main

    def get_input_data(self):
        yield from full_cli_revision_inputs()

    def get_output_data(self):
        observations = []
        for phase in ("cold", "warm", "full_sha", "tag"):
            yield phase, observations
        yield "invalid", observations

    def equals(self, expected, actual):
        observation = git_audit_observation(actual)
        phase, observations = expected
        if phase == "invalid":
            return (
                actual == 2
                and observation["report"] is None
                and "无效 Git 基线" in observation["stderr"]
            )
        if not revision_report_matches(
            observation, target="WORKTREE", files=2, changed={"changed.py"}
        ):
            return False
        scan = observation["report"]["scan"]
        facts = (
            scan["baseline"],
            scan["interface_diff"],
            sorted(
                (
                    row["code"],
                    row["path"],
                    row["line"],
                    row["severity"],
                    row["fingerprint"],
                )
                for row in scan["findings"]
            ),
        )
        if phase == "cold":
            observations.append(facts)
            return True
        return len(observations) == 1 and observations[0] == facts


class ImmutableGitRevisionInflightHeadMoveCase(StatefulTestCase):
    """运行中源码变化拒绝发布；重试仍使用显式提交 A。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return main

    def get_input_data(self):
        yield from inflight_revision_inputs()

    def get_output_data(self):
        yield "moving"
        yield "retry"

    def equals(self, expected, actual):
        observation = git_audit_observation(actual)
        movement = observation["movement"]
        if not movement or movement["commit_a"] == movement["commit_b"]:
            return False
        if expected == "moving":
            return (
                actual == 2
                and observation["report"] is None
                and "扫描期间源码快照变化" in observation["stderr"]
            )
        return revision_report_matches(
            observation, target="WORKTREE", files=3, changed={"changed.py", "moved.py"}
        )
