#!/usr/bin/env python3
"""Check commits about to be pushed against an explicitly selected private Profile."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys


def main() -> int:
    """Reject a push when any newly pushed Git commit violates Profile Author identity."""
    if len(sys.argv) not in (4, 5):
        print(
            "pre-push author: expected REPO LOCAL_SHA REMOTE_SHA [PROFILE_JSON]",
            file=sys.stderr,
        )
        return 2
    root = Path(sys.argv[1]).resolve()
    local_sha, remote_sha = sys.argv[2:4]
    if len(sys.argv) == 5:
        profile_path = Path(sys.argv[4])
    else:
        installed = root / ".agents/skills/repository-quality-guard/installed"
        policy_path = installed / "POLICY.json"
        try:
            policy = json.loads(policy_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            print(
                f"pre-push author: invalid installed Profile selection: {error}",
                file=sys.stderr,
            )
            return 2
        if not isinstance(policy, dict) or "profile_name" not in policy:
            print(
                "pre-push author: invalid installed Profile selection: missing profile_name",
                file=sys.stderr,
            )
            return 2
        profile_name = policy["profile_name"]
        if not isinstance(profile_name, str):
            print(
                "pre-push author: invalid installed Profile selection: profile_name must be a string",
                file=sys.stderr,
            )
            return 2
        if not profile_name:
            return 0  # Generic RQG has no project-specific author constraint.
        profile_path = installed / "profile/profile.json"
    try:
        manifest = json.loads(profile_path.read_text(encoding="utf-8"))
        policy = manifest.get("commit_policy", {})
        if not isinstance(policy, dict):
            raise ValueError("commit_policy must be an object")
        name, email = policy.get("author_name", ""), policy.get("author_email", "")
        if (
            not isinstance(name, str)
            or not isinstance(email, str)
            or bool(name) != bool(email)
        ):
            raise ValueError("both author_name and author_email are required together")
    except (OSError, ValueError) as error:
        print(
            f"pre-push author: invalid Profile author policy: {error}", file=sys.stderr
        )
        return 2
    if not name:
        return 0
    zeros = "0" * 40
    command = ["git", "-C", str(root), "rev-list", local_sha]
    if remote_sha != zeros:
        command.append("^" + remote_sha)
    else:
        command.extend(["--not", "--remotes"])
    commits = subprocess.run(command, capture_output=True, text=True, check=False)
    if commits.returncode:
        print(
            f"pre-push author: cannot enumerate pushed commits: {commits.stderr.strip()}",
            file=sys.stderr,
        )
        return 2
    for sha in commits.stdout.splitlines():
        author = subprocess.run(
            ["git", "-C", str(root), "log", "-1", "--format=%an%x00%ae", sha],
            capture_output=True,
            text=True,
            check=False,
        )
        if author.returncode or "\0" not in author.stdout:
            print(f"pre-push author: cannot inspect commit {sha}", file=sys.stderr)
            return 2
        actual_name, actual_email = author.stdout.strip().split("\0", 1)
        if (actual_name, actual_email) != (name, email):
            print(
                f"pre-push author: reject {sha}: Author {actual_name} <{actual_email}> "
                f"!= {name} <{email}>",
                file=sys.stderr,
            )
            return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
