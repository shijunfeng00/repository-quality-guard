# -*- coding: utf-8 -*-
"""显式安装 Repository Quality Guard 托管的 pre-push hook。"""

from __future__ import annotations

import argparse
import stat
import subprocess
import sys
from pathlib import Path

_HOOK_MARKER = "# managed Repository Quality Guard pre-push"
_HOOK_TEXT = f"""#!/bin/sh
{_HOOK_MARKER}

repo_root=$(git rev-parse --show-toplevel 2>/dev/null) || exit 1
qg="$repo_root/.agents/skills/repository-quality-guard/scripts/quality_guard.py"
if [ ! -f "$qg" ]; then
  echo "pre-push: 宿主项目未安装 .agents Repository Quality Guard；此安装器不能用于 RQG 源码仓库" >&2
  exit 1
fi

rqg_python=python
if ! command -v "$rqg_python" >/dev/null 2>&1; then
  rqg_python=python3
fi
if ! command -v "$rqg_python" >/dev/null 2>&1; then
  echo "pre-push: 无法启动 RQG，找不到 Python" >&2
  exit 1
fi

head_sha=$(git rev-parse HEAD 2>/dev/null) || exit 1
if ! git diff --quiet -- || ! git diff --cached --quiet --; then
  echo "pre-push: 存在未提交 tracked 修改；无法证明 push commit 与代码质量审计报告.md 对应，拒绝 push" >&2
  exit 1
fi

zero=0000000000000000000000000000000000000000
verified_ignore_diff_sha=
while read -r local_ref local_sha remote_ref remote_sha; do
  [ -n "$local_sha" ] || continue
  [ "$local_sha" != "$zero" ] || continue
  verify_sha=$local_sha
  case "$local_ref" in
    refs/tags/*)
      tag_ref_sha=$(git rev-parse --verify "$local_ref" 2>/dev/null) || {{
        echo "pre-push: 无法解析本地 tag $local_ref，拒绝 push" >&2
        exit 1
      }}
      if [ "$tag_ref_sha" != "$local_sha" ]; then
        echo "pre-push: tag 输入 SHA 与本地 ref 不匹配（$local_ref），拒绝 push" >&2
        exit 1
      fi
      verify_sha=$(git rev-parse --verify "$local_sha^{{commit}}" 2>/dev/null) || {{
        echo "pre-push: $local_ref 未指向 commit，拒绝 push" >&2
        exit 1
      }}
      if [ "$verify_sha" != "$head_sha" ]; then
        echo "pre-push: $local_ref 指向的 commit 不是 HEAD，拒绝 push" >&2
        exit 1
      fi
      ;;
    *)
      if [ "$local_sha" != "$head_sha" ]; then
        echo "pre-push: 当前托管 hook 只验证 HEAD；$local_ref 不是 HEAD，拒绝 push" >&2
        exit 1
      fi
      ;;
  esac

  if [ "$remote_sha" != "$zero" ]; then
    base=$(git merge-base "$verify_sha" "$remote_sha" 2>/dev/null)
  elif git rev-parse --verify refs/remotes/origin/main >/dev/null 2>&1; then
    base=$(git merge-base "$verify_sha" refs/remotes/origin/main 2>/dev/null)
  else
    base=$(git rev-list --max-parents=0 "$verify_sha" | head -n 1)
  fi
  if [ -z "$base" ]; then
    echo "pre-push: 无法确定质量审计 diff-base，拒绝 push: $local_ref -> $remote_ref" >&2
    exit 1
  fi

  "$rqg_python" "$repo_root/.agents/skills/repository-quality-guard/scripts/commit_author_guard.py" "$repo_root" "$verify_sha" "$remote_sha" || exit 1

  if [ "$RQG_PREPUSH_AUDIT_MODE" = "ignore-diff" ]; then
    if ! grep -Fxq 'audit_mode: ignore-diff # 忽略diff模式' "$repo_root/代码质量审计报告.md"; then
      echo "pre-push: 已请求 ignore-diff，但报告不是同一审计模式，拒绝 push" >&2
      exit 1
    fi
    if [ "$verified_ignore_diff_sha" = "$verify_sha" ]; then
      echo "pre-push: 同一 HEAD 的 ignore-diff Verify 已放行，跳过重复扫描" >&2
      continue
    fi
    echo "pre-push: 显式迁移授权，执行完整 QG verify --mode ignore-diff" >&2
    "$rqg_python" "$qg" verify "$repo_root" --mode ignore-diff
  elif [ -z "$RQG_PREPUSH_AUDIT_MODE" ] || [ "$RQG_PREPUSH_AUDIT_MODE" = "normal" ]; then
    echo "pre-push: QG verify + 代码质量审计报告.md validator (diff-base=$base)" >&2
    "$rqg_python" "$qg" verify "$repo_root" --diff-base "$base"
  else
    echo "pre-push: 非法 RQG_PREPUSH_AUDIT_MODE，拒绝 push" >&2
    exit 1
  fi
  qg_status=$?
  case "$qg_status" in
    0)
      ;;
    5)
      echo "pre-push: QG=REVIEW_REQUIRED；报告契约完整且未 REJECT，继续。" >&2
      ;;
    *)
      echo "pre-push: QG 未通过（exit=$qg_status），拒绝 push。" >&2
      exit "$qg_status"
      ;;
  esac
  if [ "$RQG_PREPUSH_AUDIT_MODE" = "ignore-diff" ]; then
    verified_ignore_diff_sha=$verify_sha
  fi
done
"""


