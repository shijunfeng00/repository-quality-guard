"""Join C# native procedure and call handles to their exact source snapshots."""

from pathlib import Path
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, StatefulTestCase, TestCase

from runtime.src.evidence_lookup import GraphQueryResult, graph_session, query_graph


class CSharpNativeSnapshotCase(TestCase):
    """Preserve raw source hashes in the parse-variant-aware C# inventory."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """Query native semantics through the public flow-state command."""
        return query_graph

    def get_input_data(self):
        """Exercise an active C# conditional branch and same-file dispatch."""
        source = (
            b"#define ACTIVE\n"
            b"class Sample {\n"
            b"#if ACTIVE\n"
            b"    static int Target(int x) { return x; }\n"
            b"#endif\n"
            b"    static int Caller() { return Target(1); }\n"
            b"}\n"
        )
        with TemporaryDirectory(prefix="rqg-native-csharp-snapshot-") as directory:
            root = Path(directory)
            (root / "Sample.cs").write_bytes(source)
            yield (root, "flow-state"), {"file": "Sample.cs"}

    def get_output_data(self):
        """Require the two declarations in the exact C# snapshot."""
        yield (
            {"Target", "Caller"},
            "a6ab5ccc0d2d6056ac6368761a2ca7b6adc00c7447e41e88ee9db42ba13a453e",
        )

    def equals(self, expected, actual):
        """Check that procedure and candidate identities use the raw file SHA-256."""
        expected_names, source_sha256 = expected
        native = actual.coverage["native_semantics"]
        if not (native["outcome"] == "complete"):
            return False
        if not (native["source_sha256"] == source_sha256):
            return False
        procedures = {
            row["identity"]["source"]["declaration_segments"][-1]: row
            for row in native["procedures"]
        }
        if not (expected_names <= procedures.keys()):
            return False
        for name in expected_names:
            identity = procedures[name]["identity"]
            if not (identity["snapshot_match"]):
                return False
            if not (identity["source_sha256"] == source_sha256):
                return False
        target = procedures["Target"]["identity"]
        candidates = [
            candidate
            for call in procedures["Caller"]["calls"]
            for candidate in call["dispatch"].get("candidates", [])
            if candidate["target"]["procedure_wire_id"] == target["procedure_wire_id"]
        ]
        if not (candidates):
            return False
        for candidate in candidates:
            if not (candidate["target"] == target):
                return False
            if not (
                candidate["call_bindings"]["outcome"] != "source_snapshot_mismatch"
            ):
                return False
        return True


class CSharpStaleSessionSnapshotCase(StatefulTestCase):
    """Reject a flow-state retry after its C# file's bytes change."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """由 TestUnit 执行首次查询和源码改变后的第二次查询。"""
        return query_graph

    def get_input_data(self):
        """保留原始 C# 字节和同尺寸编辑，只准备 Session 与源码状态。"""
        with TemporaryDirectory(prefix="rqg-native-csharp-stale-session-") as directory:
            root = Path(directory)
            source = root / "Sample.cs"
            source.write_text(
                "class Sample { static int Read() { return 1; } }\n", encoding="utf-8"
            )
            with graph_session(root):
                yield None, (root, "flow-state"), {"file": source.name}
                source.write_text(
                    "class Sample { static int Read() { return 2; } }\n",
                    encoding="utf-8",
                )
                yield None, (root, "flow-state"), {"file": source.name}

    def get_output_data(self):
        """首次响应成功，然后按原合同拒绝源码快照改变。"""
        yield "initial"
        yield RuntimeError

    def equals(self, expected, actual):
        """保持原快照错误文案，不能用别的 provider 错误代替。"""
        if expected == "initial":
            return isinstance(actual, GraphQueryResult)
        return isinstance(
            actual, RuntimeError
        ) and "source snapshot changed: restart the Graph session" in str(actual)


class CSharpCrossFileReturnSnapshotCase(TestCase):
    """Anchor a native return witness to both files of a C# call."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return query_graph

    def get_input_data(self):
        """Use separate caller and callee files with distinct source hashes."""
        with TemporaryDirectory(
            prefix="rqg-native-csharp-cross-file-return-"
        ) as directory:
            root = Path(directory)
            (root / "Producer.cs").write_bytes(
                b"class Producer { public static int Target(int x) { return x; } }\n"
            )
            (root / "Consumer.cs").write_bytes(
                b"class Consumer { public static int Caller() { return Producer.Target(1); } }\n"
            )
            yield (
                (root, "calls"),
                {
                    "direction": "outgoing",
                    "file": "Consumer.cs",
                    "target_fqn": "Consumer.Caller",
                },
            )

    def get_output_data(self):
        """Expect a closed normal-return witness with two raw SHA-256 digests."""
        yield {
            "caller_path": "Consumer.cs",
            "caller_sha256": "d9d6f8643399e026b79525c34ab5821793f8a1c3de19db8173edb1a6de6abfdb",
            "callee_path": "Producer.cs",
            "callee_sha256": "942cda59efe160baee9b6a8df6c007923fdd69e5dc0b8404aa09c343c1cabd94",
            "port": "normal_return",
            "snapshot_match": True,
            "dispatch_open": False,
        }

    def equals(self, expected, actual):
        """Assert both source identities on the exact projected return witness."""
        witnesses = actual.coverage["return_sources"]
        if not (len(witnesses) == 1):
            return False
        observed = {key: witnesses[0][key] for key in expected}
        if not (observed == expected):
            return False
        return True
