"""Cross-snapshot reuse of native call facts for static Python source domains."""

from __future__ import annotations

import ast
import hashlib
from collections import defaultdict
from functools import cached_property
from pathlib import Path

from .trace_cache import TraceCache


def _source_stamp(path):
    """Record file identity before reading; compare after native session verification.

    Args:
        path: Canonical source file.
    Returns:
        Filesystem and mutation stamps, including atomic replacements.
    """
    info = path.stat()
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


class StaticDomain:
    """Index candidate readers and owners for trace invalidation.

    The native analyzer retains authority for actual call resolution.
    """

    def __init__(self, root: Path, files: list[dict]):
        """Read the complete native file list and index both positive and negative dependencies.

        Args:
            root: Verified repository root.
            files: Native declaration coverage for this snapshot.
        Returns:
            None. Ambiguous or dynamic workspaces have no reusable domain.
        """
        self.stamps = {}
        self.hashes = {}
        self.packages = set()
        self.readers = defaultdict(set)
        self.owners = defaultdict(set)
        self.reads = defaultdict(set)
        self.imports = set()
        for item in files:
            path = item["path"]
            source_path = root / path
            if (
                source_path.suffix != ".py"
                or source_path.resolve() != source_path
                or not source_path.is_relative_to(root)
                or not source_path.stem.isidentifier()
            ):
                raise ValueError("open module search path")
            if source_path.name == "__init__.py":
                self.packages.add(path)
            self.stamps[source_path] = _source_stamp(source_path)
            source = source_path.read_bytes()
            self.hashes[path] = hashlib.sha256(source).hexdigest()
            self._index(path, ast.parse(source))
        if any(owner not in self.owners[name] for owner, name in self.imports):
            raise ValueError("external dependency or re-export")

    def confirm(self):
        """Reject concurrent writes, including edits reverted before the final snapshot.

        Returns:
            None if every source remains bound to its original object.
        """
        if any(_source_stamp(path) != stamp for path, stamp in self.stamps.items()):
            raise RuntimeError("Graph 查询期间静态候选文件发生变化，请重试")

    def _index(self, path, tree):
        """Admit only named functions and explicit absolute imports, without rebinding.

        Args:
            path: Relative native file path.
            tree: Current parsed Python module.
        Returns:
            None. Unsupported syntax invalidates the whole candidate index.
        """
        bindings = set()
        calls = set()
        for stmt in tree.body:
            if isinstance(stmt, ast.ImportFrom) and not stmt.level:
                for alias in stmt.names:
                    if alias.asname or alias.name == "*" or alias.name in bindings:
                        raise ValueError("open import scope")
                    self.imports.add(
                        (stmt.module.replace(".", "/") + ".py", alias.name)
                    )
                    bindings.add(alias.name)
                    self.readers[alias.name].add(path)
                continue
            if (
                not isinstance(stmt, ast.FunctionDef)
                or stmt.decorator_list
                or stmt.name in bindings
            ):
                raise ValueError("non-static module")
            bindings.add(stmt.name)
            self.owners[stmt.name].add(path)
            calls.update(self._function_calls(path, stmt))
        if not calls <= bindings:
            raise ValueError("unbound call")

    def _function_calls(self, path, stmt):
        """Collect direct names only, excluding parameters used as dynamic callees.

        Args:
            path: Relative source path.
            stmt: A module-level function definition.
        Returns:
            Set of explicitly named call targets before native resolution.
        """
        calls = set()
        parameters = set()
        for node in ast.walk(stmt):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                self.readers[node.id].add(path)
                self.reads[path].add(node.id)
                continue
            if isinstance(node, ast.arg):
                parameters.add(node.arg)
                continue
            if isinstance(node, ast.Call):
                if not isinstance(node.func, ast.Name):
                    raise ValueError("indirect call")
                calls.add(node.func.id)
                continue
            if isinstance(node, ast.FunctionDef) and node is stmt:
                continue
            if not isinstance(
                node,
                (
                    ast.arguments,
                    ast.Load,
                    ast.Return,
                    ast.Expr,
                    ast.Constant,
                    ast.BinOp,
                    ast.operator,
                    ast.keyword,
                ),
            ):
                raise ValueError("open lexical scope")
        if calls & parameters:
            raise ValueError("parameter-bound call")
        return calls

    def dependencies(self, direction, target):
        """Bind all owners for outgoing names or every possible incoming reader.

        Args:
            direction: Native incoming or outgoing query.
            target: Current declaration.
        Returns:
            Ordered file membership and digests. New and removed readers change this key.
        """
        path = target["source_path"]
        name = target["name"]
        paths = {path} | self.owners[name] | self.packages
        if direction == "incoming":
            paths.update(self.readers[name])
        else:
            for read in self.reads[path]:
                paths.update(self.owners[read])
        return {p: self.hashes[p] for p in sorted(paths)}


