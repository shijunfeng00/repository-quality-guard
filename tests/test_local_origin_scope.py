"""生产查询入口应区分局部同值证据与跨过程不返回证明。"""

from pathlib import Path
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase
from runtime.src.evidence_lookup import query_graph


class LocalOriginScopeCase(TestCase):
    """常量复制保持，重绑撤销，只有完整查询可移除不返回分支。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return query_graph

    def get_input_data(self):
        source = (
            "def stop():\n    raise ValueError()\n"
            "def stable():\n    a = 1\n    b = a\n    return b\n"
            "def changed(x):\n    a = 1\n    a = x\n    return a\n"
            "def choose(x):\n    a = 1\n    if x:\n        a = None\n"
            "        stop()\n    return a\n"
        )
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "sample.py").write_text(source, encoding="utf-8")
            for local in (True, False):
                yield (root, "flow-state"), {
                    "file": "sample.py",
                    "language": "python",
                    "local_origins": local,
                }

    def get_output_data(self):
        yield "flow-state:local-origins:file:sample.py:language:python", [(5, 4), (6, 4)]
        yield "flow-state:file:sample.py:language:python", [(5, 4), (6, 4), (16, 12)]

    def equals(self, expected, actual):
        scope, reads = expected
        observed = sorted(
            (row["source_range"]["start_line"], row["origin"]["source_range"]["start_line"])
            for procedure in actual.records
            for row in procedure["scalar_value_origins"]
        )
        return (
            not actual.query_failed
            and actual.provider_run["query_scope"] == scope
            and observed == reads
        )
