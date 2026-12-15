"""为公开 QG033 审计准备固定源码和真实 JSONL 失败对端。"""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from runtime.src.audit_target import build_parser


_LITERAL_SOURCE = """def from_list(value):
    pending = []
    return bool(pending)

def from_dict(value):
    pending = {}
    return bool(pending)

def from_set(value):
    pending = {1}
    return bool(pending)

def from_tuple(value):
    pending = (1,)
    return bool(pending)
"""

_ALIAS_SOURCES = {
    "a.py": ("def normalize(value=True):\n    alias = value\n    return bool(alias)\n"),
    "b.py": (
        "def normalize(value=True):\n"
        "    alias = []\n"
        "    def nested(unused=(alias := value)):\n"
        "        return unused\n"
        "    return bool(alias)\n"
    ),
}

_BLOCKED_VALUE_SOURCE = """def from_call(value):
    first = value()
    second = first
    choice = second if value else first
    result = choice or second
    return bool(result)

def from_attribute(value):
    first = value.field
    second = first
    choice = second if value else first
    result = choice and second
    return bool(result)

def from_subscript(value):
    first = value[0]
    second = first
    choice = second if value else first
    result = choice or second
    return bool(result)
"""

_TRANSPARENT_FORMAL_SOURCE = """def from_name(value):
    first = value
    second = first
    return bool(second)

def from_choice(value, flag):
    first = value
    second = first if flag else first
    return bool(second)

def from_truth(value, fallback):
    first = value
    second = first or fallback
    return bool(second)
"""

_GRAPH_PEER = r"""
import json
from pathlib import Path
import sys

control = json.loads(Path(__file__).with_suffix(".json").read_text(encoding="utf-8"))
trace = Path(__file__).with_name("graph-requests.jsonl")
for line in sys.stdin:
    request = json.loads(line)
    with trace.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(request) + "\n")
    if control["mode"] == "retired" and request["argv"][0] == "flow-state":
        sys.exit(0)
    response = {"schema": "rqg.graph.session.v1", "id": request["id"]}
    key = " ".join(request["argv"])
    if key in control["responses"]:
        response["result"] = control["responses"][key]
    else:
        response["error"] = "固定输入没有该原生查询：" + key
    print(json.dumps(response), flush=True)
"""


@contextmanager
def boolean_flow_audit_input(mode: str):
    """只制备源码与传输输入，让正式扫描决定需求及失败可见性。

    Args:
        mode: 按确定阻断、形参透明来源、查询失败或会话退出选择固定输入。

    Yields:
        公开 scan_target 的 ignore-diff 参数；对端和请求日志均在审计目录外。
    """
    with TemporaryDirectory(prefix="rqg-boolean-flow-scope-") as directory:
        temporary = Path(directory)
        root = temporary / "project"
        root.mkdir()
        sources = {
            "literals": {"sample.py": _LITERAL_SOURCE},
            "blocked_values": {"sample.py": _BLOCKED_VALUE_SOURCE},
            "transparent_formal": {"sample.py": _TRANSPARENT_FORMAL_SOURCE},
        }.get(mode, _ALIAS_SOURCES)
        responses = {}
        for name, source in sources.items():
            (root / name).write_text(source, encoding="utf-8")
            if mode in {"failed", "retired", "transparent_formal"}:
                responses[f"flow-state --language python --file {name}"] = {
                    "schema": "rqg.graph.flow_state.v1",
                    "status": "failed",
                    "source_snapshot": {"sha256": "e" * 64},
                    "provider_run": {
                        "sha256": "f" * 64,
                        "query_scope": f"flow-state:file:{name}:language:python",
                        "termination": {"status": "failed"},
                    },
                    "procedures": [],
                    "native_semantics": {
                        "source_sha256": hashlib.sha256(source.encode()).hexdigest(),
                        "outcome": "error",
                        "procedures": [],
                    },
                    "omissions": [],
                    "diagnostics": [],
                }
                if name == "b.py":
                    response = responses[f"flow-state --language python --file {name}"]
                    response["status"] = "partial"
                    response["provider_run"]["termination"]["status"] = "partial"
                    response["native_semantics"] = {
                        "source_sha256": hashlib.sha256(source.encode()).hexdigest(),
                        "outcome": "query_stopped",
                        "query_stopped": True,
                    }
        peer = temporary / "graph-peer.py"
        peer.write_text(f"#!{sys.executable}\n{_GRAPH_PEER}", encoding="utf-8")
        peer.chmod(0o755)
        peer.with_suffix(".json").write_text(
            json.dumps({"mode": mode, "responses": responses}), encoding="utf-8"
        )
        (temporary / "graph-requests.jsonl").write_text("", encoding="utf-8")
        arguments = build_parser().parse_args([str(root), "--mode", "ignore-diff"])
        previous = os.environ.get("RQG_GRAPH_CLI")
        os.environ["RQG_GRAPH_CLI"] = str(peer)
        try:
            yield arguments
        finally:
            if previous is None:
                os.environ.pop("RQG_GRAPH_CLI", None)
            else:
                os.environ["RQG_GRAPH_CLI"] = previous
