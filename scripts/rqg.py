"""Standard-library front door for installed and source RQG commands."""

import argparse
import json
import os
from pathlib import Path
import runpy
import sys

SKILL = Path(".agents/skills/repository-quality-guard")
FLOW = """找复用 → 追影响 → 运行测试 → 审计 → 复核
  rqg install                      准备依赖和 Graph
  rqg api search "price"           查找已有接口
  rqg graph show --symbol price    查看上下游和定义
  rqg test --list                  选择测试范围
  rqg audit --staged               静态扫描并生成待填报告
  rqg rule QG195 QG004             查看规则与修复建议
  rqg verify --staged              核验同一范围与报告
使用 rqg COMMAND --help 逐级查看。
在项目或子目录运行，裸目录可通过 --repo PATH 指定项目。"""
HELP = {
    "install": (
        "install [--build_type {fat-lto,thin-lto,debug}] [--destination DIR] "
        "[--profile PROFILE]\n准备依赖和 Graph，可任选部署目录。"
    ),
    "rule": "rule CODE [CODE ...] [--json]\n例如 rqg rule QG195 QG004。离线按序查修复卡，修复后重跑 audit。",
    "test": "test [--tests-root DIR] [--test-source-root DIR ...] [--list] [--file PATH | --files PATH ...] [--case ID] [--report FILE]\n例如 rqg test --file tests/test_api.py。保留 rqgtest 原回执和退出码，之后运行 audit。",
    "audit": "audit [PATH] [--staged | --diff-base BASE] [--files FILES] [--profile PROFILE] [--report-output FILE] [--json-output FILE] [--mode MODE] [--targets-manifest FILE] [--semantic-cache]\n--mode ignore-diff --semantic-cache 复用单项目旧报告，跨快照草稿需复核。\n例如 rqg audit --staged。3 表示报告待补全，按报告填写后执行相同范围的 verify。",
    "verify": "verify [PATH] [--staged | --diff-base BASE] [--files FILES] [--profile PROFILE] [--report-output FILE] [--json-output FILE] [--mode MODE] [--review-deferral FILE] [--details]\n例如 rqg verify --staged。0 通过，1 拒绝，3 报告不完整，5 需复核。用 --details 展开问题。",
    "api": "api {search,build} [--repo PATH] [--output DIR] [--json]\n多语言检索示例 rqg api search 订单金额 'order amount'。search 默认在项目外建索引，build 显式导出。用 rqg api search --help 查看参数。",
    "api search": "api search QUERY [QUERY ...] [--terms TEXT] [--limit N] [--output DIR] [--profile PROFILE] [--json]\n多语言示例 rqg api search 订单金额 'order amount'。每个查询独立评分，合并排名。含空格的查询请加引号。默认返回前 10 项，用 graph show 查影响。空结果不代表能力不存在。注释可能缺失或语言不同，试用用户语言和英文关键词分别检索，已知符号时直接搜原名。",
    "api build": "api build [PATH] [--output DIR] [--profile PROFILE] [--json]\n例如 rqg api build . --output /tmp/catalog。默认导出到 docs/api-reference，6 表示覆盖不完整。search 使用同一 --output 可复用。",
    "graph": "graph {show,path,variable,contract,stats} [--repo PATH] [--json]\nshow 定义及双向栈，path 路径，variable 值来源，contract 契约，stats 静态统计。用 rqg graph show --help 查看参数。",
    "graph stats": "graph stats [--repo PATH] [--json]\n例如 rqg graph stats。仅统计静态已解析关系，再用 show 查看具体定义。",
}
for action, extra, example, note in [
    (
        "show",
        "[--references] [--direction callers|callees|both] [--context N] [--snippet-lines N]",
        "--symbol price",
        "默认上下各五层。引用与调用分别查询，再用 path 定位路径。",
    ),
    (
        "path",
        "--to NAME [--to-file PATH]",
        "--symbol order --to price",
        "路径 MAY 与单个调用点的 proven 分开解释，再查 variable。",
    ),
    (
        "variable",
        "--variable NAME",
        "--symbol price --variable tax",
        "核对绑定和来源，再查 contract。",
    ),
    ("contract", "", "--symbol price", "读取参数契约证据后补充行为测试。"),
]:
    HELP["graph " + action] = (
        f"graph {action} (--symbol NAME | --file PATH --line N) {extra} [--kind KIND] [--depth N] [--max-edges N] [--full] [--json]\n例如 rqg graph {action} {example}。{note} PARTIAL 表示覆盖有限。"
    )


