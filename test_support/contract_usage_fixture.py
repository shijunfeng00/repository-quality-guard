"""契约证据固定输入与独立比较器；TestUnit 直接执行公开 execute_query。"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

from runtime.src import evidence_lookup


def contract_cases():
    """读取原始、源摘要绑定的公开契约 Oracle。"""
    path = (
        Path(__file__).resolve().parents[1]
        / "tests/cases/contract-usage-boundary-oracles.json"
    )
    return json.loads(path.read_text(encoding="utf-8"))["cases"]


def contract_usage_inputs(case_ids):
    """只准备原始源码、参数及输出捕获上下文，不执行被测函数。"""
    for case in contract_cases():
        if case["case_id"] not in case_ids:
            continue
        with TemporaryDirectory(prefix="rqg-c07-usage-") as directory:
            root = Path(directory)
            for relative, content in case["files"].items():
                path = PurePosixPath(relative)
                if path.is_absolute() or ".." in path.parts:
                    raise ValueError("Contract fixture source path escapes its root")
                destination = root.joinpath(*path.parts)
                destination.parent.mkdir(parents=True, exist_ok=True)
                encoded = content.encode("utf-8")
                if (
                    hashlib.sha256(encoded).hexdigest()
                    != case["source_sha256"][relative]
                ):
                    raise ValueError(
                        "Contract fixture source does not match its fixed SHA256"
                    )
                destination.write_bytes(encoded)
            parser = argparse.ArgumentParser()
            evidence_lookup.add_arguments(parser)
            parsed = parser.parse_args(
                [
                    "--contract-evidence",
                    "--repo",
                    str(root),
                    "--symbol",
                    case["target"]["qualified_name"],
                    "--file",
                    case["target"]["path"],
                ]
            )
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                yield ((parsed,), {})


def contract_usage_outputs(case_ids):
    """保持原固定期望，不从被测查询生成 Oracle。"""
    for case in contract_cases():
        if case["case_id"] in case_ids:
            yield {
                "case_id": case["case_id"],
                "oracle": case["oracle"],
                "source_sha256": case["source_sha256"],
            }


def contract_query_observation(return_code):
    """比较阶段读取正式入口的退出码和捕获输出。"""
    return {
        "return_code": return_code,
        "stdout": sys.stdout.getvalue(),
        "stderr": sys.stderr.getvalue(),
    }


def expected_subset_matches(wanted, observed):
    """递归检查原 Oracle 的每个字段，不放宽值或容许缺失键。"""
    for key, value in wanted.items():
        if key not in observed:
            return False
        if isinstance(value, dict):
            if not isinstance(observed[key], dict) or not expected_subset_matches(
                value, observed[key]
            ):
                return False
        elif observed[key] != value:
            return False
    return True


def usage_boundary_matches(expected, actual):
    """保留原匹配、唯一性、来源和 MAY/UNKNOWN 边界；失败交给 TestUnit。"""
    label = expected["case_id"]
    if actual["return_code"] != 0:
        return False
    result = json.loads(actual["stdout"])
    if (
        result["schema"] != "rqg.graph.contract_evidence.v1"
        or result["provider"] != "bifrost-native"
    ):
        return False
    if not isinstance(result.get("source_snapshot"), dict) or not isinstance(
        result.get("provider_run"), dict
    ):
        return False
    oracle = expected["oracle"]
    source_sha = expected["source_sha256"]
    usage = result["usage_witnesses"]
    for wanted in oracle["usage_witnesses"]:
        matches = [
            item
            for item in usage
            if item.get("producer") == wanted["producer"]
            and item.get("consumer") == wanted["consumer"]
            and item.get("boundary", {}).get("kind") == wanted["boundary"]["kind"]
        ]
        if len(matches) != 1:
            return False
        witness = matches[0]
        if witness["proof"] != "SOURCE_BOUND_MAY" or not expected_subset_matches(
            wanted, witness
        ):
            return False
        boundary = witness["boundary"]
        if boundary["kind"] == "CALL_ARGUMENT_BINDING":
            parameter = boundary["parameter"]
            if parameter["path"] not in source_sha:
                return False
            if parameter["source_sha256"] != source_sha[parameter["path"]] or not (
                parameter["line"] > 0
            ):
                return False
            if not boundary["call_sites"]:
                return False
            for edge in boundary["call_sites"]:
                for anchor_name in ("actual_argument", "call_site", "callee"):
                    anchor = edge[anchor_name]
                    if anchor["path"] not in source_sha:
                        return False
                    if anchor["source_sha256"] != source_sha[anchor["path"]] or not (
                        anchor["range"]["start_line"] > 0
                    ):
                        return False
        elif boundary["kind"] == "FIELD_READ":
            if boundary["path"] not in source_sha:
                return False
            if boundary["source_sha256"] != source_sha[boundary["path"]]:
                return False
            if not (boundary["line"] > 0) or not (boundary["column"] >= 0):
                return False
        else:
            return False
    if result["coverage"]["usage_observation"] not in {
        "SOURCE_BOUND_MAY",
        "CLOSED_FOR_FIXTURE",
    }:
        return False
    if not all(item.get("proof") != "MUST" for item in usage):
        return False
    if not all(
        item.get("execution_certainty") != "MUST"
        for item in result["effects"] + result["witnesses"]
    ):
        return False
    if label == "C07-17" and (result["effects"] != [] or result["witnesses"] != []):
        return False
    return result["coverage"]["container_semantics"] in {
        "UNSUPPORTED_OR_OPEN",
        "not_evaluated",
    }
