"""原生对象方法所属修复不能把函数值字段或类型签名变成执行过程。"""

from pathlib import Path
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase

from runtime.src.evidence_lookup import query_graph
from test_support.object_method_initializers_fixture import DEFINITIONS


class NonBodyCallOwnerCase(TestCase):
    """静态属性值和无函数体签名均不产生函数体调用记录。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return query_graph

    def get_input_data(self):
        cases = (
            (DEFINITIONS + "export const host = { callback: createArtifactSink };\n", "host.callback"),
            ("export interface Contract { callback(): number; }\n", "Contract.callback"),
        )
        for source, target in cases:
            with TemporaryDirectory(prefix="rqg-nonbody-call-owner-") as directory:
                root = Path(directory)
                (root / "service.ts").write_text(source, encoding="utf-8")
                yield (root, "calls"), {"direction": "outgoing", "target_fqn": target}

    def get_output_data(self):
        yield 0
        yield 0

    def equals(self, expected, actual):
        return (
            len(actual.records) == expected
            and actual.status != "ERROR"
            and all(row["entry_inventory"] == "open" for row in actual.coverage["entry_coverage"])
        )
