"""Maintain QG021 results at the existing body-fingerprint boundary."""

from dataclasses import asdict, replace
from pathlib import Path

from .definition_rule_objects import (
    DUPLICATE_BODY_MIN_COUNT,
    DUPLICATE_BODY_MIN_LINES,
    DuplicateBodyRule,
    RepositoryDefinitionContext,
)
from .local_material import (
    load_local_material,
    local_material_path,
    local_rule_revision,
    save_local_material,
)
from .model import Finding


def duplicate_findings(
    context: RepositoryDefinitionContext, root: Path | None
) -> list[Finding]:
    """Reuse only buckets with identical, ordered rule inputs.

    Read the existing definitions in repository order, without touching ASTs.
    Singletons need no persisted result. A rename or deletion can change the
    first member and all remaining evidence even if no function was reparsed.

    Args:
        context: Ordered definitions and existing repository rule inputs.
        root: Repository identity or None to evaluate without persistence.
    Returns:
        Duplicate diagnostics in the original bucket and declaration order.
    """
    rule = DuplicateBodyRule()
    if root is None:
        return rule.evaluate(context)
    revision = local_rule_revision(
        ("duplicate_partitions", "definition_rule_objects", "model")
    )
    address = local_material_path(
        "duplicate-bodies-v1", (revision, str(root), context.config.include_tests)
    )
    stored = load_local_material(address)
    previous = stored[0] if stored and isinstance(stored[0], dict) else {}
    groups = {}
    for item in context.definitions:
        if (
            item.kind in {"function", "method"}
            and item.lines >= DUPLICATE_BODY_MIN_LINES
        ):
            groups.setdefault(item.body_fingerprint, []).append(item)
    result = []
    current = {}
    for key, members in groups.items():
        if len(members) < DUPLICATE_BODY_MIN_COUNT:
            continue
        inputs = tuple(
            (str(d.path), d.line, d.column, d.qualname, d.symbol_id) for d in members
        )
        cached = previous.get(key)
        if cached and cached[0] == inputs:
            current[key] = cached
            result.extend(Finding(**row) for row in cached[1])
        else:
            findings = rule.evaluate(replace(context, definitions=members))
            result.extend(findings)
            current[key] = (inputs, tuple(asdict(item) for item in findings))
    if current != previous:
        save_local_material(address, (current,))
    return result
