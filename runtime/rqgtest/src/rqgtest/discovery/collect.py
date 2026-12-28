"""Discover a complete test root using fixed naming and inheritance contracts."""

from __future__ import annotations
import ast
import hashlib
import importlib.util
from pathlib import Path
import symtable
import sys
from ..core.case import TestCase, StatefulTestCase, collect_case_types

_ROOTS = (TestCase, StatefulTestCase)
_ALLOWED = {"get_enterpoint", "get_input_data", "get_output_data", "equals", "__init__"}
# Source files below data-only roots are never imported as executable test modules.
_DATA_DIRS = frozenset({"cases"})
_LOADER_BASES = frozenset(
    {
        "DataLoader",
        "JSONDataLoader",
        "JSONLDataLoader",
        "CSVDataLoader",
        "PickleDataLoader",
    }
)


def _inspect_module(path: Path) -> set[str]:
    """Validate one test module's top-level layout without importing it.
    Args:
        path: Python source file expected to contain direct Case classes.

    Returns:
        Names of concrete Case classes declared in the module.

    Raises:
        SyntaxError: The source cannot be parsed.
        ValueError: The module contains unsupported top-level declarations.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names = set()
    loader_count = 0
    loader_bases = _imported_loader_bases(tree)
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        if (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            continue
        if (
            isinstance(node, ast.ClassDef)
            and len(node.bases) == 1
            and isinstance(node.bases[0], ast.Name)
            and node.bases[0].id in loader_bases
        ):
            loader_count += 1
            if loader_count > 1:
                raise ValueError(
                    f"At most one local DataLoader subclass per test module: {path}"
                )
            continue
        if (
            isinstance(node, ast.ClassDef)
            and len(node.bases) == 1
            and isinstance(node.bases[0], ast.Name)
            and node.bases[0].id in {r.__name__ for r in _ROOTS}
        ):
            names.add(node.name)
            if not node.name.endswith("Case"):
                raise ValueError(f"Case name must end with Case: {path}:{node.lineno}")
            for member in node.body:
                if isinstance(member, ast.FunctionDef) and member.name in _ALLOWED:
                    continue
                if (
                    isinstance(member, ast.Expr)
                    and isinstance(member.value, ast.Constant)
                    and isinstance(member.value.value, str)
                ):
                    continue
                raise ValueError(f"Nonstandard Case member: {path}:{member.lineno}")
            continue
        raise ValueError(
            f"Test root may contain only imports and direct Cases: {path}:{node.lineno}"
        )
    if not names and not loader_count:
        raise ValueError(f"No direct Case or DataLoader in {path}")
    return names


def _imported_loader_bases(tree: ast.Module) -> set[str]:
    """Collect recognized DataLoader names imported by a parsed module.
    Args:
        tree: Parsed test-module syntax tree.

    Returns:
        Local names that refer to built-in rqgtest loader classes.
    """
    bases: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module in (
            "rqgtest",
            "rqgtest.data.loader",
        ):
            bases.update(
                alias.asname or alias.name
                for alias in node.names
                if alias.name in _LOADER_BASES
            )
    return bases


def _inspect_dataloader_module(path: Path) -> None:
    """Require one actual built-in DataLoader descendant, without module helpers.

    A loader module may contain imports and one Loader class, but no free
    functions, executable module assignments, or TestCase declarations.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    imported_bases = _imported_loader_bases(tree)
    classes: list[ast.ClassDef] = []
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            continue
        if isinstance(node, ast.Import):
            continue
        if (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            continue
        if isinstance(node, ast.ClassDef):
            classes.append(node)
            continue
        raise ValueError(
            f"DataLoader module may contain only imports and one class: {path}:{node.lineno}"
        )
    if len(classes) != 1:
        raise ValueError(f"Exactly one DataLoader subclass required: {path}")
    cls = classes[0]
    if (
        len(cls.bases) != 1
        or not isinstance(cls.bases[0], ast.Name)
        or cls.bases[0].id not in imported_bases
    ):
        raise ValueError(
            f"DataLoader subclass must directly extend an imported standard loader: {path}:{cls.lineno}"
        )


def _is_data_file(path: Path, root: Path) -> bool:
    """Identify data-only roots that discovery must not import as test modules.
    Args:
        path: Candidate file beneath the configured test root.
        root: Root used to interpret the candidate's relative directory.

    Returns:
        True when the first relative directory is reserved for test data.
    """
    return path.relative_to(root).parts[0] in _DATA_DIRS


def _is_loader_file(path: Path, root: Path) -> bool:
    """Identify loader modules that use their restricted discovery contract.
    Args:
        path: Candidate file beneath the configured test root.
        root: Root used to interpret the candidate's relative directory.

    Returns:
        True when the file is in the dedicated ``dataloaders`` directory.
    """
    return path.relative_to(root).parts[0] == "dataloaders"


def _helper_import_bindings(tree: ast.Module) -> dict[str, set[str | None]]:
    """Collect import provenance without certifying imports in dynamic suites.

    Args:
        tree: Parsed auxiliary Python module.

    Returns:
        All observed import origins per local name, with None marking ambiguity.
    """
    bindings: dict[str, set[str | None]] = {}
    direct_imports = set(tree.body)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.asname or alias.name.split(".")[0]
                origin = (
                    (alias.name if alias.asname else name)
                    if node in direct_imports
                    else None
                )
                bindings.setdefault(name, set()).add(origin)
        elif isinstance(node, ast.ImportFrom):
            module = node.module if node in direct_imports and node.level == 0 else None
            for alias in node.names:
                name = alias.asname or alias.name
                origin = f"{module}.{alias.name}" if module else None
                bindings.setdefault(name, set()).add(origin)
    return bindings


def _inspect_helper(path: Path) -> None:
    """Identify direct Case declarations without executing auxiliary source.

    Args:
        path: Auxiliary Python source under the configured test root.

    Returns:
        None after checking its statically identifiable declarations.

    Raises:
        ValueError: A Case using a proven framework base is in an auxiliary file.
    """
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))
    imports = _helper_import_bindings(tree)
    if not imports or "*" in imports:
        return
    symbols = symtable.symtable(source, str(path), "exec")
    roots = {
        f"{module}.{case.__name__}"
        for module in ("rqgtest", "rqgtest.core.case")
        for case in _ROOTS
    }
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        for base in node.bases:
            name, dot, attribute = ast.unparse(base).partition(".")
            origins = imports.get(name, set())
            if len(origins) != 1:
                continue
            origin = next(iter(origins))
            if origin is None:
                continue
            binding = symbols.lookup(name)
            if (
                binding.is_imported()
                and not binding.is_assigned()
                and origin + dot + attribute in roots
            ):
                raise ValueError(
                    f"Case declaration in non-test module: {path}:{node.lineno}"
                )


