#!/usr/bin/env python3
"""Run RQG's own source-repository pre-push audit; not the host Skill installer."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys


def main() -> int:
    """Verify the pushed RQG source HEAD using the explicitly selected audit mode.

    Returns:
        Zero for ACCEPT/REVIEW_REQUIRED; a nonzero gate status blocks the push.
    """
    root = Path(__file__).resolve().parents[1]
    if not (root / ".git").exists() or not (root / "metadata/RELEASE.lock").is_file():
        print(
            "RQG source pre-push: source root or Git metadata missing", file=sys.stderr
        )
        return 2
    if (
        subprocess.run(
            ["git", "diff", "--quiet", "--"], cwd=root, check=False
        ).returncode
        or subprocess.run(
            ["git", "diff", "--cached", "--quiet", "--"], cwd=root, check=False
        ).returncode
    ):
        print(
            "RQG source pre-push: tracked worktree/index must be clean", file=sys.stderr
        )
        return 2
    mode = os.environ.get("RQG_PREPUSH_AUDIT_MODE", "normal") or "normal"
    review_deferral = os.environ.get("RQG_PREPUSH_REVIEW_DEFERRAL")
    if mode not in {"normal", "ignore-diff"}:
        print(f"RQG source pre-push: invalid audit mode {mode!r}", file=sys.stderr)
        return 2
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=root,
        text=True,
        capture_output=True,
        check=False,
    )
    if head.returncode:
        return head.returncode
    zero = "0" * 40
    verified: set[tuple[str, ...]] = set()
    for line in sys.stdin:
        fields = line.split()
        if len(fields) != 4:
            print("RQG source pre-push: malformed ref input", file=sys.stderr)
            return 2
        local_ref, local_sha, remote_ref, remote_sha = fields
        if local_sha == zero:
            continue
        commit = subprocess.run(
            [
                "git",
                "rev-parse",
                "--verify",
                "--end-of-options",
                local_sha + "^{commit}",
            ],
            cwd=root,
            text=True,
            capture_output=True,
            check=False,
        )
        if commit.returncode or commit.stdout.strip() != head.stdout.strip():
            print(
                f"RQG source pre-push: only HEAD is verified ({local_ref})",
                file=sys.stderr,
            )
            return 2
        local_sha = commit.stdout.strip()
        author_check = subprocess.run(
            [
                sys.executable,
                str(root / "scripts/commit_author_guard.py"),
                str(root),
                local_sha,
                remote_sha,
                str(root / "maintainer/author-policy.json"),
            ],
            cwd=root,
            check=False,
        )
        if author_check.returncode:
            return author_check.returncode
        command = [
            sys.executable,
            str(root / "scripts/quality_guard.py"),
            "verify",
            str(root),
        ]
        if mode == "ignore-diff":
            # A migration/refactor audit observes the entire current source tree.
            # It must not require or pass a Git diff baseline.
            command.extend(["--mode", "ignore-diff"])
        else:
            if remote_sha != zero:
                base_cmd = ["git", "merge-base", local_sha, remote_sha]
            elif (
                subprocess.run(
                    ["git", "rev-parse", "--verify", "refs/remotes/origin/main"],
                    cwd=root,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                ).returncode
                == 0
            ):
                base_cmd = ["git", "merge-base", local_sha, "refs/remotes/origin/main"]
            else:
                base_cmd = ["git", "rev-list", "--max-parents=0", local_sha]
            base = subprocess.run(
                base_cmd, cwd=root, text=True, capture_output=True, check=False
            )
            if base.returncode or not base.stdout.strip():
                print("RQG source pre-push: cannot resolve audit base", file=sys.stderr)
                return 2
            command.extend(["--diff-base", base.stdout.strip().splitlines()[0]])
        if review_deferral:
            command.extend(["--review-deferral", review_deferral])
        if tuple(command) in verified:
            continue
        code = subprocess.run(command, cwd=root, check=False).returncode
        if code == 0:
            print("RQG source pre-push: ALLOWED (Verify ACCEPT)")
        elif code == 5:
            print(
                "RQG source pre-push: ALLOWED (Verify REVIEW_REQUIRED, human review remains)"
            )
        else:
            reason = {
                1: "quality or review rejected",
                2: "execution or arguments failed",
                3: "report contract invalid",
                4: "installation integrity failed",
            }.get(code, "unexpected Verify failure")
            print(
                f"RQG source pre-push: BLOCKED ({reason}, exit={code})",
                file=sys.stderr,
            )
            return code
        verified.add(tuple(command))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
