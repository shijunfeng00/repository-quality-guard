"""Public contract-evidence for native-certified schema aliases across package roots."""

import argparse
import io
import json
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from rqgtest import CaseConfig, TestCase

from runtime.src.evidence_lookup import add_arguments, execute_query


class NativeAliasContractCase(TestCase):
    """Both producer and consumer must use the actual imported schema identity."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return execute_query

    def get_input_data(self):
        for import_line in (
            "from .schema import Payload as Record",
            "from .other import Payload as Record",
        ):
            with tempfile.TemporaryDirectory(prefix="rqg-alias-contract-") as directory:
                package = Path(directory) / "service" / "pkg"
                package.mkdir(parents=True)
                (package / "__init__.py").write_text("", encoding="utf-8")
                (package / "schema.py").write_text(
                    "from typing import TypedDict\nclass Payload(TypedDict):\n    id: int\n",
                    encoding="utf-8",
                )
                (package / "other.py").write_text(
                    "from typing import TypedDict\nclass Payload(TypedDict):\n    label: str\n",
                    encoding="utf-8",
                )
                (package / "consumer.py").write_text(
                    import_line + "\n\ndef produce() -> Record:\n    return "
                    + ("{'id': 1}" if ".schema " in import_line else "{'label': 'ok'}") + "\n"
                    "\ndef consume(data: Record):\n    return data['id']\n"
                    "\ndef dispatch():\n    return consume(produce())\n",
                    encoding="utf-8",
                )
                parser = argparse.ArgumentParser()
                add_arguments(parser)
                args = parser.parse_args([
                    "--contract-evidence", "--repo", directory,
                    "--symbol", "pkg.consumer.consume", "--file", "service/pkg/consumer.py",
                ])
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    yield ((args,), {})

    def get_output_data(self):
        yield 1
        yield 0

    def equals(self, expected, actual):
        if actual != 0:
            return False
        result = json.loads(sys.stdout.getvalue())
        contracts = result["validated_contracts"]
        usage = {
            row["boundary"]["kind"] for row in result["usage_witnesses"]
            if row["producer"] == "pkg.consumer.produce"
        }
        return (
            result["provider"] == "bifrost-native"
            and contracts["schema_fields"] == 1
            and contracts["consumer_bindings"] == 1
            and contracts["consumers"] == expected
            and {"CALL_ARGUMENT_BINDING", "FIELD_READ"} <= usage
            and all(row["proof"] == "SOURCE_BOUND_MAY" for row in result["usage_witnesses"])
        )
