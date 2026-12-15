"""Public contract-evidence: qualified annotations use exact schema identity."""

import argparse
import io
import json
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from rqgtest import CaseConfig, TestCase

from runtime.src.evidence_lookup import add_arguments, execute_query


class QualifiedSchemaContractCase(TestCase):
    """A same-name schema, parameter rebinding, or rebound alias is not a witness."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return execute_query

    def get_input_data(self):
        for target, rebound in (
            ("consume", False),
            ("replace", False),
            ("consume", True),
        ):
            with tempfile.TemporaryDirectory(
                prefix="rqg-qualified-contract-"
            ) as directory:
                root = Path(directory)
                (root / "schema.py").write_text(
                    "from typing import TypedDict\nclass Payload(TypedDict):\n    id: int\n",
                    encoding="utf-8",
                )
                (root / "other.py").write_text(
                    "from typing import TypedDict\nclass Payload(TypedDict, total=False):\n    id: int\n",
                    encoding="utf-8",
                )
                (root / "consumer.py").write_text(
                    "import schema as contracts\nimport other\n"
                    + ("contracts = other\n" if rebound else "")
                    + "\ndef produce() -> contracts.Payload:\n    return {'id': 1}\n"
                    "\ndef other_producer() -> other.Payload:\n    return {}\n"
                    "\ndef consume(data: contracts.Payload):\n"
                    "    if 'id' in data:\n        return data['id']\n    return 0\n"
                    "\ndef replace(data: contracts.Payload):\n"
                    "    data = {'id': 2}\n    return data['id']\n"
                    "\ndef dispatch():\n    consume(produce())\n"
                    "    consume(other_producer())\n    replace(produce())\n",
                    encoding="utf-8",
                )
                parser = argparse.ArgumentParser()
                add_arguments(parser)
                parsed = parser.parse_args(
                    [
                        "--contract-evidence",
                        "--repo",
                        directory,
                        "--symbol",
                        "consumer." + target,
                        "--file",
                        "consumer.py",
                    ]
                )
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    yield ((parsed,), {})

    def get_output_data(self):
        yield (
            1,
            {
                ("consumer.produce", "CALL_ARGUMENT_BINDING"),
                ("consumer.produce", "FIELD_READ"),
            },
        )
        yield (1, {("consumer.produce", "CALL_ARGUMENT_BINDING")})
        yield (0, set())

    def equals(self, expected, actual):
        if actual != 0:
            return False
        result = json.loads(sys.stdout.getvalue())
        fields, expected_usage = expected
        contracts = result["validated_contracts"]
        usage = {
            (row["producer"], row["boundary"]["kind"])
            for row in result["usage_witnesses"]
            if row["boundary"]["kind"] in {"CALL_ARGUMENT_BINDING", "FIELD_READ"}
        }
        return (
            result["provider"] == "bifrost-native"
            and contracts["schema_fields"] == fields
            and contracts["consumer_bindings"] == fields
            and usage == expected_usage
            and all(
                row["proof"] == "SOURCE_BOUND_MAY" for row in result["usage_witnesses"]
            )
            and result["coverage"]["usage_closure"]["whole_program_unused"]
            == "NOT_PROVEN"
        )
