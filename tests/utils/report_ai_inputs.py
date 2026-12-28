"""完整报告验收所需的真实 Git 输入、独立业务真值及公开 CLI 操作。"""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

_BASE = '''"""提供两种收费计算场景。"""


def invoice(amount: int) -> int:
    """计算普通账单。

    Args:
        amount: 基础费用。

    Returns:
        普通账单总额。
    """
    return amount + 2


def priority_invoice(amount: int) -> int:
    """计算优先账单。

    Args:
        amount: 基础费用。

    Returns:
        优先账单总额。
    """
    return amount * 2 + 2
'''
_AFTER = (
    _BASE.replace("return amount + 2", "return service_charge(amount)").replace(
        "return amount * 2 + 2", "return service_charge(amount * 2)"
    )
    + '''

def service_charge(amount: int) -> int:
    """计算两种账单共同承担的新计价费用。

    Args:
        amount: 基础费用。

    Returns:
        加入服务费用后的数额。
    """
    return amount + 3
'''
)
_MANUAL = {
    "行为需求": "普通及优先账单统一采用3元服务费，优先账单先将基础费乘二。",
    "可验证场景": "基础费4元时普通7元、优先11元；0元时均为3元。",
    "设计边界与唯一所有者": "sample.py service_charge拥有共同服务费算法；两个原账单入口保留。",
    "本轮非目标": "本场景不包含外部支付、数据持久化和发布操作。",
    "检查范围": "Git HEAD和sample.py的全部函数、两条实际消费边。",
    "可继续削减项": "旧的两处重复计价常量可合并。",
    "已执行减法": "共享service_charge后两个账单不再各自维护费率。",
    "保留项证据": "invoice与priority_invoice各有公开计价合同；服务费为共用独立业务责任。",
    "Reduction结论": "COMPLETE 两个账单入口保留，重复收费逻辑已统一。",
}
_QUESTIONS = (
    ("费用需求及边界见两种账单的固定输入。", "基础费4与0的账单输出已独立核对。"),
    (
        "HEAD和当前sample.py的两个既有签名、服务费变化。",
        "本测试需求授权新增费率；实际存量签名变化仍交静态兼容性账本。",
    ),
    (
        "HEAD仅两种各自计费函数，当前service_charge由两者消费。",
        "唯一费率所有者避免重复实现。",
    ),
    ("sample.py中没有类和继承关系。", "本场景仅为函数级共享计费。"),
    (
        "两个原计费入口的加法改由共享计费函数完成。",
        "保留独立计价责任而非单用转发包装。",
    ),
    (
        "源码为直接整数加法与乘法，无fallback或动态属性。",
        "本场景没有新增未决语义义务。",
    ),
    ("三函数docstring对应整数参数和实际输出。", "输入输出说明与固定账单场景一致。"),
    ("计价函数为纯整数运算，无缓存、事务及异步资源。", "不存在新增资源所有权。"),
    ("普通回归仍由QG179与Profile阻断处理。", "接口必要性答卷不豁免普通质量问题。"),
    ("3元费率源于固定业务输入，未用启发式判断。", "显式业务常量与测试真值一致。"),
    (
        "独立账单预期为7、11、3、3，执行实际公开函数核对。",
        "对公开输入输出验证，未固定内部实现。",
    ),
)


def _answer_fixture(text: str) -> tuple[str, str, str]:
    """仅给固定账单测试场景填写独立业务答卷，返回答卷及其绑定身份。"""
    match = re.search(
        r"^\| (ADD-\d+) \| .* \| `(RQG-EVIDENCE-[0-9a-f]{64})` \|$", text, re.M
    )
    if match is None:
        raise AssertionError("真实Audit未生成新增接口证据")
    identifier, token = match.groups()
    row = (
        f"| {identifier} | `service_charge` | HEAD只有两处计价实现 | "
        "sample.py service_charge | 共享固定服务费避免两处重复维护 | "
        f"{token} sample.invoice与sample.priority_invoice实际调用 | JUSTIFIED |"
    )
    text = text.replace(
        f"| {identifier} | `service_charge` | PENDING | PENDING | PENDING | PENDING | PENDING |",
        row,
    )
    for key, value in _MANUAL.items():
        text = text.replace(f"- {key}：PENDING", f"- {key}：{value}")
    for evidence, conclusion in _QUESTIONS:
        text = text.replace(
            "- 状态：PENDING\n- 证据：PENDING\n- 结论：PENDING",
            f"- 状态：PASS\n- 证据：{evidence}\n- 结论：{conclusion}",
            1,
        )
    text = text.replace(
        'git commit -m "PENDING: 概括整个 patch\n\n- PENDING\n- PENDING"',
        'git commit -m "fix: 统一两种账单服务费\n\n- 合并共同计价责任\n- 保留原账单合同"',
    )
    return text, row, token


def prepare_report_ai_cases():
    """Prepare each original scenario while retaining its temporary project."""
    for scenario in (
        "valid", "missing", "duplicate", "wrong-symbol", "wrong-binding",
        "blocking", "stale", "duplicate-auto", "wrong-static", "compatibility",
        "profile-review", "profile-blocker",
    ):
        yield from _prepare_report_ai_case(scenario)


