"""Language-neutral, source-pinned procedure flow intermediate representation."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
import hashlib
import json

from .topology_facts import SourceEvidence

FLOW_IR_SCHEMA_VERSION = 1


class CFGEdgeKind(StrEnum):
    """标记过程内控制流边的语义种类。
    区分普通流动、分支、循环和终止路径。
    """

    NORMAL = "normal"
    TRUE_BRANCH = "true_branch"
    FALSE_BRANCH = "false_branch"
    LOOP_BACK = "loop_back"
    BREAK = "break"
    CONTINUE = "continue"
    EXCEPTION = "exception"


def stable_flow_id(kind: str, *identity_parts: str) -> str:
    """Build a deterministic fact ID from provider-owned semantic identity.
        Source paths, symbol identities and source digests belong in identity_parts;
        display names alone are not stable identities.

    Args:
        kind: 流程事实类别。
        identity_parts: 提供者给出的稳定身份字段，如路径、符号和源码摘要。

    Returns:
        由事实类别与身份字段计算出的稳定标识字符串。
    """
    if not isinstance(kind, str) or not kind.strip():
        raise ValueError("flow fact kind must be non-empty")
    if not identity_parts or any(
        not isinstance(part, str) or not part for part in identity_parts
    ):
        raise ValueError("flow fact identity parts must be non-empty strings")
    payload = json.dumps(
        [kind, *identity_parts], ensure_ascii=False, separators=(",", ":")
    )
    return f"{kind}:{hashlib.sha256(payload.encode('utf-8')).hexdigest()}"


def _require_text(value: str, label: str) -> None:
    """验证必需的文本身份字段为非空字符串。
    Args:
        value: 待验证的字段值。
        label: 用于错误信息的字段名称。

    Returns:
        校验通过时无返回值，输入无效时抛出异常。
    """
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be non-empty")


def _require_source(source: SourceEvidence) -> None:
    """确认流程事实附带来源固定的 SourceEvidence。
    Args:
        source: 待验证的源码证据对象。

    Returns:
        校验通过时无返回值，证据类型错误时抛出异常。
    """
    if not isinstance(source, SourceEvidence):
        raise TypeError("flow facts require source-pinned SourceEvidence")


@dataclass(frozen=True, slots=True)
class Procedure:
    """One source-defined callable and its stable provider identity.
    描述一个源码函数及其提供者定义的稳定身份。
    """

    procedure_id: str
    symbol_id: str
    language: str
    source: SourceEvidence
    parameter_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        """校验过程标识、所属模块和源码位置。

        Returns:
            校验成功时返回 None。

        Raises:
            ValueError: 输入事实不满足构造约束。
        """
        for value, label in (
            (self.procedure_id, "procedure_id"),
            (self.symbol_id, "symbol_id"),
            (self.language, "language"),
        ):
            _require_text(value, label)
        _require_source(self.source)
        if len(set(self.parameter_ids)) != len(self.parameter_ids) or any(
            not item for item in self.parameter_ids
        ):
            raise ValueError("procedure parameter IDs must be unique and non-empty")


@dataclass(frozen=True, slots=True)
class ProgramPoint:
    """A source-located point in one procedure's ordered control-flow domain.
    定位过程中的一个有序源码位置。
    """

    point_id: str
    procedure_id: str
    ordinal: int
    source: SourceEvidence

    def __post_init__(self) -> None:
        """校验程序点的标识、所属过程和源码位置。

        Returns:
            校验成功时返回 None。

        Raises:
            ValueError: 输入事实不满足构造约束。
        """
        _require_text(self.point_id, "point_id")
        _require_text(self.procedure_id, "procedure_id")
        if type(self.ordinal) is not int or self.ordinal < 0:
            raise ValueError("program point ordinal must be a non-negative integer")
        _require_source(self.source)


@dataclass(frozen=True, slots=True)
class BasicBlock:
    """An ordered, non-empty set of program points in one procedure.
    将同一过程中的程序点按控制流顺序分组。
    """

    block_id: str
    procedure_id: str
    point_ids: tuple[str, ...]
    source: SourceEvidence

    def __post_init__(self) -> None:
        """确认基本块的程序点顺序无重复。

        Returns:
            校验成功时返回 None。

        Raises:
            ValueError: 输入事实不满足构造约束。
        """
        _require_text(self.block_id, "block_id")
        _require_text(self.procedure_id, "procedure_id")
        if not self.point_ids or any(not item for item in self.point_ids):
            raise ValueError("basic block must contain program points")
        if len(set(self.point_ids)) != len(self.point_ids):
            raise ValueError("basic block program points must be unique")
        _require_source(self.source)


@dataclass(frozen=True, slots=True)
class CFGEdge:
    """A source-pinned intraprocedural control-flow edge.
    记录过程内从源程序点到目标程序点的控制流边。
    """

    edge_id: str
    procedure_id: str
    source_point_id: str
    target_point_id: str
    kind: CFGEdgeKind
    source: SourceEvidence

    def __post_init__(self) -> None:
        """校验控制流边的端点、边类型及来源。

        Returns:
            校验成功时返回 None。

        Raises:
            ValueError: 输入事实不满足构造约束。
        """
        for value, label in (
            (self.edge_id, "edge_id"),
            (self.procedure_id, "procedure_id"),
            (self.source_point_id, "source_point_id"),
            (self.target_point_id, "target_point_id"),
        ):
            _require_text(value, label)
        if not isinstance(self.kind, CFGEdgeKind):
            raise TypeError("CFG edge kind must be CFGEdgeKind")
        _require_source(self.source)


@dataclass(frozen=True, slots=True)
class Definition:
    """A variable or abstract location definition at one program point.
    记录变量或抽象存储位置在程序点上的定义。
    """

    definition_id: str
    procedure_id: str
    point_id: str
    variable_id: str
    source: SourceEvidence
    value_id: str | None = None

    def __post_init__(self) -> None:
        """核实定义所属的程序点、存储位置与可选值标识。

        Returns:
            校验成功时返回 None。

        Raises:
            ValueError: 输入事实不满足构造约束。
        """
        for value, label in (
            (self.definition_id, "definition_id"),
            (self.procedure_id, "procedure_id"),
            (self.point_id, "point_id"),
            (self.variable_id, "variable_id"),
        ):
            _require_text(value, label)
        if self.value_id is not None:
            _require_text(self.value_id, "value_id")
        _require_source(self.source)


@dataclass(frozen=True, slots=True)
class Use:
    """A variable or abstract location read at one program point.
    记录程序点对变量或抽象存储位置的一次读取。
    """

    use_id: str
    procedure_id: str
    point_id: str
    variable_id: str
    source: SourceEvidence

    def __post_init__(self) -> None:
        """核实读取所属的程序点及其存储位置。

        Returns:
            校验成功时返回 None。

        Raises:
            ValueError: 输入事实不满足构造约束。
        """
        for value, label in (
            (self.use_id, "use_id"),
            (self.procedure_id, "procedure_id"),
            (self.point_id, "point_id"),
            (self.variable_id, "variable_id"),
        ):
            _require_text(value, label)
        _require_source(self.source)


@dataclass(frozen=True, slots=True)
class CallSite:
    """A call observation; unresolved targets remain explicit as ``None``.
    记录源码调用点及其提供者识别的目标。
    """

    call_site_id: str
    procedure_id: str
    point_id: str
    callee_symbol_id: str | None
    actual_value_ids: tuple[str, ...]
    source: SourceEvidence

    def __post_init__(self) -> None:
        """检查调用点、可选被调用符号及各实参值标识。

        Returns:
            校验成功时返回 None。

        Raises:
            ValueError: 输入事实不满足构造约束。
        """
        for value, label in (
            (self.call_site_id, "call_site_id"),
            (self.procedure_id, "procedure_id"),
            (self.point_id, "point_id"),
        ):
            _require_text(value, label)
        if self.callee_symbol_id is not None:
            _require_text(self.callee_symbol_id, "callee_symbol_id")
        if any(not item for item in self.actual_value_ids):
            raise ValueError("call actual value IDs must be non-empty")
        _require_source(self.source)


@dataclass(frozen=True, slots=True)
class ActualFormalBinding:
    """A source-bound actual-to-formal argument relation for one callsite.
    记录调用点实参到被调形参的绑定关系。
    """

    binding_id: str
    call_site_id: str
    callee_symbol_id: str
    actual_value_id: str
    formal_value_id: str
    source: SourceEvidence

    def __post_init__(self) -> None:
        """核对调用点和实参与形参间的绑定标识。

        Returns:
            校验成功时返回 None。

        Raises:
            ValueError: 输入事实不满足构造约束。
        """
        for value, label in (
            (self.binding_id, "binding_id"),
            (self.call_site_id, "call_site_id"),
            (self.callee_symbol_id, "callee_symbol_id"),
            (self.actual_value_id, "actual_value_id"),
            (self.formal_value_id, "formal_value_id"),
        ):
            _require_text(value, label)
        _require_source(self.source)


@dataclass(frozen=True, slots=True)
class ReturnBinding:
    """A source-bound return value relation back to its caller point.
    记录被调返回值到调用方程序点的绑定关系。
    """

    binding_id: str
    call_site_id: str
    caller_point_id: str
    return_value_id: str
    source: SourceEvidence

    def __post_init__(self) -> None:
        """核对调用点与返回值的绑定标识。

        Returns:
            校验成功时返回 None。

        Raises:
            ValueError: 输入事实不满足构造约束。
        """
        for value, label in (
            (self.binding_id, "binding_id"),
            (self.call_site_id, "call_site_id"),
            (self.caller_point_id, "caller_point_id"),
            (self.return_value_id, "return_value_id"),
        ):
            _require_text(value, label)
        _require_source(self.source)


@dataclass(frozen=True, slots=True)
class MemoryLocation:
    """A bounded abstract storage location; alias certainty stays in its evidence.
    记录有界抽象存储位置及其别名证据。
    """

    location_id: str
    procedure_id: str
    kind: str
    base_id: str
    field_path: tuple[str, ...]
    source: SourceEvidence

    def __post_init__(self) -> None:
        """检查存储位置的身份和字段路径各段。

        Returns:
            校验成功时返回 None。

        Raises:
            ValueError: 输入事实不满足构造约束。
        """
        for value, label in (
            (self.location_id, "location_id"),
            (self.procedure_id, "procedure_id"),
            (self.kind, "kind"),
            (self.base_id, "base_id"),
        ):
            _require_text(value, label)
        if any(not item for item in self.field_path):
            raise ValueError("memory location field path entries must be non-empty")
        _require_source(self.source)


@dataclass(frozen=True, slots=True)
class SemanticGap:
    """An explicit unsupported or unresolved semantic fact.
    记录无法支持的语义事实及其来源。
    """

    gap_id: str
    procedure_id: str
    kind: str
    reason: str
    source: SourceEvidence

    def __post_init__(self) -> None:
        """校验语义缺口的身份、原因及源码来源。

        Returns:
            校验成功时返回 None。

        Raises:
            ValueError: 输入事实不满足构造约束。
        """
        for value, label in (
            (self.gap_id, "gap_id"),
            (self.procedure_id, "procedure_id"),
            (self.kind, "kind"),
            (self.reason, "reason"),
        ):
            _require_text(value, label)
        _require_source(self.source)


@dataclass(frozen=True, slots=True)
class ProcedureFlowIR:
    """Immutable procedure facts with referential integrity checked at creation.
    汇总单个过程的不可变控制流与数据流事实。
    """

    procedure: Procedure
    points: tuple[ProgramPoint, ...] = ()
    blocks: tuple[BasicBlock, ...] = ()
    cfg_edges: tuple[CFGEdge, ...] = ()
    definitions: tuple[Definition, ...] = ()
    uses: tuple[Use, ...] = ()
    call_sites: tuple[CallSite, ...] = ()
    actual_formal_bindings: tuple[ActualFormalBinding, ...] = ()
    return_bindings: tuple[ReturnBinding, ...] = ()
    memory_locations: tuple[MemoryLocation, ...] = ()
    semantic_gaps: tuple[SemanticGap, ...] = ()
    schema_version: int = FLOW_IR_SCHEMA_VERSION

    def __post_init__(self) -> None:
        """校验过程内各类事实的归属、唯一性及交叉引用。

        Returns:
            校验成功时返回 None。

        Raises:
            ValueError: 输入事实不满足构造约束。
        """
        if not isinstance(self.procedure, Procedure):
            raise TypeError("procedure flow IR requires a Procedure")
        if type(self.schema_version) is not int or self.schema_version != FLOW_IR_SCHEMA_VERSION:
            raise ValueError("unsupported procedure flow IR schema version")
        procedure_id = self.procedure.procedure_id
        point_ids = self._unique_ids(self.points, ProgramPoint, "point_id")
        ordinals = [point.ordinal for point in self.points]
        if len(ordinals) != len(set(ordinals)):
            raise ValueError("program point ordinals must be unique within a procedure")
        self._unique_ids(self.blocks, BasicBlock, "block_id")
        self._unique_ids(self.cfg_edges, CFGEdge, "edge_id")
        self._unique_ids(self.definitions, Definition, "definition_id")
        self._unique_ids(self.uses, Use, "use_id")
        call_ids = self._unique_ids(self.call_sites, CallSite, "call_site_id")
        self._unique_ids(self.actual_formal_bindings, ActualFormalBinding, "binding_id")
        self._unique_ids(self.return_bindings, ReturnBinding, "binding_id")
        self._unique_ids(self.memory_locations, MemoryLocation, "location_id")
        self._unique_ids(self.semantic_gaps, SemanticGap, "gap_id")

        for point in self.points:
            self._same_procedure(point.procedure_id, procedure_id)
        for block in self.blocks:
            self._same_procedure(block.procedure_id, procedure_id)
            if not set(block.point_ids).issubset(point_ids):
                raise ValueError("basic block references an unknown program point")
        for edge in self.cfg_edges:
            self._same_procedure(edge.procedure_id, procedure_id)
            if edge.source_point_id not in point_ids or edge.target_point_id not in point_ids:
                raise ValueError("CFG edge references an unknown program point")
        for fact in (*self.definitions, *self.uses, *self.call_sites):
            self._same_procedure(fact.procedure_id, procedure_id)
            if fact.point_id not in point_ids:
                raise ValueError("flow fact references an unknown program point")
        calls_by_id = {call.call_site_id: call for call in self.call_sites}
        for binding in self.actual_formal_bindings:
            call = calls_by_id.get(binding.call_site_id)
            if call is None:
                raise ValueError("actual/formal binding references an unknown callsite")
            if (
                call.callee_symbol_id != binding.callee_symbol_id
                or binding.actual_value_id not in call.actual_value_ids
            ):
                raise ValueError("actual/formal binding conflicts with its callsite")
        for binding in self.return_bindings:
            if binding.call_site_id not in call_ids or binding.caller_point_id not in point_ids:
                raise ValueError("return binding references an unknown callsite or point")
        for fact in (*self.memory_locations, *self.semantic_gaps):
            self._same_procedure(fact.procedure_id, procedure_id)

    @staticmethod
    def _unique_ids(items: tuple, expected_type: type, field_name: str) -> set[str]:
        """校验事实集合类型并返回唯一对象标识。
        Args:
            items: 待验证的不可变事实元组。
            expected_type: 集合成员必须满足的事实类型。
            field_name: 用于错误信息的事实集合名称。

        Returns:
            去重后的事实 ID 集合。
        """
        if not isinstance(items, tuple):
            raise TypeError("procedure flow IR collections must be tuples")
        if any(not isinstance(item, expected_type) for item in items):
            raise TypeError(f"procedure flow IR {field_name} collection has invalid facts")
        values = [getattr(item, field_name) for item in items]
        if len(values) != len(set(values)):
            raise ValueError(f"procedure flow IR {field_name} values must be unique")
        return set(values)

    @staticmethod
    def _same_procedure(actual: str, expected: str) -> None:
        """校验流程事实引用的过程身份一致。
        Args:
            actual: 事实自身记录的过程标识。
            expected: 集合所属的预期过程标识。

        Returns:
            一致时无返回值，不一致时抛出异常。
        """
        if actual != expected:
            raise ValueError("procedure flow IR contains a cross-procedure fact")


__all__ = [
    "FLOW_IR_SCHEMA_VERSION",
    "ActualFormalBinding",
    "BasicBlock",
    "CFGEdge",
    "CFGEdgeKind",
    "CallSite",
    "Definition",
    "MemoryLocation",
    "Procedure",
    "ProcedureFlowIR",
    "ProgramPoint",
    "ReturnBinding",
    "SemanticGap",
    "Use",
    "stable_flow_id",
]