def _exclude_report(root: Path) -> None:
    """将根目录的生成报告加入项目 .gitignore。"""
    report = "代码质量审计报告.md"
    tracked = subprocess.run(
        ["git", "-C", str(root), "ls-files", "--error-unmatch", "--", report],
        capture_output=True,
        check=False,
    )
    if tracked.returncode == 0:
        print(
            f"pre-push: {report} 已被 Git 跟踪，忽略规则不会移除已有跟踪。",
            file=sys.stderr,
        )
    ignored = subprocess.run(
        ["git", "-C", str(root), "check-ignore", "--no-index", "-q", "--", report],
        check=False,
    )
    if ignored.returncode == 0:
        return
    ignore_file = root / ".gitignore"
    content = ignore_file.read_text(encoding="utf-8") if ignore_file.exists() else ""
    line = "/" + report
    separator = "\n" if content and not content.endswith("\n") else ""
    with ignore_file.open("a", encoding="utf-8") as handle:
        handle.write(separator + line + "\n")


def main() -> int:
    """安装当前版本的托管 pre-push hook。\n\n    Returns:\n        安装成功返回 0；目标无效或已有非托管 hook 时返回 1。\n"""
    default_repo = Path(__file__).resolve().parents[4]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", nargs="?", type=Path, default=default_repo)
    args = parser.parse_args()
    root = args.repo.resolve()
    if (
        (root / "SKILL.md").is_file()
        and (root / "metadata" / "RELEASE.lock").is_file()
        and (root / "maintainer" / "verify_release.py").is_file()
    ):
        print(
            "目标是 RQG 源码仓库；宿主项目 hook 安装器不能用于自身开发，请运行 maintainer/install_dev_hooks.py。",
            file=sys.stderr,
        )
        return 2
    result = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--git-path", "hooks/pre-push"],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="surrogateescape",
    )
    if result.returncode != 0:
        print("目标不是 Git 仓库，未安装 pre-push。", file=sys.stderr)
        return 1
    hook_path = Path(result.stdout.strip())
    if not hook_path.is_absolute():
        hook_path = root / hook_path
    hook_path = hook_path.resolve()
    if hook_path.exists():
        current = hook_path.read_text(encoding="utf-8")
        if _HOOK_MARKER not in current:
            print(
                f"已有非托管 pre-push，保持原文件不覆盖: {hook_path}", file=sys.stderr
            )
            return 1
        if current == _HOOK_TEXT:
            hook_path.chmod(
                hook_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
            )
            _exclude_report(root)
            print("Repository Quality Guard pre-push hook: READY")
            return 0
    hook_path.parent.mkdir(parents=True, exist_ok=True)
    hook_path.write_text(_HOOK_TEXT, encoding="utf-8")
    hook_path.chmod(
        hook_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
    )
    _exclude_report(root)
    print("Repository Quality Guard pre-push hook: READY")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