def _prepare_report_ai_case(scenario):
    """Prepare the real Audit and the input for the production Verify CLI."""
    global _report_context, _verify_observation
    runtime = Path(__file__).resolve().parents[2]
    with TemporaryDirectory(prefix="rqg-report-ai-") as directory:
        root = Path(directory)
        project = root / "project"
        project.mkdir()
        source = project / "sample.py"
        source.write_text(_BASE, encoding="utf-8")
        for command in (
            ("init", "-q"),
            ("add", "sample.py"),
            (
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.invalid",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "-qm",
                "固定账单基线",
            ),
        ):
            subprocess.run(
                ("git", *command), cwd=project, check=True, capture_output=True
            )
        after = _AFTER
        if scenario == "compatibility":
            after = after.replace(
                "def invoice(amount: int) -> int:",
                "def invoice(amount: int, /) -> int:",
            )
        source.write_text(after, encoding="utf-8")
        profile_options = []
        if scenario in {"profile-review", "profile-blocker"}:
            profile = root / "profile"
            profile.mkdir()
            manifest = {
                "schema": "repository-quality-guard/profile-v1",
                "name": "report-fixture",
                "version": "1",
            }
            if scenario == "profile-review":
                manifest["capabilities"] = ["interface-approval-required"]
            else:
                manifest["rules"] = {"levels": {"QG181": "BLOCKER"}}
            (profile / "profile.json").write_text(
                json.dumps(manifest), encoding="utf-8"
            )
            profile_options = ["--profile", str(profile)]
        path = root / "audit.md"
        machine = root / "audit.json"
        environment = os.environ.copy()
        environment["REPO_QUALITY_GUARD_CACHE_DIR"] = str(root / "cache")
        common = [
            str(project),
            "--diff-base",
            "HEAD",
            "--report-output",
            str(path),
            *profile_options,
        ]
        audit = subprocess.run(
            [
                sys.executable,
                str(runtime / "scripts/quality_guard.py"),
                "audit",
                *common,
                "--json-output",
                str(machine),
            ],
            cwd=runtime,
            env=environment,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if not path.is_file() or not machine.is_file():
            raise RuntimeError(f"Audit未生成报告 rc={audit.returncode}: {audit.stderr}")
        text = path.read_text(encoding="utf-8")
        scan = json.loads(machine.read_text(encoding="utf-8"))["scan"]
        observed = subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                "import sample; print(sample.invoice(4),sample.priority_invoice(4),sample.invoice(0),sample.priority_invoice(0))",
            ],
            cwd=project,
            capture_output=True,
            text=True,
            check=True,
        )
        business_ok = observed.stdout.strip() == "7 11 3 3"
        impact_ok = (
            any(
                item["symbol"] == "service_charge"
                and set(item["direct_callers"])
                == {"sample.invoice", "sample.priority_invoice"}
                and item["resolution"] == "static"
                for item in scan["relation_graph"]["interface_impacts"]
            )
            and "dynamic_or_external_callers" in text
            and "UNKNOWN" in text
        )
        filled, row, token = _answer_fixture(text)
        if scenario == "missing":
            filled = filled.replace(row, "")
        elif scenario == "duplicate":
            filled = filled.replace(row, row + "\n" + row)
        elif scenario == "wrong-symbol":
            filled = filled.replace(row, row.replace("`service_charge`", "`invoice`"))
        elif scenario == "wrong-binding":
            filled = filled.replace(row, row.replace(token, "RQG-EVIDENCE-" + "0" * 64))
        elif scenario == "blocking":
            filled = filled.replace(row, row.replace("JUSTIFIED", "BLOCKING"))
        elif scenario == "stale":
            source.write_text(
                after.replace("return amount + 3", "return amount + 4"),
                encoding="utf-8",
            )
        elif scenario == "duplicate-auto":
            block = re.search(
                r"<!-- RQG:AUTO:BEGIN additions -->.*?<!-- RQG:AUTO:END additions -->",
                filled,
                re.S,
            )
            if block is None:
                raise AssertionError("新增事实区块缺失")
            filled = filled.replace(block.group(), block.group() + "\n" + block.group())
        elif scenario == "wrong-static":
            filled = filled.replace(
                "tool_status: REVIEW_REQUIRED", "tool_status: ACCEPT"
            )
        path.write_text(filled, encoding="utf-8")
        _report_context = (audit.returncode, business_ok, impact_ok, path, filled)
        _verify_observation = None
        yield (
            (
                [sys.executable, str(runtime / "scripts/quality_guard.py"), "verify", *common],
            ),
            {
                "cwd": runtime,
                "env": environment,
                "capture_output": True,
                "text": True,
                "timeout": 30,
                "check": False,
            },
        )
        verify = _verify_observation
        evidence_dir = os.environ.get("RQG_REPORT_AI_EVIDENCE_DIR")
        if evidence_dir and verify is not None:
            output = Path(evidence_dir) / scenario
            output.mkdir(parents=True, exist_ok=True)
            for name, value in {
                "audit.md": text,
                "answer.md": filled,
                "audit.json": machine.read_text(encoding="utf-8"),
                "audit.stdout": audit.stdout,
                "audit.stderr": audit.stderr,
                "verify.stdout": verify.stdout,
                "verify.stderr": verify.stderr,
                "sample.py": source.read_text(encoding="utf-8"),
            }.items():
                (output / name).write_text(value, encoding="utf-8")


def report_context():
    """Return the current scenario's evidence for comparison."""
    return _report_context


def record_verify_observation(result):
    """Retain the Verify output for the optional external evidence bundle."""
    global _verify_observation
    _verify_observation = result
