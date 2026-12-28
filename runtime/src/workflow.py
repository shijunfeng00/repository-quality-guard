"""Repository Quality Guard unified Agent-facing workflow."""

from __future__ import annotations

import argparse
import copy
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from dataclasses import asdict
from pathlib import Path

from . import cli as legacy_cli
from .api_catalog import (
    apply_search_strategy,
    build_api_catalog,
    search_api_catalog,
    search_output,
)
from .compact_report import (
    REPORT_FILENAME,
    render_compact_report,
    reuse_semantic_review,
    semantic_items,
    validate_compact_report,
)
from .gate_status import code_status
from .report_schema import BASELINE_GATE_EXEMPT_CODES
from .review_deferral import load_review_deferral
from .scan_snapshot import scan_target_cached

REPORT_GATE_EXIT_CODE = 3
REVIEW_REQUIRED_EXIT_CODE = 5


def _write_cli_line(message: str, error: bool = False) -> None:
    """向 CLI 协议流写一行文本；stderr 只承载错误信息。"""
    stream = sys.stderr if error else sys.stdout
    stream.write(message + "\n")


def _common_target_options(parser: argparse.ArgumentParser) -> None:
    """向子命令加入统一目标、Git、profile 与可选文件范围参数。"""
    parser.add_argument("path", nargs="?", default=".", help="目标 Git 仓库或子目录。")
    parser.add_argument("--profile", metavar="PROFILE")
    parser.add_argument("--diff-base", default=None, metavar="COMMIT")
    parser.add_argument("--staged", action="store_true")
    parser.add_argument(
        "--files", default=None, metavar="FILES", help="逗号分隔的文件范围。"
    )


