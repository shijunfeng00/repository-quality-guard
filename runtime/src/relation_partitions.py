"""Persist module-level answers and invalidate old and new dependents together."""

from __future__ import annotations

import ast
import hashlib
from collections import defaultdict, deque
from pathlib import Path

from .analysis_snapshot import (
    RepositoryAnalysisSnapshot,
    PYTHON_PARSER_IDENTITY,
)
from .config import private_cache_directory
from .local_material import (
    load_local_material,
    save_local_material,
    local_rule_revision,
)
from .python_import_resolution import python_module_name


class RelationPartitions:
    """Only reuse resolutions inside a previously inspected dependency closure.

    Each lookup can read its own module, an imported namespace, or a re-export
    from one of those namespaces. Keep missing names as dependencies too.
    Namespace collisions invalidate all providers sharing that name.
    """

    def __init__(
        self,
        snapshot: RepositoryAnalysisSnapshot,
        layer: str,
        *,
        extra_owners: tuple[str, ...] = (),
        extra_identity: tuple = (),
    ):
        """Bind this repository and resolver version to one layer of module answers."""
        origin = hashlib.sha256(str(snapshot.root).encode()).hexdigest()
        self.file = private_cache_directory(Path("relation-index-v1") / layer) / (
            origin + ".bin"
        )
        self.revision = local_rule_revision(
            (
                "relation_partitions",
                "relation_graph",
                "python_import_resolution",
                "lexical_scope_facts",
                "ast_utils",
                "source_call_contracts",
                "typed_receiver_graph",
                *extra_owners,
            )
        )
        if extra_identity:
            self.revision = (self.revision, extra_identity)
        self.owners = {path: python_module_name(path) for path in snapshot.paths}
        self.keys = {}
        self.dependencies = defaultdict(set)
        self.answers = {}
        self.impacted = set()
        self.enabled = all(
            unit.tree is None or unit.expressions is not None
            for unit in snapshot.units.values()
        )
        for path, module in self.owners.items():
            unit = snapshot.units[path]
            self.keys[path] = hashlib.sha256(
                PYTHON_PARSER_IDENTITY + unit.source.encode()
            ).digest()
            self.dependencies[module].add(module)
            # A new package member can shadow an earlier attribute binding.
            if "." in module:
                self.dependencies[module.split(".", 1)[0]].add(module)

    def add_import(self, module: str, target: str) -> None:
        """Register prefixes including unresolved modules and package roots.

        Args:
            module: Module whose names depend on the import.
            target: Dotted namespace, including a possibly missing final component.
        Returns:
            None. Each prefix becomes a dependency.
        """
        while target:
            self.dependencies[module].add(target)
            target = target.rpartition(".")[0]
        if module:
            self.dependencies[module].add("")

    def read_call_imports(self, snapshot: RepositoryAnalysisSnapshot) -> None:
        """Mirror the source-call rule's top-level absolute import read set.

        Args:
            snapshot: Immutable parsed modules used by the source-call checker.
        Returns:
            None. Registers imported names before computing reverse impact.
        """
        for path, module in self.owners.items():
            tree = snapshot.units[path].tree
            if tree is None:
                continue
            for statement in tree.body:
                if isinstance(statement, ast.ImportFrom) and not statement.level:
                    self.add_import(module, statement.module or "")
                    continue
                if isinstance(statement, ast.Import):
                    for alias in statement.names:
                        self.add_import(module, alias.name)

    def load(self) -> None:
        """Compute the transitive reverse closure before retiring old edges.

        Returns:
            None. Only unaffected answers survive in the in-memory index.
        """
        previous, dependencies, values = {}, {}, {}
        if self.enabled:
            stored = load_local_material(self.file)
            if stored is not None and stored[0] == self.revision:
                previous, dependencies, values = stored[1:]
        reverse = defaultdict(set)
        for graph in (dependencies, self.dependencies):
            for owner, targets in graph.items():
                for target in targets:
                    reverse[target].add(owner)
        dirty = {
            python_module_name(path)
            for path in previous.keys() | self.keys.keys()
            if previous.get(path) != self.keys.get(path)
        }
        dirty.update(
            module
            for module in dependencies.keys() | self.dependencies.keys()
            if dependencies.get(module) != self.dependencies.get(module)
        )
        pending = deque(dirty)
        while pending:
            module = pending.popleft()
            for consumer in reverse[module] - dirty:
                dirty.add(consumer)
                pending.append(consumer)
        self.impacted = dirty
        self.answers = {
            module: rows
            for module, rows in values.items()
            if module not in dirty and module in self.dependencies
        }

    def save(self) -> None:
        """Atomically replace this owner's index after all lookups succeeded.

        Returns:
            None. Unsupported snapshots leave the previous cache untouched.
        """
        if self.enabled:
            save_local_material(
                self.file,
                (self.revision, self.keys, dict(self.dependencies), self.answers),
            )