class TraceSessionCache(TraceCache):
    """Reuse exact trace responses and independently verified call facts.

    Whole-snapshot lookups run before the dependency index is initialized.
    """

    def __init__(self, root, generation):
        """Keep exact responses and reusable projections in distinct namespaces.

        Args:
            root: Canonical worktree root.
            generation: Source snapshot and resolver context identities.
        Returns:
            None. Publication follows final native snapshot verification.
        """
        snapshot, scope = generation
        super().__init__(root, snapshot + scope)
        self.root = root
        self.facts = TraceCache(root, scope)
        self.declarations = None
        self.validated_domain = None

    def traversal_hint(self, target, direction, depth, budget, snapshot):
        """读取当前目标曾经访问的有界声明清单，用于安排重新查询的顺序。

        Args:
            target: 当前入口的文件和声明标识。
            direction: 原生调用方向。
            depth: 请求深度。
            budget: 请求边数上限。
            snapshot: 当前快照摘要。

        Returns:
            跨快照的调度提示，无法复用时返回空列表。
        """
        doc = self.declarations
        if not doc or doc.get("status") not in ("complete", "partial"):
            return []
        if doc.get("provider_panics") != [] or doc.get("omissions") != []:
            return []
        source = doc.get("source_snapshot", {})
        if source.get("sha256") != snapshot or not source.get("coverage", {}).get(
            "listing_complete"
        ):
            return []
        if self.directory is None or self.path([direction, target]).is_file():
            return []
        if self.domain is not None:
            return []
        key = ["traversal-hint-v1", target, direction, depth, budget]
        hint = self.facts.load(key)
        if (
            not isinstance(hint, dict)
            or not isinstance(hint.get("snapshot"), str)
            or hint["snapshot"] == snapshot
            or not isinstance(hint.get("selectors"), list)
            or not 1 <= len(hint["selectors"]) <= 128
        ):
            return []
        selectors = hint["selectors"]
        if any(
            not isinstance(s, dict)
            or set(s) != {"file", "target_id"}
            or not isinstance(s["file"], str)
            or not isinstance(s["target_id"], str)
            for s in selectors
        ):
            return []
        if len({(s["file"], s["target_id"]) for s in selectors}) != len(selectors):
            return []
        return selectors if selectors[0] == target else []

    def stage_traversal_hint(
        self, target, direction, depth, budget, snapshot, selectors
    ):
        """暂存已访问目标，在会话完成快照复核后发布。

        Args:
            target: 当前入口的文件和声明标识。
            direction: 原生调用方向。
            depth: 请求深度。
            budget: 请求边数上限。
            snapshot: 当前快照摘要。
            selectors: 实际遍历到的目标。

        Returns:
            无返回值。
        """
        if 1 <= len(selectors) <= 128 and self.directory is not None:
            self.facts.stage(
                ["traversal-hint-v1", target, direction, depth, budget],
                {"snapshot": snapshot, "selectors": selectors},
            )

    @cached_property
    def domain(self):
        """Construct the index only on a frontier miss, never on an unchanged hot trace.

        Returns:
            Static candidate domain or None for unsupported or incomplete workspaces.
        """
        doc = self.declarations
        if (
            not doc
            or doc["status"] != "complete"
            or doc.get("workspace", {}).get("declaration_filter")
            or doc["provider_panics"]
            or doc["omissions"]
        ):
            return None
        provider = doc["provider_run"]
        if (
            not provider.get("sha256")
            or provider.get("semantic_model_sha256")
            or provider["language_manifest"] != ["Python"]
            or provider["store"]["mode"] != "persistent"
            or not doc["source_snapshot"]["coverage"]["listing_complete"]
            or len(doc["files"]) != doc["source_snapshot"]["files"]
            or any(
                f["status"] != "complete" or f["language"] != "python"
                for f in doc["files"]
            )
        ):
            return None
        try:
            self.validated_domain = StaticDomain(self.root, doc["files"])
            return self.validated_domain
        except (OSError, SyntaxError, ValueError, RecursionError):
            return None

    @cached_property
    def targets(self):
        """Map the current native declaration identities to callable selectors.

        Returns:
            Module function declarations keyed by native ID and path.
        """
        return {
            (d["source_path"], d["declaration_id"]): d
            for d in self.declarations["declarations"]
            if d["kind"] == "function" and not d["synthetic"]
        }

    def _key(self, direction, selector):
        """Identify this frontier's complete static read domain.

        Args:
            direction: Native calls direction.
            selector: Query file and declaration ID.
        Returns:
            Bound selector or None for an unproved scope.
        """
        if self.domain is None:
            return None
        target = self.targets.get((selector["file"], selector["target_id"]))
        if target is None:
            return None
        return [
            self.declarations["provider_run"]["sha256"],
            direction,
            target,
            self.domain.dependencies(direction, target),
        ]

    def edge(self, direction, selector):
        """Assemble only BFS facts with current source coverage and the original provider.

        Args:
            direction: Native calls direction.
            selector: Exact native command selector.
        Returns:
            A frontier projection or None on a miss. Never exposed as a full native response.
        """
        exact = self.load([direction, selector])
        if exact is not None:
            return exact
        key = self._key(direction, selector)
        if key is None:
            return None
        projection = self.facts.load(key)
        if projection is None:
            return None
        snapshot = self.declarations["source_snapshot"]
        entry = projection["entry_coverage"][0]
        entry["source_snapshot_sha256"] = snapshot["sha256"]
        entry["written_invocation_coverage"]["source_snapshot_sha256"] = snapshot[
            "sha256"
        ]
        projection["source_snapshot"] = snapshot
        return projection

    def stage_edge(self, direction, selector, doc):
        """Store only local, successful native evidence consumed by trace rendering.

        Args:
            direction: Native calls direction.
            selector: Exact query selector.
            doc: Validated original document for one declaration.
        Returns:
            None. Unknown runtime entry remains open even for complete written references.
        """
        key = self._key(direction, selector)
        if key is None or not self._eligible(doc, key):
            return
        fields = (
            "schema",
            "targets",
            "calls",
            "diagnostics",
            "query",
            "entry_coverage",
            "target_coverage",
            "status",
            "direction",
            "provider_run",
            "omissions",
        )
        projection = {k: doc[k] for k in fields}
        entry = dict(doc["entry_coverage"][0])
        written = dict(entry["written_invocation_coverage"])
        del entry["source_snapshot_sha256"], written["source_snapshot_sha256"]
        entry["written_invocation_coverage"] = written
        projection["entry_coverage"] = [entry]
        self.facts.stage(key, projection)

    def _eligible(self, doc, key):
        """Check that native coverage, evidence and producer identity match the read domain.

        Args:
            doc: Original calls result.
            key: Current scope, direction, declaration and static read set.
        Returns:
            True only if the projected facts have an exhaustive static dependency bound.
        """
        _, direction, target, dependencies = key
        provider = doc["provider_run"]
        current = self.declarations["provider_run"]
        if (
            doc["source_snapshot"] != self.declarations["source_snapshot"]
            or any(
                provider[k] != v
                for k, v in current.items()
                if k not in {"query_scope", "termination", "budget", "sha256"}
            )
            or doc["targets"] != [target]
            or doc["omissions"]
            or doc["provider_panics"]
            or doc["workspace"]["has_coverage_gaps"]
            or len(doc["entry_coverage"]) != 1
        ):
            return False
        entry = doc["entry_coverage"][0]
        written = entry["written_invocation_coverage"]
        if direction == "incoming":
            if written["status"] != "complete" or provider["termination"] not in (
                {"status": "complete"},
                {
                    "status": "partial",
                    "reason": "caller_inventory_incomplete_or_unknown",
                },
            ):
                return False
        elif provider["termination"] != {"status": "complete"}:
            return False
        if (
            entry["declaration_id"] != target["declaration_id"]
            or entry["source_snapshot_sha256"] != doc["source_snapshot"]["sha256"]
            or written["source_snapshot_sha256"] != doc["source_snapshot"]["sha256"]
            or written["target_source_sha256"] != dependencies[target["source_path"]]
            or entry["source_sha256"] != dependencies[target["source_path"]]
        ):
            return False
        return all(
            site["proof"] == "proven"
            and site["source_path"] in dependencies
            and site["source_sha256"] == dependencies[site["source_path"]]
            and site["callee"]["source_path"] in dependencies
            for site in doc["calls"]
        )

    def commit(self):
        """Publish both stores only after verification.

        Returns:
            None.
        """
        if self.validated_domain is not None:
            self.validated_domain.confirm()
        super().commit()
        self.facts.commit()