def project(path):
    """Choose the nearest enclosing workspace without changing the working directory.

    Args:
        path: 开始查找的目录。

    Returns:
        最近的工作区，找不到时保留输入目录。
    """
    for parent in (path, *path.parents):
        if (parent / ".git").exists() or (
            parent / SKILL / "scripts/quality_guard.py"
        ).is_file():
            return parent
    return path


def install(root):
    """Publish the dispatcher for the selected interpreter and bind the trusted root.

    Args:
        root: 已完成依赖准备的 RQG 源码目录。

    Returns:
        无返回值。安装命令并记录绑定。
    """
    import hashlib
    import shlex
    import sysconfig
    import tempfile

    isolated = sys.prefix != sys.base_prefix
    folder = (
        Path(sys.executable).parent
        if isolated
        else Path(
            sysconfig.get_path("scripts", scheme=sysconfig.get_preferred_scheme("user"))
        )
    )
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / ("rqg.py" if os.name == "nt" else "rqg")
    python = sys.executable
    flag = "-I" if isolated else "-P"
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as f:
        if os.name != "nt":
            header = (
                "#!/bin/sh\n"
                f"'''exec' {shlex.quote(python)} {flag} \"$0\" \"$@\"\n"
                "' '''\n"
            )
            f.write(header.encode())
        f.write((root / "scripts/rqg.py").read_bytes())
    temp = Path(f.name)
    temp.chmod(0o755)
    temp.replace(dest)
    if os.name == "nt":
        (folder / "rqg.cmd").write_text(
            f'@echo off\n"{python}" {flag} "%~dp0rqg.py" %*\n'
        )
    key = hashlib.sha256(os.fsencode(root)).hexdigest()
    bindings = folder / "rqg-roots"
    bindings.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=bindings, delete=False) as f:
        f.write(os.fsencode(root))
    Path(f.name).replace(bindings / key)
    print(f"rqg 已安装。运行 {dest} --help 查看命令。", file=sys.stderr)


def locate(repo, *, source_only=False):
    """Only load explicitly installed trees. Prefer a local deployment to a source checkout.

    Args:
        repo: 命令针对的项目目录。
        source_only: 安装命令需要包含 Graph 还原配方的源码目录。

    Returns:
        显式安装且可用于该项目的 RQG 根目录。
    """
    folder = Path(__file__).parent / "rqg-roots"
    if not folder.is_dir():
        raise ValueError(
            "请在 RQG 源码目录运行 python3 scripts/quality_guard.py install"
        )
    roots = {
        Path(os.fsdecode(f.read_bytes())) for f in folder.iterdir() if len(f.name) == 64
    }
    active = {r for r in roots if (r / "scripts/quality_guard.py").is_file()}
    if source_only:
        active = {
            r for r in active if (r / "runtime/rqggraph/crates/restore.py").is_file()
        }
        if not active:
            raise ValueError(
                "请在 RQG 源码目录运行 python3 scripts/quality_guard.py install"
            )
    for base in (repo, *repo.parents):
        if base / SKILL in active:
            return base / SKILL
        if base in active:
            return base
    choices = {r for r in active if r.parts[-3:] != SKILL.parts}
    if len(choices) != 1:
        raise ValueError(
            "需要唯一的项目绑定，请使用 --repo 指定已安装的项目。候选 "
            + ", ".join(map(str, sorted(active)))
        )
    return choices.pop()


