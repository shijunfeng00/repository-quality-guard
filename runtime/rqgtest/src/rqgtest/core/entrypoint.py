"""Verify the execution identity of a Case entry without invoking it."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import partial
from inspect import getattr_static
from pathlib import Path
import sys
from types import (
    BuiltinFunctionType,
    FunctionType,
    MethodType,
    ModuleType,
    WrapperDescriptorType,
)

_TEST_ROOTS: ContextVar[tuple[Path, ...]] = ContextVar(
    "rqgtest_entry_test_roots", default=()
)
_MISSING = object()


class TestEntrypointError(ValueError):
    """The Case entry is defined in test source.

    The runner records the concrete source path and excludes the target call.
    """


class UnverifiedEntrypointError(ValueError):
    """The source of the Case entry could not be established.

    The diagnostic records incomplete evidence for the selected check.
    """


@contextmanager
def check_production_entries(roots: tuple[Path, ...]) -> Iterator[None]:
    """Select source validation for a single Case execution.

    Args:
        roots: All resolved source roots that are forbidden as Case entrypoints.

    Yields:
        Control to the Case runner with the selected scope in effect.
    """
    token = _TEST_ROOTS.set(roots)
    try:
        yield
    finally:
        _TEST_ROOTS.reset(token)


def _source_path(filename: object) -> Path | None:
    """Resolve an existing source path without trusting synthetic filenames."""
    if not isinstance(filename, str) or not filename or filename.startswith("<"):
        return None
    try:
        path = Path(filename).resolve(strict=True)
        return path if path.is_file() else None
    except (OSError, RuntimeError, ValueError):
        return None


def _class_source(cls: type) -> Path | None:
    """Locate a class through its already loaded defining module."""
    name = getattr_static(cls, "__module__", None)
    module = sys.modules.get(name) if type(name) is str else None
    if not issubclass(type(module), ModuleType):
        return None
    return _source_path(getattr_static(module, "__file__", None))


def _class_operations(cls: type, names: tuple[str, ...]) -> tuple[object, ...]:
    """Read Python implementations of construction slots without binding them."""
    operations = []
    for name in names:
        method = getattr_static(cls, name, None)
        if type(method) in (staticmethod, classmethod):
            method = method.__func__
        if type(method) not in (BuiltinFunctionType, WrapperDescriptorType):
            operations.append(method)
    return tuple(operations)


def _wrapped(entry: object) -> tuple[object, ...]:
    """Read wrapper metadata without invoking a dynamic attribute or descriptor."""
    wrapped = getattr_static(entry, "__wrapped__", _MISSING)
    return () if wrapped is _MISSING else (wrapped,)


def _entry_evidence(entry: object) -> tuple[Path | None, tuple[object, ...], bool]:
    """Return source, referenced callable identities, and whether source is required."""
    kind = type(entry)
    if kind is FunctionType:
        # wraps can overwrite __module__ and __qualname__; it cannot change
        # the code filename of the wrapper that would actually run.
        return _source_path(entry.__code__.co_filename), _wrapped(entry), True
    if kind is MethodType:
        return None, (entry.__func__,), False
    if kind is partial:
        return None, (entry.func, *_wrapped(entry)), False
    if issubclass(kind, type):
        operations = _class_operations(kind, ("__call__",))
        operations += _class_operations(entry, ("__new__", "__init__"))
        return _class_source(entry), (*operations, *_wrapped(entry)), True
    if kind in (BuiltinFunctionType, WrapperDescriptorType):
        return None, (), True
    if callable(entry):
        operation = getattr_static(kind, "__call__", None)
        if type(operation) in (staticmethod, classmethod):
            operation = operation.__func__
        if issubclass(kind, partial) and operation is partial.__call__:
            operation = partial.func.__get__(entry)
        return _class_source(kind), (operation, *_wrapped(entry)), True
    return None, (), True


def validate_production_entry(entry: object) -> None:
    """Check the callable and its transparent wrappers before sample execution.

    Args:
        entry: The actual object returned by the Case getter.

    Returns:
        None for a proven production entry, or when the check is disabled.

    Raises:
        TestEntrypointError: A definition belongs to one of the configured test source roots.
        UnverifiedEntrypointError: Callable source or wrapper identity is incomplete.
    """
    roots = _TEST_ROOTS.get()
    if not roots:
        return
    pending = [(entry, False)]
    active: set[int] = set()
    visited: set[int] = set()
    unknown = None
    while pending:
        current, exiting = pending.pop()
        identity = id(current)
        if exiting:
            active.remove(identity)
            visited.add(identity)
            continue
        if identity in active:
            unknown = "callable identity chain is cyclic"
            continue
        if identity in visited:
            continue
        source, references, requires_source = _entry_evidence(current)
        if source is not None:
            for root in roots:
                if source.is_relative_to(root):
                    raise TestEntrypointError(
                        f"get_enterpoint() resolves to test source: {source.relative_to(root)}"
                        f" (test root: {root})"
                    )
        if requires_source and source is None and unknown is None:
            unknown = "no verifiable source path for a callable in the identity chain"
        active.add(identity)
        pending.append((current, True))
        pending.extend((reference, False) for reference in reversed(references))
    if unknown is not None:
        raise UnverifiedEntrypointError(
            f"get_enterpoint() origin unverified: {unknown}"
        )
