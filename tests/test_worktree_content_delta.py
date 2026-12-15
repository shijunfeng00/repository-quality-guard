"""Actual Git worktree read counts and public audit path-removal contracts."""

from rqgtest import CaseConfig, TestCase

from test_support.worktree_content_inputs import _CHANGED, _COUNT, worktree_observation


class WorktreeContentReadsetCase(TestCase):
    """On ext4, a 10k-file committed tree reads/parses 10000, 0, then 2 units."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return worktree_observation

    def get_input_data(self):
        yield (("read-counts",),)

    def get_output_data(self):
        yield True

    def equals(self, expected, actual):
        if not expected or not actual["same_files_and_ast"]:
            return False
        for label, count in (
            ("cold_start", _COUNT),
            ("unchanged", 0),
            ("two_changes", 2),
            ("cold_final", _COUNT),
        ):
            row = actual[label]
            if (
                row["source_opens"] != count
                or row["ast_parses"] != count
                or row["metadata_paths"] != _COUNT
                or row["fallback_files"]
                or [item["command"][1] for item in row["git"]]
                != ["--stage", "--others"]
            ):
                return False
        changed = actual["two_changes"]
        return (
            changed["opened"] == changed["parsed"] == list(_CHANGED)
            and changed["removed_or_modified"] == {"deleted": (), "modified": _CHANGED}
            and all(
                row["inode_before"] == row["inode_after"]
                and row["mtime_before"] == row["mtime_after"]
                and row["size_before"] == row["size_after"]
                and row["ctime_before"] < row["ctime_after"]
                for row in actual["identity_checks"].values()
            )
        )


class WorktreePathRemovalCase(TestCase):
    """Deleted and renamed files retire old paths, bindings and findings."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return worktree_observation

    def get_input_data(self):
        yield (("removal",),)

    def get_output_data(self):
        yield True

    def equals(self, expected, actual):
        return (
            expected
            and actual["initial_deleted_file_findings"] > 0
            and actual["present_after"] == ("client.py", "exported.py", "new.py")
            and actual["recorded_changes"]
            == {
                "added": ("new.py",),
                "modified": ("exported.py",),
                "deleted": ("disappears.py", "old.py"),
            }
            and actual["worktree_reads"]["parsed"] == ["exported.py"]
            and actual["new_module_sources"] == ["new.py"]
            and actual["exported_imports"] == ("module:new.py",)
            and actual["client_imports"] == ("module:exported.py",)
            and not actual["normal_removed_findings"]
            and not actual["staged_removed_findings"]
            and actual["new_source_identity"] == actual["expected_new_source_identity"]
            and actual["normal_cold_full_equal"]
            and actual["staged_cold_full_equal"]
        )


class WorktreeSymlinkFallbackCase(TestCase):
    """Read symlink targets and paths with a symlink parent on every observation."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return worktree_observation

    def get_input_data(self):
        yield (("fallback",),)

    def get_output_data(self):
        yield True

    def equals(self, expected, actual):
        return (
            expected
            and actual["first"]["fallback_files"] == {"symlink": 1}
            and actual["changed"]["fallback_files"]
            == {
                "symlink": 1,
                "symlink_ancestor": 1,
            }
            and actual["changed"]["opened"] == ["link.py", "nested/item.py"]
            and actual["changed"]["ast_parses"] == 0
            and actual["nested_source"] == "value = 2\n"
            and actual["link_source"] == "value = 1\n"
        )