def dispatch(args, root=None):
    """Resolve help, rules and SDK requests before importing the analysis stack.

    Args:
        args: 不含程序名的参数序列。
        root: 可选的已绑定 RQG 根目录。

    Returns:
        所选子命令的进程退出码。
    """
    args = list(args)
    if not args or args[0] in ("-h", "--help"):
        print(FLOW)
        return 0
    command = args[0]
    if command == "install":
        if root is None and {"-h", "--help"}.intersection(args):
            print("rqg " + HELP["install"])
            return 0
        source = root or locate(project(Path.cwd()), source_only=True)
        if not (source / "runtime/rqggraph/crates/restore.py").is_file():
            raise ValueError(
                "请在 RQG 源码目录运行 python3 scripts/quality_guard.py install"
            )
        runpy.run_path(str(source / "scripts/install_source.py"))["main"](args[1:])
        return 0
    if command not in HELP and command not in (
        "doc-search",
        "doc-generate",
        "evidence",
    ):
        raise ValueError(f"未知命令 {command}，请查看 rqg --help")
    if command in HELP and any(i in args for i in ("-h", "--help")):
        key = (
            " ".join(args[:2])
            if command in ("api", "graph") and not args[1].startswith("-")
            else command
        )
        if key not in HELP:
            raise ValueError("未知命令 " + key)
        print(
            "rqg "
            + HELP[key]
            + "\n--repo PATH 指定根目录。查询成功返回 0，参数错误返回 2。"
        )
        return 0
    parser = argparse.ArgumentParser(prog="rqg", add_help=False, allow_abbrev=False)
    parser.add_argument("--repo", type=Path)
    opts, rest = parser.parse_known_args(args[1:])
    repo = opts.repo.resolve() if opts.repo else project(Path.cwd())
    if command in ("audit", "verify", "api") and rest:
        pos = (
            rest[1:]
            if command == "api" and rest[0] == "build"
            else rest
            if command != "api"
            else []
        )
        if pos and not pos[0].startswith("-"):
            if opts.repo:
                raise ValueError("PATH 与 --repo 只能选择一个")
            repo = Path(pos[0]).resolve()
    if not repo.is_dir():
        raise ValueError(f"无效项目目录 {repo}")
    root = root or locate(repo)
    if command == "rule":
        lookup = runpy.run_path(str(root / "runtime/src/rule_lookup.py"))
        parser.add_argument("--json", action="store_true")
        parser.add_argument("codes", nargs="+")
        options = parser.parse_args(rest)
        codes = lookup["requested_codes"](options.codes)
        rules = lookup["RULES_PATH"].read_text(encoding="utf8")
        cards = lookup["render_rule_cards"]
        if options.json:
            print(
                json.dumps(
                    {
                        "rules": [
                            dict(code=c, markdown=cards([c], rules)) for c in codes
                        ]
                    },
                    ensure_ascii=False,
                )
            )
        else:
            print(cards(codes, rules), end="")
        return 0
    if command in ("graph", "api"):
        if not rest or command + " " + rest[0] not in HELP:
            raise ValueError("请选择子命令。rqg " + command + " --help")
        action = rest.pop(0)
        if command == "graph":
            if any(
                a.split("=")[0]
                in (
                    "--graph-action",
                    "--graph-stats",
                    "--contract-evidence",
                    "--rule",
                    "--api",
                )
                for a in rest
            ):
                raise ValueError("请使用相应的 rqg 子命令")
            if action == "stats" and any(a != "--json" for a in rest):
                raise ValueError("graph stats 只接受 --repo 和 --json")
            for option, owner in [
                ("--variable", "variable"),
                ("--to", "path"),
                ("--references", "show"),
            ]:
                used = any(a.split("=")[0] == option for a in rest)
                if (
                    used
                    and action != owner
                    or action == owner
                    and not used
                    and owner != "show"
                ):
                    raise ValueError(f"{option} 属于 graph {owner}，请核对参数")
            args = ["evidence", "--repo", str(repo), "--graph-action", action, *rest]
            if action == "path" and not any(
                a.split("=")[0] == "--direction" for a in rest
            ):
                args.extend(["--direction", "callees"])
            if action == "contract":
                args.append("--contract-evidence")
            if action == "stats":
                args.append("--graph-stats")
        elif action == "search":
            args = ["doc-search", str(repo), *rest]
        else:
            args = [
                "doc-generate",
                *(
                    [str(repo)]
                    if opts.repo or not rest or rest[0].startswith("-")
                    else []
                ),
                *rest,
            ]
    elif command in ("audit", "verify") and opts.repo:
        args = [command, str(repo), *rest]
    elif command == "test":
        parser.add_argument("--tests-root", type=Path)
        scope, _ = parser.parse_known_args(rest)
        if opts.repo is None and Path("tests").is_dir():
            repo = Path.cwd()
        if scope.tests_root is None:
            rest.extend(["--tests-root", str(repo / "tests")])
        if not (scope.tests_root or repo / "tests").is_dir():
            raise ValueError(
                "未找到 tests 测试目录，请用 --tests-root DIR 指定测试范围"
            )
        args = ["test", *rest]
    if __name__ == "__main__":
        import signal

        signal.signal(signal.SIGTERM, signal.default_int_handler)
        runpy.run_path(str(root / "runtime/src/process_lifecycle.py"))[
            "install_parent_death_guard"
        ]()
    workflow = runpy.run_path(str(root / "scripts/quality_guard.py"))["run_workflow"]
    if command == "test":
        return workflow(args, test_repo=repo)
    return workflow(args)


def main(args, root=None):
    """Expose a predictable argument-error exit for a failed project selection.

    Args:
        args: 不含程序名的参数序列。
        root: 可选的已绑定 RQG 根目录。

    Returns:
        所选子命令的进程退出码。
    """
    try:
        return dispatch(args, root)
    except (OSError, ValueError, RuntimeError) as e:
        print(f"rqg: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        raise SystemExit(143)
