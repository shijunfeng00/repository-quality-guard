"""将原生 ValueFlow 的同值读取凭证连接到本轮唯一 Python 源码快照。"""

from __future__ import annotations

import ast
import hashlib
from collections import defaultdict
from contextlib import nullcontext
from typing import TYPE_CHECKING

from .config import graph_available, graph_runtime_identity
from .evidence_lookup import (
    GraphSessionUnusableError,
    graph_session,
    query_graph,
    query_python_flows,
)
from .native_audit import native_query_root

if TYPE_CHECKING:
    from .analysis_snapshot import RepositoryAnalysisSnapshot
    from .evidence_lookup import GraphQueryResult


class NativeOriginsPending(Exception):
    """Signal to the batch owner that a demanded file lacks its native receipt.

    The snapshot-relative path names the file whose exact origins must be loaded.
    """

    def __init__(self, path: str) -> None:
        """Identify the file that needs a native receipt.

        Args:
            path: Relative path in this source snapshot.
        Returns:
            None. The path is retained for the batch owner.
        """
        self.path = path
        super().__init__(path)


class NativeScalarOrigins:
    """只消费原生精确身份闭包，不在 Python 重新求解到达或别名关系。"""

    def __init__(self, snapshot: RepositoryAnalysisSnapshot) -> None:
        """持有本轮快照及已查询文件的来源凭证。"""
        self.snapshot = snapshot
        self.by_path: dict[str, dict[ast.expr, tuple[ast.expr, dict]]] = {}
        self.failed = False

    def load_many(self, paths: list[str]) -> None:
        """Request only demanded files under one verified Graph session.

        Args:
            paths: Relative paths requested by the lexical resolver.
        Returns:
            None. Validated bindings are retained in this snapshot.
        """
        missing = list(
            dict.fromkeys(path for path in paths if path not in self.by_path)
        )
        if not missing:
            return
        if not graph_available():
            self.by_path.update((path, {}) for path in missing)
            return
        for path in missing:
            if self.snapshot.units[path].tree is None:
                self.by_path[path] = {}
        missing = [path for path in missing if path not in self.by_path]
        if not missing:
            return
        # Public evidence already owns a verified root. Audits use their
        # immutable read-only revision image.
        root_owner = (
            nullcontext(self.snapshot.root)
            if self.snapshot.label == "EVIDENCE_SOURCE_SNAPSHOT"
            else native_query_root(self.snapshot)
        )
        with root_owner as root, graph_session(root):
            for start in range(0, len(missing), 8):
                batch = missing[start : start + 8]
                sources = {
                    path: self.snapshot.units[path].source.encode() for path in batch
                }
                for path, raw in sources.items():
                    if (root / path).read_bytes() != raw:
                        raise ValueError(f"原生值域的源码身份发生变化: {path}")
                answers = {}
                if len(batch) > 1:
                    try:
                        answers = query_python_flows(root, batch, local_origins=True)
                    except GraphSessionUnusableError:
                        raise
                    except RuntimeError as error:
                        # An older or batch-rejecting provider still owns its
                        # per-file error and status semantics.
                        import sys

                        sys.stderr.write(
                            f"[QG] Local flow batch failed, retrying individually: {error}\n"
                        )
                for path, raw in sources.items():
                    answer = answers.get(path)
                    if answer is None:
                        answer = query_graph(
                            root,
                            "flow-state",
                            file=path,
                            language="python",
                            local_origins=True,
                        )
                    self.by_path[path] = self._decode(path, raw, answer)

    def _decode(
        self, path: str, raw: bytes, answer: GraphQueryResult
    ) -> dict[ast.expr, tuple[ast.expr, dict]]:
        """Join an exact native receipt to the already captured source AST."""
        unit = self.snapshot.units[path]
        digest = hashlib.sha256(raw).hexdigest()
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
            """匹配当前语法树中的原生字节范围。

            Args:
                row: 含源文件、哈希与字节范围的原生凭证。

            Returns:
                唯一匹配的表达式。凭证异源或范围有歧义时返回 None。
            """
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

    def lookup(
        self, path: str, read: ast.Name, *, defer: bool = False
    ) -> tuple[ast.expr, dict] | None:
        """复用本轮同源文件的原生值域凭证。

        Args:
            path: 当前文件的相对路径。
            read: 需要确定值来源的名称读取。
            defer: 由批量调度器收集首次查询。
        Returns:
            唯一来源及凭证，开放位置返回 None。
        """
        if path not in self.by_path:
            if self.snapshot.units[path].tree is None:
                self.by_path[path] = {}
            elif defer:
                raise NativeOriginsPending(path)
            else:
                self.load_many([path])
        return self.by_path[path].get(read)
