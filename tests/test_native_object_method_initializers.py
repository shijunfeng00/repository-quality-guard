"""对象方法的所属调用与解构 initializer 必须保留原生调用事实。"""

from pathlib import Path
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase

from runtime.src.evidence_lookup import query_graph


from test_support.object_method_initializers_fixture import DEFINITIONS, OBJECT_BODY


class ObjectMethodCallOwnerCase(TestCase):
    """对象方法有精确源码所有者，参数遮蔽不能产生对全局函数的调用边。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return query_graph

    def get_input_data(self):
        for extension in ("ts", "js"):
            for direction, shadow in (
                ("incoming", False),
                ("outgoing", False),
                ("incoming", True),
            ):
                body = (
                    OBJECT_BODY.replace("loadAgent()", "loadAgent(createArtifactSink)")
                    if shadow
                    else OBJECT_BODY
                )
                source = DEFINITIONS + "export const host = {\n" + body + "};\n"
                with TemporaryDirectory(prefix="rqg-object-call-owner-") as directory:
                    root = Path(directory)
                    (root / f"service.{extension}").write_text(source, encoding="utf-8")
                    owner = (
                        "service.js.host.loadAgent"
                        if extension == "js"
                        else "host.loadAgent"
                    )
                    target = owner if direction == "outgoing" else "createArtifactSink"
                    yield (
                        (root, "calls"),
                        {"direction": direction, "target_fqn": target},
                    )

    def get_output_data(self):
        for owner in ("host.loadAgent", "service.js.host.loadAgent"):
            yield ("incoming", 1, owner)
            yield ("outgoing", 1, owner)
            yield ("incoming", 0, owner)

    def equals(self, expected, actual):
        direction, count, owner = expected
        sites = [
            row
            for row in actual.records
            if row["callee"]["qualified_name"] == "createArtifactSink"
        ]
        return (
            len(sites) == count
            and all(
                row["caller"]["qualified_name"] == owner
                and row["call_range"]["start_line"] == 5
                and row["proof"] == "proven"
                and row["proof_authority"] == "legacy"
                for row in sites
            )
            and (
                direction != "outgoing"
                or actual.coverage["query"]["scanned_files"] == 1
            )
            and all(
                row["entry_inventory"] == "open"
                for row in actual.coverage["entry_coverage"]
            )
        )


class DestructuringInitializerCallsCase(TestCase):
    """只复用 initializer 的已有降低，解构绑定及其隐式执行保持开放。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return query_graph

    def get_input_data(self):
        for extension in ("ts", "js"):
            for pattern in ("{ runtime }", "[ runtime ]"):
                source = (
                    DEFINITIONS
                    + "export const host = {\n"
                    + OBJECT_BODY.replace("{ runtime }", pattern)
                    + "};\n"
                )
                with TemporaryDirectory(
                    prefix="rqg-destructuring-initializer-"
                ) as directory:
                    root = Path(directory)
                    (root / f"service.{extension}").write_text(source, encoding="utf-8")
                    yield (root, "flow-state"), {"file": f"service.{extension}"}

    def get_output_data(self):
        for _ in ("ts", "js"):
            for pattern in ("{ runtime }", "[ runtime ]"):
                yield (
                    DEFINITIONS
                    + "export const host = {\n"
                    + OBJECT_BODY.replace("{ runtime }", pattern)
                    + "};\n"
                ).encode()

    def equals(self, expected, actual):
        procedures = [
            row
            for row in actual.coverage["native_semantics"]["procedures"]
            if row["identity"]["source"]["source_range"]["start_line"] == 4
        ]
        if len(procedures) != 1:
            return False
        procedure = procedures[0]
        expressions = []
        for call in procedure["calls"]:
            span = call["source"]["source_range"]
            expressions.append(expected[span["start_byte"] : span["end_byte"]].decode())
        return (
            "createArtifactSink()" in expressions
            and "loadAgentRuntime({ onArtifact: createArtifactSink() })" in expressions
            and any(
                gap["kind"] == "unsupported" and "destructuring" in gap["detail"]
                for gap in procedure["gaps"]
            )
            and procedure["identity"]["snapshot_match"] is True
        )
