"""调用点显式实参与字面量值域的公开 Evidence 合同。"""

import argparse
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase
from runtime.src.evidence_lookup import add_arguments, execute_query


class ArgumentValueDomainCase(TestCase):
    """真实 RAG、Agent 与直接字面量/动态实参区分；不推断全部调用。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return execute_query

    def get_input_data(self):
        fixtures = (
            Path(__file__).resolve().parents[1]
            / "test_support/fixtures/default_contract"
        )
        inputs = (
            ((fixtures / "rag.py.txt").read_text(), "update_task"),
            ((fixtures / "agent.py.txt").read_text(), "emit_debug"),
            (
                "def run(provider, value):\n    def local(call=None):\n        return call\n    local(None)\n    local('x')\n    local(value)\n    local(provider())\n    local()\n",
                "local",
            ),
        )
        for source, symbol in inputs:
            with TemporaryDirectory(prefix="rqg-arg-domain-") as directory:
                (Path(directory) / "sample.py").write_text(source, encoding="utf-8")
                parser = argparse.ArgumentParser()
                add_arguments(parser)
                arguments = parser.parse_args(
                    [
                        "--repo",
                        directory,
                        "--file",
                        "sample.py",
                        "--symbol",
                        symbol,
                        "--contract-evidence",
                    ]
                )
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    yield ((arguments,), {})

    def get_output_data(self):
        yield "status", ("NON_NONE",) * 6
        yield "call", ("UNKNOWN",) * 5
        yield "call", ("NONE", "NON_NONE", "UNKNOWN", "UNKNOWN", "DEFAULT")

    def equals(self, expected, actual):
        if actual != 0:
            return False
        result = json.loads(sys.stdout.getvalue())
        document = result.get("source_parameter_contract", result)
        name, domains = expected
        observed = tuple(
            row["actuals"][0]["value_domain"] if row["actuals"] else "DEFAULT"
            for call in document["calls"]
            for row in call["binding"]["parameters"]
            if row["parameter"] == name
        )
        return (
            observed == domains
            and document["closure"]["runtime_dispatch"] == "OPEN_WORLD"
        )
