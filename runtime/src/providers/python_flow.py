"""Lower an existing Python AST snapshot into the shared procedure Flow IR."""

from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path
import sys

from ..analysis_snapshot import PythonUnit
from ..flow_ir import (
    FLOW_IR_SCHEMA_VERSION,
    BasicBlock,
    CFGEdge,
    CFGEdgeKind,
    Procedure,
    ProcedureFlowIR,
    ProgramPoint,
    SemanticGap,
    stable_flow_id,
)
from ..topology_facts import EvidenceCapability, SourceEvidence

_PROVIDER = "python-ast-flow"
_PROVIDER_VERSION = "1"
_SUPPORTED_LOOPS = (ast.For, ast.AsyncFor, ast.While)
_UNSUPPORTED_CONTROL = (ast.Try, ast.TryStar, ast.Match, ast.With, ast.AsyncWith)


class _ProcedureCFGBuilder:
    """Build one statement-level CFG without reparsing the source unit."""

    def __init__(
        self,
        provider: PythonFlowProvider,
        procedure: Procedure,
        function: ast.FunctionDef | ast.AsyncFunctionDef,
    ) -> None:
        self.provider = provider
        self.unit = provider.unit
        self.procedure = procedure
        self.function = function
        self.points: list[ProgramPoint] = []
        self.blocks: list[BasicBlock] = []
        self.edges: dict[str, CFGEdge] = {}
        self.gaps: list[SemanticGap] = []
        self._point_sources: dict[str, SourceEvidence] = {}
        self._point_ordinals: dict[str, int] = {}
        self._ordinals = {
            id(node): ordinal
            for ordinal, node in enumerate(self._ordered_statements(function.body))
        }

    @classmethod
    def _ordered_statements(cls, statements: list[ast.stmt]):
        for statement in statements:
            yield statement
            if isinstance(statement, ast.If):
                yield from cls._ordered_statements(statement.body)
                yield from cls._ordered_statements(statement.orelse)
            elif isinstance(statement, _SUPPORTED_LOOPS):
                yield from cls._ordered_statements(statement.body)
                yield from cls._ordered_statements(statement.orelse)

    def _evidence(self, node: ast.AST) -> SourceEvidence:
        return self.provider.source_evidence(node)

    def _point(self, node: ast.stmt) -> str:
        ordinal = self._ordinals[id(node)]
        evidence = self._evidence(node)
        point_id = stable_flow_id(
            "program_point",
            self.procedure.procedure_id,
            str(ordinal),
            str(evidence.line),
            str(evidence.column),
            ast.dump(node, include_attributes=False),
        )
        self.points.append(
            ProgramPoint(point_id, self.procedure.procedure_id, ordinal, evidence)
        )
        self._point_ordinals[point_id] = ordinal
        self.blocks.append(
            BasicBlock(
                stable_flow_id("basic_block", self.procedure.procedure_id, point_id),
                self.procedure.procedure_id,
                (point_id,),
                evidence,
            )
        )
        self._point_sources[point_id] = evidence
        return point_id

    def _edge(
        self, source_point_id: str, target_point_id: str, kind: CFGEdgeKind
    ) -> None:
        edge_id = stable_flow_id(
            "cfg_edge",
            self.procedure.procedure_id,
            source_point_id,
            target_point_id,
            kind.value,
        )
        self.edges[edge_id] = CFGEdge(
            edge_id,
            self.procedure.procedure_id,
            source_point_id,
            target_point_id,
            kind,
            self._point_sources[source_point_id],
        )

    def _gap(self, node: ast.AST, kind: str, reason: str) -> None:
        evidence = self._evidence(node)
        gap_id = stable_flow_id(
            "semantic_gap",
            self.procedure.procedure_id,
            kind,
            str(evidence.line),
            str(evidence.column),
        )
        self.gaps.append(
            SemanticGap(gap_id, self.procedure.procedure_id, kind, reason, evidence)
        )

    def _branch_edges(
        self,
        point_id: str,
        target: str | None,
        kind: CFGEdgeKind,
    ) -> None:
        if target is not None:
            self._edge(point_id, target, kind)

    def _sequence(
        self,
        statements: list[ast.stmt],
        follow: tuple[str, ...] = (),
        follow_kind: CFGEdgeKind = CFGEdgeKind.NORMAL,
        break_target: str | None = None,
        continue_target: str | None = None,
    ) -> str | None:
        entry: str | None = follow[0] if follow else None
        for statement in reversed(statements):
            entry = self._statement(
                statement,
                (() if entry is None else (entry,)),
                follow_kind,
                break_target,
                continue_target,
            )
        return entry

    def _statement(
        self,
        statement: ast.stmt,
        follow: tuple[str, ...],
        follow_kind: CFGEdgeKind,
        break_target: str | None,
        continue_target: str | None,
    ) -> str:
        point_id = self._point(statement)
        if isinstance(statement, ast.If):
            body_entry = self._sequence(
                statement.body, follow, follow_kind, break_target, continue_target
            )
            else_entry = (
                self._sequence(
                    statement.orelse, follow, follow_kind, break_target, continue_target
                )
                if statement.orelse
                else (follow[0] if follow else None)
            )
            if body_entry is not None:
                self._branch_edges(point_id, body_entry, CFGEdgeKind.TRUE_BRANCH)
            elif follow:
                self._branch_edges(point_id, follow[0], CFGEdgeKind.TRUE_BRANCH)
            if else_entry is not None:
                self._branch_edges(point_id, else_entry, CFGEdgeKind.FALSE_BRANCH)
            elif follow:
                self._branch_edges(point_id, follow[0], CFGEdgeKind.FALSE_BRANCH)
            self._mark_expression_gaps(statement.test)
            return point_id
        if isinstance(statement, _SUPPORTED_LOOPS):
            loop_else = (
                self._sequence(
                    statement.orelse, follow, follow_kind, break_target, continue_target
                )
                if statement.orelse
                else (follow[0] if follow else None)
            )
            outer_break = follow[0] if follow else None
            body_entry = self._sequence(
                statement.body,
                (point_id,),
                CFGEdgeKind.LOOP_BACK,
                outer_break,
                point_id,
            )
            self._branch_edges(
                point_id,
                body_entry or point_id,
                CFGEdgeKind.TRUE_BRANCH,
            )
            self._branch_edges(point_id, loop_else, CFGEdgeKind.FALSE_BRANCH)
            if isinstance(statement, ast.While):
                self._mark_expression_gaps(statement.test)
            else:
                self._mark_expression_gaps(statement.iter)
            return point_id
        if isinstance(statement, ast.Break):
            if break_target is None:
                self._gap(
                    statement, "break_outside_loop", "break has no enclosing loop"
                )
            else:
                self._edge(point_id, break_target, CFGEdgeKind.BREAK)
            return point_id
        if isinstance(statement, ast.Continue):
            if continue_target is None:
                self._gap(
                    statement, "continue_outside_loop", "continue has no enclosing loop"
                )
            else:
                self._edge(point_id, continue_target, CFGEdgeKind.CONTINUE)
            return point_id
        if isinstance(statement, ast.Return):
            if statement.value is not None:
                self._mark_expression_gaps(statement.value)
            return point_id
        if isinstance(statement, ast.Raise):
            if statement.exc is not None:
                self._mark_expression_gaps(statement.exc)
            if statement.cause is not None:
                self._mark_expression_gaps(statement.cause)
            return point_id
        if isinstance(statement, _UNSUPPORTED_CONTROL):
            self._gap(
                statement,
                "unsupported_control_flow",
                f"{type(statement).__name__} control-flow lowering is not implemented",
            )
        elif not isinstance(
            statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        ):
            self._mark_expression_gaps(statement)
        for target in follow:
            self._edge(point_id, target, follow_kind)
        return point_id

    def _mark_expression_gaps(self, node: ast.AST) -> None:
        for child in ast.walk(node):
            if isinstance(child, (ast.IfExp, ast.BoolOp)):
                self._gap(
                    child,
                    "expression_control_flow",
                    f"{type(child).__name__} short-circuit control flow is not lowered",
                )
                break

    def build(self) -> ProcedureFlowIR:
        self._sequence(self.function.body)
        return ProcedureFlowIR(
            procedure=self.procedure,
            points=tuple(sorted(self.points, key=lambda point: point.ordinal)),
            blocks=tuple(
                sorted(
                    self.blocks,
                    key=lambda block: self._point_ordinals[block.point_ids[0]],
                )
            ),
            cfg_edges=tuple(sorted(self.edges.values(), key=lambda edge: edge.edge_id)),
            semantic_gaps=tuple(self.gaps),
        )


