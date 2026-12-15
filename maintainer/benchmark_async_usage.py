"""先比较完整 FlowState 与单次异步查询的事实/OPEN，再记录同源请求耗时。

冻结的十个文件没有 async def，只衡量无关文件的查询开销；它们不能替代
真实 Task 正反例。两种职责各开一个 Session，各自测首轮与本进程复跑暖轮，
不清 OS 或持久缓存；首轮仅指新进程，不能宣称物理冷启动或发布验收。
必须使用当前源码编译的 CLI。
"""

from __future__ import annotations

import argparse
import ast
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter

from runtime.src.config import get_graph_cli_executable
from runtime.src.evidence_lookup import graph_session, query_graph


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "test_support/fixtures/task_candidate_performance"


def load_workload() -> dict:
    """核验原十文件的全部冻结字节，不修改历史输入或其 manifest。"""
    manifest = json.loads((FIXTURES / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("schema") != "rqg.task_candidate_performance.v1":
        raise ValueError("Unsupported performance input manifest")
    seen = set()
    total = 0
    for entry in manifest["files"]:
        source = Path(entry["source_path"])
        fixture = Path(entry["fixture_path"])
        if (
            source.is_absolute()
            or fixture.is_absolute()
            or ".." in source.parts
            or ".." in fixture.parts
            or source.as_posix() in seen
            or source.suffix != ".py"
            or fixture.suffix != ".txt"
        ):
            raise ValueError("Invalid or duplicate performance input path")
        data = (FIXTURES / fixture).read_bytes()
        if (
            hashlib.sha256(data).hexdigest() != entry["sha256"]
            or len(data) != entry["bytes"]
        ):
            raise ValueError(f"Frozen input identity mismatch: {source}")
        seen.add(source.as_posix())
        total += len(data)
    if len(seen) != 10 or total != manifest["source_bytes"] or total != 237850:
        raise ValueError("Expected the exact ten-file, 237850-byte workload")
    return manifest


def restore_workload(repository: Path, manifest: dict) -> None:
    """按原源码位置恢复同一临时 Git 仓库，供两个查询职责比较。"""
    for entry in manifest["files"]:
        target = repository / entry["source_path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((FIXTURES / entry["fixture_path"]).read_bytes())
    subprocess.run(
        ["git", "init", "-q", str(repository)],
        check=True,
        capture_output=True,
        text=True,
        env={
            key: value
            for key, value in os.environ.items()
            if not key.startswith("GIT_")
        },
    )


def _canonical(value: object) -> str:
    """仅排序传输对象的键，不改变事实、数组次序或证明内容。"""
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _comparable_evidence(native: dict) -> tuple[list[dict], set[str]]:
    """保留消费者所需的全部事实及开放账本；不推导目标或 Task 证明。"""
    procedures = native.get("procedures")
    if not isinstance(procedures, list):
        raise RuntimeError("Native procedure projection missing")
    facts = []
    open_rows = set()
    if native.get("outcome") != "complete":
        open_rows.add(_canonical({"scope": "native", "outcome": native.get("outcome")}))
    for row in native.get("open_calls", []):
        if row.get("outcome") in {"error", "cancelled", "exceeded_budget"}:
            raise RuntimeError("Native async dispatch scan did not finish")
        open_rows.add(_canonical({"scope": "native_open_call", "record": row}))
    for procedure in procedures:
        identity = procedure["identity"]
        wire_id = identity["procedure_wire_id"]
        calls = []
        for call in procedure["calls"]:
            dispatch = call.get("dispatch", {})
            if dispatch.get("outcome") in {"error", "cancelled", "exceeded_budget"}:
                raise RuntimeError(f"Native dispatch did not finish: {wire_id}")
            candidates = []
            for candidate in dispatch.get("candidates", []):
                # 普通 callee 的完整返回 binding 不属于异步消费合同；构造
                # 必需的输入绑定由 Task owner 通过 receipts/open_reasons保留。
                candidates.append(
                    {
                        key: candidate.get(key)
                        for key in (
                            "target",
                            "proof",
                            "completeness",
                        )
                    }
                )
            selected_dispatch = {
                key: dispatch.get(key)
                for key in (
                    "outcome",
                    "coverage",
                    "boundaries",
                )
            }
            selected_dispatch["candidates"] = candidates
            if (
                dispatch.get("outcome") != "complete"
                or dispatch.get("coverage") != "exhaustive"
                or dispatch.get("boundaries")
            ):
                open_rows.add(
                    _canonical(
                        {
                            "scope": "dispatch",
                            "procedure": wire_id,
                            "call_site_id": call["call_site_id"],
                            **selected_dispatch,
                        }
                    )
                )
            calls.append(
                {
                    **{
                        key: call.get(key)
                        for key in (
                            "call_site_id",
                            "source",
                            "normal_results",
                            "arguments",
                        )
                    },
                    "dispatch": selected_dispatch,
                }
            )
        inventory = procedure["deferred_task_activations"]
        for reason in inventory["open_reasons"]:
            if reason == "QueryStopped":
                raise RuntimeError(f"Native Task inventory stopped: {wire_id}")
            open_rows.add(
                _canonical({"scope": "task", "procedure": wire_id, "reason": reason})
            )
        facts.append(
            {
                **{
                    key: procedure[key]
                    for key in (
                        "identity",
                        "kind",
                        "lexical_parent_id",
                        "properties",
                        "source_range_holes",
                        "captures",
                        "deferred_async_result_uses",
                    )
                },
                "calls": calls,
                "deferred_task_activations": {
                    key: inventory[key] for key in ("scope", "receipts")
                },
            }
        )
    return sorted(
        facts, key=lambda row: row["identity"]["procedure_wire_id"]
    ), open_rows


def sample_requests(repository: Path, manifest: dict, report: dict) -> None:
    """两种职责各用新 Session，事实不同或 OPEN 丢失时拒绝性能结论。"""
    context = None

    def query(entry: dict, operation: str, round_name: str):
        """记录真实响应的来源、状态和耗时，不降级、不重试、不伪造 PASS。"""
        nonlocal context
        record = {
            "round": round_name,
            "operation": operation,
            "path": entry["source_path"],
            "semantic_acceptance": "NOT_EVALUATED",
            "snapshot_sha256": None,
            "semantic_model_sha256": None,
        }
        report["requests"].append(record)
        started = perf_counter()
        try:
            result = query_graph(
                repository,
                operation,
                file=entry["source_path"],
                language="python",
                timeout_seconds=report["timeout_seconds"],
            )
            native = result.coverage.get("native_semantics")
            termination = result.provider_run.get("termination")
            record.update(
                {
                    "graph_status": result.status,
                    "snapshot_sha256": result.snapshot.get("sha256"),
                    "semantic_model_sha256": result.provider_run.get(
                        "semantic_model_sha256"
                    ),
                    "termination": termination,
                    "diagnostics": result.diagnostics,
                }
            )
            if not isinstance(native, dict):
                raise RuntimeError("Missing native_semantics projection")
            record.update(
                {
                    "outcome": native.get("outcome"),
                    "source_sha256": native.get("source_sha256"),
                    "query_stopped": native.get("query_stopped"),
                    "open_calls": native.get("open_calls"),
                    "flow_analysis": native.get("flow_analysis"),
                    "provider_panics": result.coverage.get("provider_panics"),
                }
            )
            stop = termination.get("status") if isinstance(termination, dict) else None
            if (
                result.status == "ERROR"
                or native.get("query_stopped") is True
                or result.coverage.get("provider_panics")
                or stop in {"failed", "cancelled", "budget_exhausted"}
                or native.get("outcome")
                in {
                    "error",
                    "source_snapshot_mismatch",
                    "site_budget_exceeded",
                    "cancelled",
                    "exceeded_budget",
                }
            ):
                raise RuntimeError(
                    f"Native query did not finish: {stop or native.get('outcome')}"
                )
            if native.get("source_sha256") != entry["sha256"]:
                raise RuntimeError("Native source SHA differs from frozen input")
            current = (record["snapshot_sha256"], record["semantic_model_sha256"])
            if not isinstance(current[0], str) or not current[0]:
                raise RuntimeError("Native snapshot identity missing")
            if context is not None and current != context:
                raise RuntimeError(
                    "SourceSnapshot/model changed between queries or passes"
                )
            context = current
            if operation == "async-usage":
                if (
                    native.get("projection") != "async_usage"
                    or native.get("coverage_scope") != "selected_file_async_usage"
                ):
                    raise RuntimeError(
                        "Current-source complete async-usage projection required"
                    )
            facts, open_rows = _comparable_evidence(native)
            record["facts_sha256"] = hashlib.sha256(
                _canonical(facts).encode()
            ).hexdigest()
            record["open_rows"] = [json.loads(row) for row in sorted(open_rows)]
            record["procedure_count"] = len(facts)
            return facts, open_rows
        except Exception as error:
            record["exception"] = {"type": type(error).__name__, "message": str(error)}
            raise
        finally:
            record["seconds"] = round(perf_counter() - started, 6)

    references = {}
    for operation in ("flow-state", "async-usage"):
        with graph_session(repository, timeout_seconds=report["timeout_seconds"]):
            for round_name in ("first", "warm"):
                round_report = {
                    "operation": operation,
                    "round": round_name,
                    "completed": False,
                }
                report["rounds"].append(round_report)
                started = perf_counter()
                try:
                    for entry in manifest["files"]:
                        evidence = query(entry, operation, round_name)
                        key = round_name, entry["source_path"]
                        if operation == "flow-state":
                            references[key] = evidence
                            continue
                        reference_facts, reference_open = references[key]
                        actual_facts, actual_open = evidence
                        comparison = {
                            "round": round_name,
                            "path": entry["source_path"],
                            "separate_sessions": True,
                            "facts_equal": reference_facts == actual_facts,
                            "missing_open_rows": [
                                json.loads(row)
                                for row in sorted(reference_open - actual_open)
                            ],
                            "additional_open_rows": [
                                json.loads(row)
                                for row in sorted(actual_open - reference_open)
                            ],
                        }
                        report["comparisons"].append(comparison)
                        if (
                            not comparison["facts_equal"]
                            or comparison["missing_open_rows"]
                        ):
                            comparison["reference_facts"] = reference_facts
                            comparison["actual_facts"] = actual_facts
                            raise RuntimeError(
                                "Async facts differ or baseline OPEN evidence was lost; no speed conclusion"
                            )
                    round_report["completed"] = True
                finally:
                    round_report["seconds"] = round(perf_counter() - started, 6)


def main() -> int:
    """失败时也保存测量；只有完整性对照通过才允许解读这批负样本耗时。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, required=True, help="JSON measurement report"
    )
    parser.add_argument(
        "--timeout-seconds",
        type=float,
        default=10,
        help="Per-request response timeout; production default is 10 seconds",
    )
    options = parser.parse_args()
    if options.timeout_seconds <= 0:
        parser.error("--timeout-seconds must be positive")
    report = {
        "schema": "rqg.async_usage_performance_sample.v1",
        "purpose": "Performance sampling only; not functional acceptance or a release gate",
        "semantic_acceptance": "NOT_EVALUATED",
        "pass_definition": "Each operation has its own new Session: first process pass, then warm repeat; same source root and model; OS/persistent caches are not flushed and full flow runs first",
        "failure_policy": "Stop at first query error or fact/OPEN mismatch; no retry, fallback, or speed conclusion",
        "workload_role": "Ten files with no async definitions: unrelated-file overhead only; real Task positive/negative cases remain separate",
        "comparison_scope": "Procedure metadata, call identities/dispatch, construction/delivery uses, Task receipts and Task OPEN; unrelated full-flow callee binding/CFG diagnostics are outside this async contract",
        "full_source_snapshot_checks": True,
        "timeout_seconds": options.timeout_seconds,
        "requests": [],
        "rounds": [],
        "comparisons": [],
        "sampling_status": "INCOMPLETE",
    }
    started = perf_counter()
    exit_code = 0
    try:
        manifest = load_workload()
        report["workload"] = manifest
        report["async_definitions"] = sum(
            isinstance(node, ast.AsyncFunctionDef)
            for entry in manifest["files"]
            for node in ast.walk(
                ast.parse((FIXTURES / entry["fixture_path"]).read_bytes())
            )
        )
        if report["async_definitions"]:
            raise ValueError(
                "The frozen unrelated-file workload unexpectedly contains async definitions"
            )
        executable = get_graph_cli_executable()
        resolved = shutil.which(executable)
        report["cli"] = {
            "configured": executable,
            "resolved": resolved,
            "sha256": hashlib.sha256(Path(resolved).read_bytes()).hexdigest()
            if resolved
            else None,
        }
        with TemporaryDirectory(prefix="rqg-async-usage-performance-") as directory:
            repository = Path(directory)
            restore_workload(repository, manifest)
            sample_requests(repository, manifest, report)
        report["sampling_status"] = "FACTS_MATCHED_AND_MEASUREMENTS_COLLECTED"
    except (Exception, KeyboardInterrupt) as error:
        report["exception"] = {"type": type(error).__name__, "message": str(error)}
        exit_code = 1
    finally:
        report["elapsed_seconds"] = round(perf_counter() - started, 6)
        report["request_counts"] = dict(
            Counter(row["operation"] for row in report["requests"])
        )
        report["total_requests"] = len(report["requests"])
        report["native_status_counts"] = dict(
            Counter(
                row["graph_status"]
                for row in report["requests"]
                if "graph_status" in row
            )
        )
        options.output.parent.mkdir(parents=True, exist_ok=True)
        options.output.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    print(
        f"{report['sampling_status']}: {options.output}; semantic acceptance NOT_EVALUATED"
    )
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
