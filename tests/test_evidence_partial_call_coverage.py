"""公开 Evidence 保留 PARTIAL 调用点及其证明来源、入口覆盖。"""

import argparse
import io
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase

from runtime.src.evidence_lookup import add_arguments, execute_query


class SharedPipelinePartialEvidenceCase(TestCase):
    """两个共享入口分别输出调用事实，不把开放清单包装为完整证明。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return execute_query

    def get_input_data(self):
        source = (
            "export function applySend(text: string) { return {text}; }\n"
            "export function chatHttpA(text: string) { return applySend(text); }\n"
            "export function chatHttpB(text: string) { return applySend(text); }\n"
            "export function createArtifactSink() { return (x: string) => x; }\n"
            "export function run() { const sink = createArtifactSink(); return sink('a'); }\n"
            "export function durableRun() { const sink = createArtifactSink(); return sink('b'); }\n"
        )
        with TemporaryDirectory(prefix="rqg-shared-pipeline-evidence-") as directory:
            (Path(directory) / "service.ts").write_text(source, encoding="utf-8")
            for target in ("applySend", "createArtifactSink"):
                parser = argparse.ArgumentParser()
                add_arguments(parser)
                arguments = parser.parse_args([
                    "--repo", directory, "--file", "service.ts", "--symbol", target,
                    "--direction", "callers", "--depth", "1",
                ])
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    yield ((arguments,), {})

    def get_output_data(self):
        yield ("applySend", ("chatHttpA", "chatHttpB"), (2, 3))
        yield ("createArtifactSink", ("run", "durableRun"), (5, 6))

    def equals(self, expected, actual):
        target, callers, lines = expected
        if actual != 0:
            return False
        report = sys.stdout.getvalue()
        call_sites = [line for line in report.splitlines() if "CALL SITE" in line]
        return (
            len(call_sites) == 2
            and all(f"`{caller}` → `{target}`" in report for caller in callers)
            and all(f"`service.ts:{line}`" in report for line in lines)
            and all("proof=proven" in line and "proof_authority=legacy" in line
                    for line in call_sites)
            and "**Graph 状态**：PARTIAL" in report
            and "caller_inventory=unknown" in report
            and "entry_inventory=open" in report
            and "caller_inventory_incomplete_or_unknown" in report
            and "external_and_reflective_entries_not_certified" in report
            and "当前结果不能用于证明未观察到的关系不存在" in report
            and "proof_authority=native" not in report
        )
