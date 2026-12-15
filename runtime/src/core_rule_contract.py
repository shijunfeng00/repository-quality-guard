"""Core rule identity and evaluation contract over shared repository facts."""

from __future__ import annotations

from abc import ABC, abstractmethod
import ast
from pathlib import Path
from typing import ClassVar, Generic, TypeVar

from .model import Finding

ContextT = TypeVar("ContextT")


class CoreQualityRule(ABC, Generic[ContextT]):
    """Define the evaluation interface shared by independent Core QG owners.

    Rule objects receive already-derived facts; they must not parse a new source
    tree or fabricate an evidence graph. Each subclass declares its QG ``code``
    and returns zero or more findings for the supplied context.
    """

    code: ClassVar[str]

    @abstractmethod
    def evaluate(self, context: ContextT) -> list[Finding]:
        """Classify a shared analysis context according to this rule's contract.

        Implementations must keep source locations, confidence, and negative
        conditions grounded in their typed evidence; an empty result represents
        a case that this owner cannot prove violates its rule.

        Args:
            context: Rule-specific facts prepared by the scanner or evaluator.

        Returns:
            Independently attributable findings for this QG code, or an empty
            list when no contract violation is established.
        """
        raise NotImplementedError


def duplicate_rule_owners(source_root: Path) -> dict[str, tuple[str, ...]]:
    """Return duplicate Core QG owners using source-ordered import bindings.

    Imported rule base names must still denote the CoreQualityRule contract at
    the class declaration. Earlier shadowing by another import, assignment or
    local definition invalidates the binding. This is a conservative inventory:
    unknown/dynamic bindings are not treated as verified rule owners.

    Args:
        source_root: Root directory containing production Python sources.

    Returns:
        QG codes with more than one verified, declared class owner.

    Raises:
        ValueError: The supplied root is not a readable source directory.
    """
    if not source_root.is_dir():
        raise ValueError("Core rule source root does not exist: " + str(source_root))
    owners: dict[str, list[str]] = {}
    for source_path in sorted(source_root.rglob("*.py")):
        tree = ast.parse(source_path.read_text(encoding="utf-8"))
        module = source_path.relative_to(source_root).with_suffix("").as_posix()
        direct_names: set[str] = set()
        qualified_names: set[str] = set()
        for statement in tree.body:
            if isinstance(statement, ast.ClassDef) and any(
                _is_core_rule_base(base, direct_names, qualified_names)
                for base in statement.bases
            ):
                code = _declared_rule_code(statement)
                if code is not None:
                    owners.setdefault(code, []).append(
                        module.replace("/", ".") + "." + statement.name
                    )
            _update_rule_import_bindings(statement, direct_names, qualified_names)
    return {
        code: tuple(sorted(owner_names))
        for code, owner_names in sorted(owners.items())
        if len(owner_names) > 1
    }


def _update_rule_import_bindings(
    statement: ast.stmt, direct: set[str], qualified: set[str]
) -> None:
    """Update known Core rule imports in Python module execution order."""
    if isinstance(statement, (ast.ImportFrom, ast.Import)):
        for name in _bound_import_names(statement):
            direct.discard(name)
            qualified.difference_update(
                {value for value in qualified if value.split(".", 1)[0] == name}
            )
        if isinstance(statement, ast.ImportFrom) and (
            (statement.level > 0 and statement.module == "core_rule_contract")
            or (
                statement.level == 0
                and statement.module == "runtime.src.core_rule_contract"
            )
        ):
            for alias in statement.names:
                if alias.name == "CoreQualityRule":
                    direct.add(alias.asname or alias.name)
        elif isinstance(statement, ast.Import):
            for alias in statement.names:
                if alias.name == "runtime.src.core_rule_contract":
                    qualified.add(
                        (alias.asname or alias.name + ".src.core_rule_contract")
                        + ".CoreQualityRule"
                    )
        return
    bound = _module_assigned_names(statement)
    for name in bound:
        direct.discard(name)
        qualified.difference_update(
            {value for value in qualified if value.split(".", 1)[0] == name}
        )


def _bound_import_names(statement: ast.Import | ast.ImportFrom) -> set[str]:
    """Return names bound by an import at the current module scope."""
    return {alias.asname or alias.name.split(".")[0] for alias in statement.names}


def _module_assigned_names(statement: ast.stmt) -> set[str]:
    """Collect source-ordered module bindings that shadow imported rule bases."""
    if isinstance(statement, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
        return {statement.name}
    if isinstance(statement, ast.Assign):
        targets = statement.targets
    elif isinstance(statement, (ast.AnnAssign, ast.AugAssign, ast.NamedExpr)):
        targets = [statement.target]
    elif isinstance(statement, (ast.For, ast.AsyncFor)):
        targets = [statement.target]
    else:
        return set()
    return {
        node.id
        for target in targets
        for node in ast.walk(target)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)
    }


def _is_core_rule_base(
    base: ast.expr, direct_names: set[str], qualified_names: set[str]
) -> bool:
    """Check that a rule base refers to the imported production contract."""
    if isinstance(base, ast.Subscript):
        base = base.value
    if isinstance(base, ast.Name):
        return base.id in direct_names
    parts: list[str] = []
    while isinstance(base, ast.Attribute):
        parts.append(base.attr)
        base = base.value
    if isinstance(base, ast.Name):
        parts.append(base.id)
    return ".".join(reversed(parts)) in qualified_names


def _declared_rule_code(node: ast.ClassDef) -> str | None:
    """Extract one literal ``code`` declaration from a Core rule class."""
    for statement in node.body:
        target = (
            statement.targets[0]
            if isinstance(statement, ast.Assign) and len(statement.targets) == 1
            else statement.target
            if isinstance(statement, ast.AnnAssign)
            else None
        )
        value = (
            statement.value
            if isinstance(statement, (ast.Assign, ast.AnnAssign))
            else None
        )
        if (
            isinstance(target, ast.Name)
            and target.id == "code"
            and isinstance(value, ast.Constant)
            and isinstance(value.value, str)
        ):
            return value.value
    return None
