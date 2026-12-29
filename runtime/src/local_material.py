"""Private persistence for immutable local Python fact and rule partitions."""

from __future__ import annotations

import hashlib
import logging
import marshal
from dataclasses import asdict, fields
from functools import lru_cache
from collections import defaultdict
from collections.abc import Callable, Iterable
import json
from pathlib import Path
from typing import TYPE_CHECKING, TypeVar

from .analysis_snapshot import PYTHON_PARSER_IDENTITY, store_content_bytes
from .config import private_cache_directory
from .model import Definition, Finding, Usage
from .topology_facts import ContractFact, ContractOwnership

if TYPE_CHECKING:
    from .facts import ModuleFacts
    from .analysis_snapshot import RepositoryAnalysisSnapshot

_WORK_LOG = logging.getLogger("rqg.analysis_work")

_FINDING_FIELDS = frozenset(field.name for field in fields(Finding))
_DEFINITION_FIELDS = frozenset(field.name for field in fields(Definition))
_USAGE_FIELDS = frozenset(field.name for field in fields(Usage))
_CONTRACT_FIELDS = frozenset(field.name for field in fields(ContractFact))
_CONTRACT_VALUES = frozenset(owner.value for owner in ContractOwnership)


@lru_cache(maxsize=4)
def local_rule_revision(owners: tuple[str, ...]) -> tuple[str, bytes]:
    """Bind each partition to Python parser identity and rule implementation bytes.

    Args:
        owners: Names of runtime modules that define the cached fact or rule.

    Returns:
        The storage schema identifier and SHA-256 of the implementation inputs.
    """
    module_root = Path(__file__).parent
    digest = hashlib.sha256(PYTHON_PARSER_IDENTITY)
    for owner in owners:
        digest.update(owner.encode() + b"\0")
        content = (module_root / f"{owner}.py").read_bytes()
        digest.update(hashlib.sha256(content).digest())
    return "rqg.local-material.v1", digest.digest()


def local_material_path(layer: str, identity: tuple) -> Path:
    """Find the private location of one immutable source partition.

    Args:
        layer: Cache namespace belonging to the fact or rule owner.
        identity: Ordered primitive values that distinguish the partition.

    Returns:
        A content-addressed path under the current user's cache directory.
    """
    # Marshal formats after v2 encode Python object sharing. Cache identities
    # must agree for equal values regardless of object lifetime or allocation.
    key = hashlib.sha256(marshal.dumps(identity, 2)).hexdigest()
    return private_cache_directory(Path(layer) / key[:2]) / (key + ".bin")


def load_local_material(path: Path) -> tuple | None:
    """Validate the stored digest before decoding primitive fact material.

    Args:
        path: Immutable partition file in the private cache.

    Returns:
        Decoded records, or None when the cache cannot supply them.
    """
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    digest, body = raw[:32], raw[32:]
    if hashlib.sha256(body).digest() != digest:
        return None
    try:
        result = marshal.loads(body)
    except (EOFError, ValueError):
        return None
    return result if type(result) is tuple else None


def save_local_material(path: Path, result: tuple) -> None:
    """Publish a complete result atomically with the digest of its bytes.

    Args:
        path: Content-addressed destination in the private cache.
        result: Primitive visitor or rule output to persist.

    Returns:
        None. Replaces the partition after its payload is complete.
    """
    body = marshal.dumps(result)
    store_content_bytes(path, hashlib.sha256(body).digest() + body)


def unpack_findings(rows: object) -> list[Finding] | None:
    """Decode diagnostics only after checking the complete record schema.

    Args:
        rows: Primitive diagnostic records read from a private cache.

    Returns:
        Newly owned findings, or None for an incompatible payload.
    """
    if not isinstance(rows, (tuple, list)) or any(
        not isinstance(row, dict)
        or row.keys() != _FINDING_FIELDS
        or not isinstance(row["path"], str)
        or not isinstance(row["evidence"], dict)
        for row in rows
    ):
        return None
    return [Finding(**row) for row in rows]


def pack_module_material(facts: ModuleFacts) -> tuple:
    """Encode data owned by the visitor before per-run consumers add state.

    Args:
        facts: Newly collected module definitions, usage and diagnostics.

    Returns:
        Primitive fields with portable paths and without AST or flow references.
    """
    return (
        [
            {**asdict(row), "path": row.path.as_posix(), "calls": 0, "references": 0}
            for row in facts.definitions
        ],
        [{**asdict(row), "path": row.path.as_posix()} for row in facts.usages],
        [asdict(row) for row in facts.findings],
        facts.imports,
        facts.mapping_names,
        [
            {
                **asdict(row),
                "path": row.path.as_posix(),
                "ownership": row.ownership.value,
            }
            for row in facts.contracts
        ],
    )


def _material_records(rows: object, expected: frozenset[str]) -> bool:
    """Check cache record shape and portable source paths before reconstruction."""
    return isinstance(rows, list) and all(
        isinstance(row, dict)
        and row.keys() == expected
        and isinstance(row["path"], str)
        for row in rows
    )


