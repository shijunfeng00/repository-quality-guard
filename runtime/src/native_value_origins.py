"""将原生 ValueFlow 的同值读取凭证连接到本轮唯一 Python 源码快照。"""

from __future__ import annotations

import ast
import hashlib
from collections import defaultdict
from contextlib import nullcontext
from typing import TYPE_CHECKING

from .config import graph_available, graph_runtime_identity
from .evidence_lookup import graph_session, query_graph
from .native_audit import native_query_root

if TYPE_CHECKING:
    from .analysis_snapshot import RepositoryAnalysisSnapshot


class NativeScalarOrigins:
    """只消费原生精确身份闭包，不在 Python 重新求解到达或别名关系。"""

    def __init__(self, snapshot: RepositoryAnalysisSnapshot) -> None:
        """持有本轮快照及已查询文件的来源凭证。"""
        self.snapshot = snapshot
        self.by_path: dict[str, dict[ast.expr, tuple[ast.expr, dict]]] = {}
        self.failed = False

    def _load(self, path: str) -> dict[ast.expr, tuple[ast.expr, dict]]:
        """从同源原生回执中提取唯一源位置匹配的读取与来源表达式。"""
        unit = self.snapshot.units[path]
        if unit.tree is None or not graph_available():
            return {}
        raw = unit.source.encode()
        digest = hashlib.sha256(raw).hexdigest()
        # 公开 evidence 已经持有核验的原生根，避免为它再发布部分仓库。
        root_owner = (
            nullcontext(self.snapshot.root)
            if self.snapshot.label == "EVIDENCE_SOURCE_SNAPSHOT"
            else native_query_root(self.snapshot)
        )
        with root_owner as root:
            if (root / path).read_bytes() != raw:
                raise ValueError(f"原生值域的源码身份发生变化: {path}")
            with graph_session(root):
                answer = query_graph(
                    root, "flow-state", file=path, language="python", local_origins=True
                )
        if answer.query_failed:
            self.failed = True
            return {}
        native = answer.coverage.get("native_semantics", {})
        if (
            native.get("source_sha256") != digest
            or not answer.snapshot.get("sha256")
            or not answer.provider_run.get("sha256")
        ):
            self.failed = True
            return {}
        procedures = {
            row["identity"]["procedure_wire_id"]
            for row in native.get("procedures", ())
            if row["identity"]["snapshot_match"]
            and row["identity"]["source_sha256"] == digest
            and row["identity"]["source"]["source_path"] == path
        }
        offsets = [0]
        for line in raw.split(b"\n"):
            offsets.append(offsets[-1] + len(line) + 1)
        expressions = defaultdict(list)
        for part in (
            unit.expressions if unit.expressions is not None else ast.walk(unit.tree)
        ):
            if (
                isinstance(part, ast.expr)
                and part.end_lineno is not None
                and part.end_col_offset is not None
            ):
                expressions[
                    (
                        offsets[part.lineno - 1] + part.col_offset,
                        offsets[part.end_lineno - 1] + part.end_col_offset,
                    )
                ].append(part)

        def expression(row: dict) -> ast.expr | None:
            """匹配原生精确字节位置，拒绝多义位置和异源凭证。"""
            if row["source_path"] != path or row["source_sha256"] != digest:
                return None
            span = row["source_range"]
            found = expressions.get((span["start_byte"], span["end_byte"]), ())
            return found[0] if len(found) == 1 else None

        candidates = defaultdict(list)
        for procedure in answer.records:
            identity = procedure["procedure_wire_id"]
            if identity not in procedures:
                continue
            for receipt in procedure.get("scalar_value_origins", ()):
                if receipt["proof"] != "NATIVE_EXACT_LOCAL_VALUE_IDENTITY":
                    continue
                read, origin = expression(receipt), expression(receipt["origin"])
                if not isinstance(read, ast.Name) or origin is None or read is origin:
                    continue
                candidates[read].append(
                    (
                        origin,
                        {
                            **receipt,
                            "procedure_wire_id": identity,
                            "provider_binary_sha256": graph_runtime_identity(),
                        },
                    )
                )
        # 原生会因不同完成路径保留多个 procedure；歧义不能被压成确定值。
        return {read: rows[0] for read, rows in candidates.items() if len(rows) == 1}

    def lookup(self, path: str, read: ast.Name) -> tuple[ast.expr, dict] | None:
        """一个源码文件在本轮最多查询一次，开放位置保持无证明。"""
        if path not in self.by_path:
            self.by_path[path] = self._load(path)
        return self.by_path[path].get(read)