def build_parser() -> argparse.ArgumentParser:
    """
    构造只有四个一级动作的稳定 Agent-facing CLI。

    Returns:
        配置完成的 ``ArgumentParser``。
    """
    parser = argparse.ArgumentParser(
        prog="quality-guard",
        description="Repository Quality Guard：文档生成、能力检索、审计与最终只读验收。",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    evidence = subparsers.add_parser(
        "evidence", help="从真实源码快照查询规则、符号、调用图及变量/Flow状态。"
    )
    from .evidence_lookup import add_arguments as _add_evidence_arguments

    _add_evidence_arguments(evidence)
    evidence.set_defaults(full=False)

    generate = subparsers.add_parser(
        "doc-generate", help="生成或增量刷新接口文档/catalog。"
    )
    _common_target_options(generate)
    generate.add_argument(
        "--output", default=None, help="接口目录输出路径；默认 docs/api-reference。"
    )

    search = subparsers.add_parser("doc-search", help="BM25 检索已有接口能力。")
    _common_target_options(search)
    search.add_argument("query", nargs="+", help="自然语言、符号或类型能力描述。")
    search.add_argument("--terms", default="")
    for query in (generate, search):
        query.add_argument("--json", action="store_true")
    search.add_argument("--limit", type=int, default=10)
    search.add_argument(
        "--output", default=None, help="接口索引目录，默认保存在项目外。"
    )

    audit = subparsers.add_parser("audit", help="扫描当前修改并生成紧凑语义审计报告。")
    _common_target_options(audit)
    audit.add_argument(
        "--semantic-cache",
        action="store_true",
        help="单目标 ignore-diff 复用本地报告。快照变化后仅预填证据一致的审阅草稿，须复核。",
    )
    audit.add_argument(
        "--report-output",
        default=None,
        help="报告路径；默认仓库根 代码质量审计报告.md。",
    )
    audit.add_argument(
        "--json-output",
        default=None,
        help="可选机器可读扫描结果 JSON；包含完整 Finding 与扫描范围信息。",
    )
    audit.add_argument(
        "--targets-manifest",
        default=None,
        help=(
            "可选独立多目标清单；在一次 audit 进程中逐目标隔离扫描并输出批量 Finding。"
            "需同时指定 --json-output 与 --report-output。"
        ),
    )
    audit.add_argument(
        "--mode",
        choices=("normal", "ignore-diff", "cleanup"),
        default=None,
        help="审计模式；默认 normal。忽略 diff 与强制清零须获得用户授权。",
    )

    verify = subparsers.add_parser("verify", help="最终只读重扫并验证报告。")
    _common_target_options(verify)
    verify.add_argument("--details", action="store_true")
    verify.add_argument(
        "--review-deferral",
        type=Path,
        help="本次全仓 Verify 使用的外部延期确认 JSON，绑定干净的 Git HEAD 和报告。",
    )
    verify.add_argument(
        "--report-output",
        default=None,
        help="报告路径；默认仓库根 代码质量审计报告.md。",
    )
    verify.add_argument(
        "--mode",
        choices=("normal", "ignore-diff", "cleanup"),
        default=None,
        help="必须与 audit 使用同一审计模式。",
    )
    return parser


def _resolve_audit_mode(options: argparse.Namespace) -> argparse.Namespace:
    """Return a normalized audit policy without changing the caller's options.

    Args:
        options: Parsed CLI options, including explicit and legacy modes.

    Returns:
        A new namespace retaining all options with one resolved audit policy.
    """
    effective_mode = options.mode or "normal"
    if effective_mode != "normal" and (options.diff_base or options.staged):
        raise ValueError("非 normal 模式不能同时使用 --diff-base 或 --staged")
    normalized = copy.copy(options)
    normalized.mode = effective_mode
    normalized.debt_mode = "cleanup" if effective_mode == "cleanup" else "progressive"
    return normalized


def _scoped_file_arguments(options: argparse.Namespace) -> str:
    """把相对 ``--files`` 转为以位置目标目录为基准的绝对文件列表。"""
    base = Path(options.path).expanduser().resolve()
    if not base.is_dir():
        raise ValueError(f"目标目录不存在: {base}")
    resolved: list[str] = []
    for raw in options.files.split(","):
        value = raw.strip()
        if not value:
            continue
        candidate = Path(value).expanduser()
        path = (
            candidate.resolve()
            if candidate.is_absolute()
            else (base / candidate).resolve()
        )
        resolved.append(str(path))
    if not resolved:
        raise ValueError("--files 没有解析到任何文件")
    return ",".join(resolved)


def _legacy_args(
    options: argparse.Namespace, include_files: bool = True
) -> argparse.Namespace:
    """把四命令公共参数转换为现有扫描内核的 ``argparse.Namespace``。"""
    argv: list[str] = []
    if include_files and options.files:
        argv.extend(["--files", _scoped_file_arguments(options)])
    else:
        argv.append(options.path)
    if options.profile:
        argv.extend(["--profile", options.profile])
    if options.diff_base:
        argv.extend(["--diff-base", options.diff_base])
    if options.staged:
        argv.append("--staged")
    mode = options.mode if options.command in {"audit", "verify"} else "normal"
    if mode != "normal":
        argv.extend(["--mode", mode])
    return legacy_cli.build_parser().parse_args(argv)


def _doc_target(options: argparse.Namespace) -> legacy_cli.AuditTarget:
    """解析文档命令仓库根；``--files`` 只决定刷新范围。"""
    return legacy_cli.resolve_target(_legacy_args(options, include_files=False))


def _resolve_report(root: Path, value: str | None) -> Path:
    """解析审计报告输出路径。"""
    if value is None:
        return root / REPORT_FILENAME
    path = Path(value).expanduser()
    return path.resolve() if path.is_absolute() else (Path.cwd() / path).resolve()


def _changed_paths(value: str | None) -> tuple[str, ...] | None:
    """解析 doc-generate/doc-search 的显式增量文件范围。"""
    if not value:
        return None
    return tuple(item.strip() for item in value.split(",") if item.strip())


def _append_search_ledger(
    output: Path, query: str, hits: list[object], metrics: dict[str, object]
) -> None:
    """Append search evidence while automatically discarding stale source revisions."""
    output.mkdir(parents=True, exist_ok=True)
    source_digest = str(metrics["source_digest"] or "")
    if not source_digest:
        raise ValueError("doc-search metrics missing source_digest")
    entry = {
        "schema": "repository-quality-guard/api-search-ledger-v1",
        "time_ns": time.time_ns(),
        "source_digest": source_digest,
        "query": query,
        "metrics": metrics,
        "results": [
            {
                "rank": rank,
                "score": hit.score,
                "symbol": hit.record.symbol,
                "symbol_id": hit.record.symbol_id,
                "source_sha256": hit.record.source_sha256,
                "source_snapshot_sha256": hit.record.source_snapshot_sha256,
                "kind": hit.record.kind,
                "language": hit.record.language,
                "provider": hit.record.provider,
                "provider_version": hit.record.provider_version,
                "toolchain_id": hit.record.toolchain_id,
                "invocation_digest": hit.record.invocation_digest,
                "binding": hit.record.binding,
                "path": hit.record.path,
                "line": hit.record.line,
                "signature": hit.record.signature,
            }
            for rank, hit in enumerate(hits, 1)
        ],
    }
    ledger = output / "search-ledger.jsonl"
    retained: list[str] = []
    if ledger.is_file():
        for line in ledger.read_text(encoding="utf-8").splitlines():
            try:
                previous = json.loads(line)
            except json.JSONDecodeError:
                continue
            try:
                previous_digest = previous["source_digest"]
            except (KeyError, TypeError):
                continue
            if previous_digest == source_digest:
                retained.append(
                    json.dumps(previous, ensure_ascii=False, separators=(",", ":"))
                )
    retained.append(json.dumps(entry, ensure_ascii=False, separators=(",", ":")))
    temporary = ledger.with_suffix(ledger.suffix + ".tmp")
    temporary.write_text("\n".join(retained) + "\n", encoding="utf-8")
    os.replace(temporary, ledger)


def _run_doc_generate(options: argparse.Namespace) -> int:
    """执行全量或范围增量接口文档刷新。"""
    target = _doc_target(options)
    with redirect_stdout(sys.stderr):
        config = legacy_cli.api_catalog_config(target, options.profile)
    output = (
        target.root / "docs" / "api-reference"
        if options.output is None
        else Path(options.output).expanduser().resolve()
    )
    metrics = build_api_catalog(
        target.root,
        output,
        config,
        changed_paths=_changed_paths(options.files),
    )
    (output / "search-ledger.jsonl").unlink(missing_ok=True)
    status = str(metrics["coverage"])
    if options.json:
        _write_cli_line(json.dumps(metrics, ensure_ascii=False))
        return 6 if status != "COMPLETE" else 0
    language_symbols = (
        ",".join(
            f"{language}:{count}"
            for language, count in sorted(metrics["language_symbols"].items())
        )
        or "none"
    )
    uncovered = (
        ",".join(
            f"{language}:{count}"
            for language, count in sorted(metrics["uncovered_languages"].items())
        )
        or "none"
    )
    _write_cli_line(
        f"doc-generate {status} "
        f"mode={metrics['mode']} symbols={metrics['symbols']} "
        f"language_symbols={language_symbols} uncovered={uncovered} "
        f"changed_files={metrics['changed_files']} hashed_files={metrics['hashed_files']} "
        f"total={metrics['total_seconds']:.4f}s index={metrics['index_seconds']:.4f}s"
    )
    _write_cli_line(str(output / "INDEX.md"))
    return 6 if status != "COMPLETE" else 0


def _run_doc_search(options: argparse.Namespace) -> int:
    """执行自动增量保鲜后的 BM25 TopK 能力检索。"""
    if any(not text.strip() for text in options.query):
        raise ValueError("请输入非空查询")
    if options.limit <= 0:
        raise ValueError("--limit 必须大于 0")
    target = _doc_target(options)
    with redirect_stdout(sys.stderr):
        config, profile = legacy_cli.api_catalog_context(target, options.profile)
    primary, *others = options.query
    if options.terms.strip():
        others.append(options.terms)
    output = search_output(target.root, options.output)
    hits, metrics = search_api_catalog(
        target.root,
        output,
        config,
        primary,
        terms=tuple(others),
        limit=options.limit,
        changed_paths=_changed_paths(options.files),
    )
    hits = apply_search_strategy(profile, primary, hits, target.root, options.limit)
    metrics["queries"] = [primary, *others]
    _append_search_ledger(output, primary, hits, metrics)
    if options.json:
        _write_cli_line(
            json.dumps(
                dict(metrics=metrics, hits=[asdict(h) for h in hits]),
                ensure_ascii=False,
            )
        )
        return 0
    _write_cli_line(
        f"doc-search PASS coverage={metrics['coverage']} "
        f"refresh={metrics['refresh_mode']} changed_files={metrics['changed_files']} "
        f"prepare={metrics['catalog_prepare_seconds']:.4f}s "
        f"index={metrics['index_seconds']:.4f}s "
        f"search={metrics['search_seconds'] * 1000:.3f}ms total={metrics['total_seconds']:.4f}s"
    )
    for rank, hit in enumerate(hits, 1):
        summary = (hit.record.docstring or hit.record.comments or " ").splitlines()[0][
            :120
        ]
        _write_cli_line(
            f"{rank:>2}. {hit.record.symbol} score={hit.score:.3f} "
            f"{hit.record.path}:{hit.record.line} "
            f"[{hit.record.language}/{hit.record.visibility}] "
            f"provider={hit.record.provider}@{hit.record.provider_version or 'n/a'} "
            f"binding={hit.record.binding} match={','.join(hit.matched_fields)} {summary}"
        )
    if not hits:
        _write_cli_line(
            "未召回候选；不得据此认定能力不存在，必须继续直接阅读源码。可用用户语言描述需求，追加英文查询作为第二个参数，或直接搜符号原名。"
        )
    else:
        _write_cli_line(
            "候选仅用于高召回；必须阅读 TopK 真实源码与调用方后再作复用/所有权裁决。"
        )
    return 0


def _scan_for_workflow(
    options: argparse.Namespace, *, reuse: bool = True
) -> tuple[
    legacy_cli.AuditTarget,
    legacy_cli.ScanReport,
    legacy_cli.InterfaceDiffReport,
    str,
]:
    """使用强指纹扫描快照；失效时完整重扫且不减少任何规则。"""
    target, report, interface, revision, cache_status = scan_target_cached(
        _legacy_args(options), reuse=reuse
    )
    _write_cli_line(f"scan-snapshot {cache_status}")
    return target, report, interface, revision


def _audit_batch_parallelism(target_count: int) -> tuple[int, int]:
    """读取一次可用 CPU 容量，并返回该容量与目标数约束下的并发数。

    Args:
        target_count: 本批次待审计的目标数，必须为正数。

    Returns:
        可用 CPU 容量与实际 worker 数；系统无法确定容量时均至少为一。
    """
    if target_count < 1:
        raise ValueError("Audit batch target_count 必须大于 0。")
    available = None
    if sys.version_info >= (3, 13):
        available = os.process_cpu_count()
    if not available and sys.platform == "linux":
        try:
            available = len(os.sched_getaffinity(0))
        except OSError as error:
            _write_cli_line(
                f"无法读取进程 CPU 亲和性，改用系统容量：{error}", error=True
            )
    if not available:
        available = os.cpu_count()
    cpu_capacity = available or 1
    return cpu_capacity, max(1, min(target_count, cpu_capacity))


def _scan_audit_batch_target(
    item: tuple[str, argparse.Namespace],
) -> tuple[dict[str, object], str]:
    """Run one target in its existing isolated Scan Worker and render its summary."""
    case_id, target_options = item
    target, report, _interface_diff, revision = _scan_for_workflow(target_options)
    compact = render_compact_report(
        report,
        revision=revision,
        existing=None,
        debt_mode=target_options.debt_mode,
        audit_mode=target_options.mode,
    )
    validation = validate_compact_report(
        compact,
        report,
        revision=revision,
        debt_mode=target_options.debt_mode,
        audit_mode=target_options.mode,
    )
    status = "READY_FOR_VERIFY" if not validation.issues else "UNVERIFIED"
    scan = report.to_dict()
    result = {
        "id": case_id,
        "target": {
            "root": str(target.root),
            "git_repository": report.git_repository,
            "comparison_target": report.comparison_target,
            "comparison_mode": report.comparison_mode,
        },
        "audit": {
            "mode": target_options.mode,
            "debt_mode": target_options.debt_mode,
            "status": status,
            "report_issues": list(validation.issues),
        },
        "scan": scan,
    }
    summary = scan["summary"]
    report_line = "| `{}` | {} | {} | {} | {} | {} | {} |".format(
        case_id,
        status,
        report.files_scanned,
        summary["critical"],
        summary["error"],
        summary["warning"],
        summary["info"],
    )
    return result, report_line


def _run_audit_batch(options: argparse.Namespace) -> int:
    """Run independent targets with CPU-bounded concurrency and aggregate in manifest order."""
    if not options.json_output or not options.report_output:
        raise ValueError(
            "audit --targets-manifest 必须同时指定 --json-output 和 --report-output。"
        )
    if options.files or options.diff_base or options.staged:
        raise ValueError(
            "audit --targets-manifest 的文件范围与 Git 比较参数必须写入各目标记录。"
        )
    manifest_path = Path(options.targets_manifest).expanduser().resolve()
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    if (
        type(payload) is not dict
        or payload.get("schema") != "repository-quality-guard/audit-targets-v1"
        or type(payload.get("targets")) is not list
        or not payload["targets"]
    ):
        raise ValueError(
            "targets manifest 必须符合 audit-targets-v1 且包含非空 targets。"
        )

    # Validate/freeze every target before dispatch; malformed input must not leave
    # a partially executed batch. Each target still owns its isolated subprocess.
    target_items: list[tuple[str, argparse.Namespace]] = []
    seen_ids: set[str] = set()
    for index, item in enumerate(payload["targets"], 1):
        if type(item) is not dict:
            raise ValueError(f"targets[{index - 1}] 必须是对象。")
        allowed_fields = {
            "id",
            "path",
            "profile",
            "diff_base",
            "staged",
            "files",
            "mode",
        }
        unknown_fields = set(item) - allowed_fields
        if unknown_fields:
            raise ValueError(
                f"targets[{index - 1}] 包含未知字段：{', '.join(sorted(unknown_fields))}"
            )
        case_id = item.get("id")
        raw_path = item.get("path")
        if type(case_id) is not str or not case_id.strip():
            raise ValueError(f"targets[{index - 1}].id 必须是非空字符串。")
        if case_id in seen_ids:
            raise ValueError(f"targets manifest 包含重复 id：{case_id}")
        seen_ids.add(case_id)
        if type(raw_path) is not str or not raw_path.strip():
            raise ValueError(f"targets[{index - 1}].path 必须是非空字符串。")
        target_path = Path(raw_path).expanduser()
        if not target_path.is_absolute():
            target_path = manifest_path.parent / target_path
        target_path = target_path.resolve()
        if not target_path.is_dir():
            raise ValueError(f"目标目录不存在：{target_path}")

        target_options = copy.copy(options)
        target_options.path = str(target_path)
        target_options.profile = item.get("profile", options.profile)
        target_options.diff_base = item.get("diff_base")
        target_options.staged = item.get("staged", False)
        target_options.files = item.get("files")
        target_options.mode = item.get("mode", options.mode)
        if (
            target_options.profile is not None
            and type(target_options.profile) is not str
        ):
            raise ValueError(f"targets[{index - 1}].profile 必须是字符串或 null。")
        if (
            target_options.diff_base is not None
            and type(target_options.diff_base) is not str
        ):
            raise ValueError(f"targets[{index - 1}].diff_base 必须是字符串或 null。")
        if target_options.files is not None and type(target_options.files) is not str:
            raise ValueError(f"targets[{index - 1}].files 必须是字符串或 null。")
        if type(target_options.staged) is not bool:
            raise ValueError(f"targets[{index - 1}].staged 必须是布尔值。")
        if target_options.mode not in (None, "normal", "ignore-diff", "cleanup"):
            raise ValueError(f"targets[{index - 1}].mode 非法。")
        target_items.append((case_id, _resolve_audit_mode(target_options)))

    cpu_capacity, worker_count = _audit_batch_parallelism(len(target_items))
    _write_cli_line(
        f"batch audit parallelism cpu={cpu_capacity} workers={worker_count} targets={len(target_items)}"
    )
    with ThreadPoolExecutor(
        max_workers=worker_count, thread_name_prefix="rqg-audit-batch"
    ) as executor:
        completed = list(executor.map(_scan_audit_batch_target, target_items))

    results = [item[0] for item in completed]
    report_lines = [
        "# Repository Quality Guard — Batch Audit",
        "",
        f"- Targets: **{len(results)}**",
        f"- Parallel workers: **{worker_count}** (CPU bounded)",
        "- Isolation: each target is resolved and scanned in an independent worker process",
        "",
        "| Case | Status | Files | Critical | Error | Warning | Info |",
        "|---|---|---:|---:|---:|---:|---:|",
        *(item[1] for item in completed),
    ]
    unverified = sum(
        result["audit"]["status"] != "READY_FOR_VERIFY" for result in results
    )
    totals = {"critical": 0, "error": 0, "warning": 0, "info": 0}
    for result in results:
        for severity, count in result["scan"]["summary"].items():
            totals[severity] += count

    machine_report = {
        "schema": "repository-quality-guard/scan-report-batch-v1",
        "summary": {
            "targets": len(results),
            "ready_for_verify": len(results) - unverified,
            "unverified": unverified,
            "findings": totals,
            "parallelism": {"strategy": "available-cpu-cores", "workers": worker_count},
        },
        "results": results,
    }
    json_path = Path(options.json_output).expanduser().resolve()
    markdown_path = Path(options.report_output).expanduser().resolve()
    json_path.parent.mkdir(parents=True, exist_ok=True)
    markdown_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(
        json.dumps(machine_report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    report_lines.extend(
        [
            "",
            f"- Ready for verify: **{len(results) - unverified}**",
            f"- Unverified: **{unverified}**",
            "",
        ]
    )
    markdown_path.write_text("\n".join(report_lines), encoding="utf-8")
    _write_cli_line(f"batch audit targets={len(results)} unverified={unverified}")
    _write_cli_line(str(json_path))
    _write_cli_line(str(markdown_path))
    return REPORT_GATE_EXIT_CODE if unverified else 0


def _scope_summary(report, validation):
    """Label distinct stages without guessing a missing count."""
    manifest = report.source_manifest

    def paths(key):
        """Count files for a recorded phase without inventing absent coverage.

        Args:
            key: Source manifest field for this phase.

        Returns:
            A file count or an explicit unknown marker.
        """
        return len(manifest[key]) if key in manifest else "未知"

    changed = (
        validation.changed_count if validation.changed_count is not None else "未知"
    )
    return (
        f"Git 变更 {changed} 个文件 · 快照源码 {paths('source_paths')} 个文件 · "
        f"语法候选 {paths('syntax_candidate_paths')} 个文件 · "
        f"生产扫描 {report.files_scanned} 个文件 · 测试扫描 {report.test_files_scanned} 个文件"
    )


def _issue_summary(validation, details=False):
    """Group original issues by validation stage and preserve their original order."""
    start = 0
    for label, end in validation.sections or (("未分类", len(validation.issues)),):
        if end > start:
            group = validation.issues[start:end]
            _write_cli_line(
                f"{label} × {len(group)} · 第 {start + 1}–{end} 项", error=True
            )
            for issue in group if details else group[:1]:
                _write_cli_line(f"- {issue}", error=True)
        start = end
    if not details:
        _write_cli_line(
            f"共 {len(validation.issues)} 个待处理问题，使用 rqg verify --details 展开。",
            error=True,
        )


def _run_audit(options: argparse.Namespace) -> int:
    """生成机器事实与人工语义字段分离的紧凑审计报告。"""
    reuse = options.semantic_cache
    if reuse and (
        options.mode != "ignore-diff" or options.targets_manifest is not None
    ):
        raise ValueError("--semantic-cache 仅用于单目标 audit --mode ignore-diff")
    if options.targets_manifest is not None:
        return _run_audit_batch(options)
    options = _resolve_audit_mode(options)
    target, report, _interface_diff, revision = _scan_for_workflow(options)
    report_path = _resolve_report(target.root, options.report_output)
    existing = (
        report_path.read_text(encoding="utf-8") if report_path.is_file() else None
    )
    text = render_compact_report(
        report,
        revision=revision,
        existing=existing,
        debt_mode=options.debt_mode,
        audit_mode=options.mode,
    )
    if reuse and existing:
        text = reuse_semantic_review(existing, text)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(text, encoding="utf-8")
    validation = validate_compact_report(
        text,
        report,
        revision=revision,
        debt_mode=options.debt_mode,
        audit_mode=options.mode,
    )
    if options.json_output is not None:
        json_path = _resolve_report(target.root, options.json_output)
        machine_report = {
            "schema": "repository-quality-guard/scan-report-v1",
            "target": {
                "root": str(target.root),
                "git_repository": report.git_repository,
                "comparison_target": report.comparison_target,
                "comparison_mode": report.comparison_mode,
            },
            "audit": {
                "mode": options.mode,
                "debt_mode": options.debt_mode,
                "status": "READY_FOR_VERIFY" if not validation.issues else "UNVERIFIED",
                "report_issues": list(validation.issues),
            },
            "scan": report.to_dict(),
        }
        json_path.parent.mkdir(parents=True, exist_ok=True)
        json_path.write_text(
            json.dumps(machine_report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        _write_cli_line(str(json_path))
    counts = dict.fromkeys(("critical", "error", "warning", "info"), 0)
    for finding in report.findings:
        if not finding.code.startswith("QG98"):
            counts[finding.severity] += 1
    sem = semantic_items(report)
    delta_sem = (
        sum(item.delta for item in sem) if report.baseline is not None else "N/A"
    )
    touched_historical = sum(item.touched_historical for item in sem)
    _write_cli_line(
        "audit GENERATED "
        f"profile={report.project_name or 'generic'} "
        f"profile_source={report.profile_source or 'unknown'} "
        f"static={code_status(report)} "
        f"C/E/W/I={counts['critical']}/{counts['error']}/{counts['warning']}/{counts['info']} "
        f"semantic_delta={delta_sem} touched_historical={touched_historical} "
        f"audit_mode={options.mode} debt_mode={options.debt_mode} report_issues={len(validation.issues)}"
    )
    _write_cli_line(str(report_path))
    _write_cli_line(_scope_summary(report, validation))
    if validation.issues:
        _write_cli_line(
            "audit UNVERIFIED：报告仍待语义/测试契约/Reduction/Commit 填写；不得把 audit 当最终通过。",
            error=True,
        )
        _issue_summary(validation)
        return REPORT_GATE_EXIT_CODE
    _write_cli_line(
        "audit READY_FOR_VERIFY：报告结构已完整；仍必须执行 verify 才有最终状态。"
    )
    return 0


def _run_verify(options: argparse.Namespace) -> int:
    """只读重扫源码并验证最新报告、语义账本与 Reduction Pass。"""
    options = _resolve_audit_mode(options)
    target, report, _interface_diff, revision = _scan_for_workflow(options, reuse=False)
    report_path = _resolve_report(target.root, options.report_output)
    if not report_path.is_file():
        _write_cli_line(f"verify REJECT：缺少报告 {report_path}", error=True)
        return 1 if options.mode == "cleanup" else REPORT_GATE_EXIT_CODE
    text = report_path.read_text(encoding="utf-8")
    deferred = frozenset()
    if options.review_deferral is not None:
        if (
            options.mode != "ignore-diff"
            or not target.git_repository
            or options.files
            or Path(options.path).resolve() != target.root.resolve()
        ):
            raise ValueError("延期确认仅适用于 Git 仓库根的全量 ignore-diff Verify")
        deferred = load_review_deferral(options.review_deferral, target.root, text)
    validation = validate_compact_report(
        text,
        report,
        revision=revision,
        debt_mode=options.debt_mode,
        audit_mode=options.mode,
        deferred_semantics=deferred,
    )
    _write_cli_line(_scope_summary(report, validation))
    if validation.issues:
        _write_cli_line("verify REJECT：报告契约未通过", error=True)
        _issue_summary(validation, options.details)
        return 1 if options.mode == "cleanup" else REPORT_GATE_EXIT_CODE
    static_status = code_status(
        report, additions_reviewed=validation.semantic_status == "PASS"
    )
    if options.mode == "cleanup" and (
        any(
            f.severity in {"critical", "error", "warning"}
            and not f.code.startswith(("QG98", "QG99"))
            and f.code not in BASELINE_GATE_EXEMPT_CODES
            for f in report.findings
        )
        or static_status == "REVIEW_REQUIRED"
    ):
        _write_cli_line("verify REJECT：cleanup 未清零普通 C/E/W 或接口审查未闭环。")
        return 1
    if static_status == "REJECT" or validation.semantic_status == "REJECT":
        _write_cli_line(
            f"verify REJECT static={static_status} semantic={validation.semantic_status}"
        )
        return 1
    if validation.semantic_status == "REVIEW_REQUIRED":
        _write_cli_line(
            f"verify REVIEW_REQUIRED：本次人工延期 {len(deferred)} 个低置信度语义项。"
        )
        return REVIEW_REQUIRED_EXIT_CODE
    if static_status == "REVIEW_REQUIRED":
        _write_cli_line(
            "verify REVIEW_REQUIRED：存量兼容性、协议或 Profile 审批约束仍待确认。"
        )
        return REVIEW_REQUIRED_EXIT_CODE
    _write_cli_line("verify ACCEPT")
    return 0


def main(argv: list[str] | None = None) -> int:
    """
    执行五个稳定 Agent-facing 命令。

    Args:
        argv: 可选命令行参数；为 None 时由 argparse 使用进程参数。

    Returns:
        命令退出码；0 表示命令完成，其他值表示门禁或执行错误。
    """
    options = build_parser().parse_args(argv)
    try:
        if options.command == "evidence" or getattr(options, "json", False):
            # 证据查询标准输出仅承载查询结果，完整性诊断走 stderr。
            with redirect_stdout(sys.stderr):
                integrity = legacy_cli.integrity_gate()
        else:
            integrity = legacy_cli.integrity_gate()
        if integrity is not None:
            return integrity
        if options.command != "evidence" or (
            options.graph_stats
            or options.symbol is not None
            or options.file is not None
            or options.api is not None
        ):
            from runtime.install_dependencies import prepare_graph_runtime

            prepare_graph_runtime()
        if options.command == "doc-generate":
            return _run_doc_generate(options)
        if options.command == "evidence":
            from .evidence_lookup import execute_query

            return execute_query(options)
        if options.command == "doc-search":
            return _run_doc_search(options)
        if options.command == "audit":
            return _run_audit(options)
        if options.command == "verify":
            return _run_verify(options)
        raise ValueError(f"未知命令: {options.command}")
    except (OSError, RuntimeError, ValueError) as error:
        _write_cli_line(f"quality-guard 执行失败: {error}", error=True)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