def restore_module_material(facts: ModuleFacts, state: object) -> bool:
    """Validate and reconstruct local records before replacing the visitor state.

    Args:
        facts: This run's module with its already captured AST.
        state: Primitive fields returned from the private cache.

    Returns:
        Whether the entire payload was compatible and installed.
    """
    if not isinstance(state, tuple) or len(state) != 6:
        return False
    definitions, usages, raw_findings, imports, mappings, contracts = state
    findings = unpack_findings(raw_findings)
    if (
        findings is None
        or not _material_records(definitions, _DEFINITION_FIELDS)
        or not _material_records(usages, _USAGE_FIELDS)
        or not _material_records(contracts, _CONTRACT_FIELDS)
        or not isinstance(imports, dict)
        or not isinstance(mappings, set)
        or any(
            not isinstance(row["ownership"], str)
            or row["ownership"] not in _CONTRACT_VALUES
            for row in contracts
        )
    ):
        return False
    facts.definitions = [
        Definition(**{**row, "path": Path(row["path"]), "calls": 0, "references": 0})
        for row in definitions
    ]
    facts.usages = [Usage(**{**row, "path": Path(row["path"])}) for row in usages]
    facts.contracts = [
        ContractFact(
            **{
                **row,
                "path": Path(row["path"]),
                "ownership": ContractOwnership(row["ownership"]),
            }
        )
        for row in contracts
    ]
    facts.findings = findings
    facts.imports = dict(imports)
    facts.mapping_names = set(mappings)
    return True


_T = TypeVar("_T")


def source_fact_partitions(
    snapshot: RepositoryAnalysisSnapshot,
    layer: str,
    owners: tuple[str, ...],
    row_type: type[_T],
    inputs: dict[str, list[tuple]],
    evaluate: Callable[[set[str]], Iterable[_T]],
    order: Callable[[_T], tuple],
) -> tuple[_T, ...]:
    """按源码与实际消费的上游事实复用不可变事实分区，仅计算失效文件。"""
    revision = local_rule_revision(("local_material", "topology_facts", *owners))
    expected = frozenset(field.name for field in fields(row_type))
    dirty = set()
    destinations = {}
    result = []
    for path, dependencies in inputs.items():
        if path not in snapshot.units:
            continue
        unit = snapshot.units[path]
        if unit.tree is None:
            continue
        digest = hashlib.sha256(unit.source.encode()).hexdigest()
        identity = (revision, path, digest, tuple(sorted(dependencies, key=repr)))
        destination = local_material_path(layer, identity)
        material = load_local_material(destination)
        if material is not None and all(
            isinstance(row, dict)
            and row.keys() == expected
            and row["path"] == path
            and row["source_sha256"] == digest
            for row in material
        ):
            result.extend(row_type(**{**row, "path": Path(path)}) for row in material)
            continue
        dirty.add(path)
        destinations[path] = destination
    if dirty:
        if _WORK_LOG.isEnabledFor(logging.DEBUG):
            _WORK_LOG.debug("Recomputing %s partitions %s", layer, sorted(dirty))
        records = defaultdict(list)
        for row in evaluate(dirty):
            result.append(row)
            raw = asdict(row)
            path = row.path.as_posix()
            records[path].append({**raw, "path": path})
        for path, destination in destinations.items():
            save_local_material(destination, tuple(records[path]))
    return tuple(sorted(result, key=order))


class FindingPartitions:
    """依照规则实际消费的完整事实身份复用发现分区，空结果亦有确定身份。

    分区为只读内容寻址，当前调用只合并当前输入；删除、重命名、策略变化
    无需从旧账本手工清理发现。规则仍由原 owner 实现，缓存不做质量判断。
    """

    def __init__(self, layer: str, owners: tuple[str, ...], policy: object) -> None:
        """绑定规则实现和有效策略，供本次多个独立分区共享。"""
        self.layer = layer
        self.revision = local_rule_revision(("local_material", *owners))
        self.policy = self._digest(policy)

    @staticmethod
    def _digest(value: object) -> bytes:
        """将已投影的协议事实转为稳定摘要，不依赖对象分配或字典插入顺序。"""
        return hashlib.sha256(
            json.dumps(
                value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            ).encode()
        ).digest()

    def evaluate(
        self,
        partition: str,
        inputs: object,
        produce: Callable[[], list[Finding]],
    ) -> list[Finding]:
        """读取匹配分区或执行原规则，始终返回本次拥有的完整发现。"""
        address = local_material_path(
            self.layer, (self.revision, self.policy, partition, self._digest(inputs))
        )
        stored = load_local_material(address)
        if stored is not None:
            restored = unpack_findings(stored)
            if restored is not None:
                return restored
        _WORK_LOG.debug("Recomputing %s partitions %s", self.layer, [partition])
        findings = produce()
        save_local_material(address, tuple(asdict(item) for item in findings))
        return findings
