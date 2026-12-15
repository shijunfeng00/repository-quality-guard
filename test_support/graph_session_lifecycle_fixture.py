"""会话传输故障输入：独立 JSONL 子进程，按请求次序注入延迟或可恢复错误。"""

from __future__ import annotations

import json
import os
import sys
import time

from runtime.src.evidence_lookup import graph_session
from test_support.native_schema_support import audit_workspace, audit_workspace_root


def graph_session_lifecycle_inputs(mode):
    """准备真实子进程与公开 Session 上下文；受测 query_graph 仅由 TestUnit 调用。"""
    with audit_workspace() as root:
        control = root / "mode.txt"
        control.write_text(mode, encoding="utf-8")
        fake = root / "graph-session-fixture"
        fake.write_text(
            f"#!{sys.executable}\n"
            "import json, os, pathlib, sys, time\n"
            f"root = pathlib.Path({str(root)!r})\n"
            "mode = (root / 'mode.txt').read_text()\n"
            "pid = os.getpid()\n"
            "def record(value):\n"
            " with (root / 'events.jsonl').open('a') as stream:\n"
            "  stream.write(json.dumps(dict(value, pid=pid)) + '\\n')\n"
            "record({'event':'start'})\n"
            "for ordinal, line in enumerate(sys.stdin):\n"
            " request = json.loads(line)\n"
            " record({'event':'request','id':request['id'],'argv':request['argv']})\n"
            " if mode == 'timeout' and ordinal == 1: time.sleep(5)\n"
            " result = {'schema':'rqg.graph.imports.v1','status':'partial',"
            "'source_snapshot':{'sha256':'snapshot'},'provider_run':{'sha256':'provider'},"
            "'imports':[],'files':[],'workspace':{}}\n"
            " response = {'schema':'rqg.graph.session.v1','id':request['id']}\n"
            " response.update({'error':'unsupported'} if mode == 'recoverable' and ordinal == 0 else {'result':result})\n"
            " print(json.dumps(response), flush=True)\n"
            "record({'event':'eof'})\n",
            encoding="utf-8",
        )
        fake.chmod(0o755)
        previous = os.environ.get("RQG_GRAPH_CLI")
        os.environ["RQG_GRAPH_CLI"] = str(fake)
        started = time.monotonic()
        try:
            with graph_session(root, timeout_seconds=0.15 if mode == "timeout" else 1):
                yield None, (root, "imports"), {}
                yield None, (root, "imports"), {}
                if mode == "timeout":
                    yield None, (root, "imports"), {}
            (root / "closed.json").write_text(
                json.dumps({"elapsed": time.monotonic() - started}), encoding="utf-8"
            )
            control.write_text("healthy", encoding="utf-8")
            with graph_session(root, timeout_seconds=1):
                yield None, (root, "imports"), {}
        finally:
            if previous is None:
                os.environ.pop("RQG_GRAPH_CLI", None)
            else:
                os.environ["RQG_GRAPH_CLI"] = previous


def session_process_retired(mode):
    """从外部进程日志与 OS 存活状态核对资源回收，不读取生产会话私有元组。"""
    root = audit_workspace_root()
    events = [
        json.loads(line) for line in (root / "events.jsonl").read_text().splitlines()
    ]
    started = [row["pid"] for row in events if row["event"] == "start"]
    if len(started) != 2 or started[0] == started[1]:
        return False
    requests = [
        row for row in events if row["event"] == "request" and row["pid"] == started[0]
    ]
    if len(requests) != 2 or requests[0]["id"] == requests[1]["id"]:
        return False
    if any(row["argv"] != ["imports"] for row in requests):
        return False
    try:
        os.kill(started[0], 0)
    except ProcessLookupError:
        retired = True
    else:
        retired = False
    if not retired:
        return False
    if mode == "timeout":
        return json.loads((root / "closed.json").read_text())["elapsed"] < 3
    return any(row["event"] == "eof" and row["pid"] == started[0] for row in events)