class PythonFlowProvider:
    """在各过程间复用同一个已解析的 PythonUnit 与源码身份。

    节点位置、源码摘要和 Provider 调用摘要都来自该单元，不重新读取工作树。
    """

    def __init__(self, unit: PythonUnit) -> None:
        if unit.tree is None:
            raise ValueError(
                "Python flow provider requires a syntax-valid AST snapshot"
            )
        self.unit = unit
        self.source_sha256 = hashlib.sha256(unit.source.encode("utf-8")).hexdigest()
        self.toolchain_id = (
            f"cpython-{sys.version_info.major}.{sys.version_info.minor}."
            f"{sys.version_info.micro}"
        )
        invocation = json.dumps(
            {
                "path": unit.path,
                "source_sha256": self.source_sha256,
                "provider": _PROVIDER,
                "provider_version": _PROVIDER_VERSION,
                "toolchain_id": self.toolchain_id,
                "flow_ir_schema": FLOW_IR_SCHEMA_VERSION,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        self.invocation_digest = hashlib.sha256(invocation.encode("utf-8")).hexdigest()

    def source_evidence(self, node: ast.AST) -> SourceEvidence:
        """为当前源码单元中的 AST 节点生成来源证据。

        Args:
            node: 当前不可变源码单元内的节点；无位置节点使用单元起点。

        Returns:
            携带源码摘要、Provider 和调用身份的 SOURCE_BOUND_MAY 证据，
            不将语法观察升级为路径必达或绑定完备证明。
        """
        return SourceEvidence(
            path=Path(self.unit.path),
            line=max(1, int(getattr(node, "lineno", 1))),
            column=max(1, int(getattr(node, "col_offset", 0)) + 1),
            source_sha256=self.source_sha256,
            provider=_PROVIDER,
            provider_version=_PROVIDER_VERSION,
            toolchain_id=self.toolchain_id,
            invocation_digest=self.invocation_digest,
            capability=EvidenceCapability.SOURCE_BOUND_MAY,
        )

    def build_procedure_flow(
        self,
        function: ast.FunctionDef | ast.AsyncFunctionDef,
        symbol_id: str,
    ) -> ProcedureFlowIR:
        """Lower one function node supplied by this unit's existing AST snapshot."""
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            raise TypeError("Python flow provider requires a function definition")
        if not isinstance(symbol_id, str) or not symbol_id.strip():
            raise ValueError("Python function symbol identity must be non-empty")
        procedure_id = stable_flow_id("procedure", symbol_id, self.source_sha256)
        procedure = Procedure(
            procedure_id=procedure_id,
            symbol_id=symbol_id,
            language="python",
            source=self.source_evidence(function),
            parameter_ids=tuple(
                stable_flow_id("variable", procedure_id, argument.arg)
                for argument in (
                    *function.args.posonlyargs,
                    *function.args.args,
                    *((function.args.vararg,) if function.args.vararg else ()),
                    *function.args.kwonlyargs,
                    *((function.args.kwarg,) if function.args.kwarg else ()),
                )
            ),
        )
        return _ProcedureCFGBuilder(self, procedure, function).build()


def build_python_procedure_flow(
    unit: PythonUnit,
    function: ast.FunctionDef | ast.AsyncFunctionDef,
    symbol_id: str,
) -> ProcedureFlowIR:
    """Convenience entrypoint for one function; batch callers reuse PythonFlowProvider."""
    return PythonFlowProvider(unit).build_procedure_flow(function, symbol_id)


__all__ = ["PythonFlowProvider", "build_python_procedure_flow"]