def discover(root: Path, *, selected_files: tuple[Path, ...] | None = None):
    """Validate and import Case modules under a test root.
    Args:
        root: Directory containing test modules and any permitted package markers.
        selected_files: Optional exact module paths to import. Each selected file
            is validated with the same top-level Case contract.

    Returns:
        A pair containing ordered ``(module::Case, instance)`` entries and
        SHA-256 hashes keyed by root-relative module path.

    Raises:
        ValueError: The root, selected files, module declarations, or discovered
            Case set violates the test layout contract.
        SyntaxError: A selected Python source file cannot be parsed.
        ImportError: A discovered module cannot be loaded.
    """
    if not root.is_dir():
        raise ValueError(f"Test root missing: {root}")
    # Targeted discovery imports only selected modules, retaining full
    # validation for every selected module. Full runs validate the whole root.
    # Full discovery validates all loader modules, even when no Case imports
    # them. Selected discovery retains its existing isolation semantics.
    if selected_files is not None:
        if not selected_files:
            raise ValueError("Selected test files may not be empty")
        modules = sorted({path.resolve() for path in selected_files})
        resolved_root = root.resolve()
        for path in modules:
            if (
                not path.is_relative_to(resolved_root)
                or not path.is_file()
                or not path.name.startswith("test_")
                or path.suffix != ".py"
                or _is_loader_file(path, root)
                or _is_data_file(path, root)
            ):
                raise ValueError(f"Invalid selected test module: {path}")
        markers = {
            parent / "__init__.py"
            for path in modules
            for parent in path.parents
            if parent.is_relative_to(resolved_root)
        }
    else:
        modules = []
        markers = set()
        for path in sorted(root.rglob("*.py")):
            if _is_data_file(path, root):
                continue
            if path.name == "__init__.py":
                markers.add(path)
            elif _is_loader_file(path, root):
                _inspect_dataloader_module(path)
            elif path.name.startswith("test_"):
                modules.append(path)
            else:
                _inspect_helper(path)
    if not modules:
        raise ValueError(f"No Python test cases in {root}")
    for marker in sorted(markers):
        if marker.is_file() and marker.read_text(encoding="utf-8").strip():
            raise ValueError(
                f"Executable package marker forbidden in test root: {marker}"
            )
    # Import the project-specific loader package through its test root.
    # This supports `from dataloaders.foo import FooLoader` on every platform.
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    cases = []
    hashes = {}
    for index, path in enumerate(modules):
        if not path.name.startswith("test_"):
            raise ValueError(f"Non-test Python module in test root: {path}")
        names = _inspect_module(path)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        hashes[path.relative_to(root).as_posix()] = digest
        spec = importlib.util.spec_from_file_location(f"rqgtest_case_{index}", path)
        if spec is None or spec.loader is None:
            raise ImportError(f"Cannot load test source {path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        with collect_case_types(spec.name) as registered:
            spec.loader.exec_module(module)
        if names != registered.keys():
            raise ValueError(f"Case declarations differ from registered leaves: {path}")
        for name in sorted(names):
            cls = registered[name]
            case = cls()
            cases.append((f"{path.relative_to(root)}::{cls.__name__}", case))
    if not cases:
        raise ValueError("No test cases discovered")
    return cases, hashes
