"""Closed public Case contract: metadata comes only from the base constructor."""

from __future__ import annotations

from abc import ABC, ABCMeta, abstractmethod
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Literal


class Outcome(Enum):
    """Expected observable result of a production invocation."""

    RETURN = "return"
    EXCEPTION = "exception"


@dataclass(frozen=True, slots=True)
class CaseConfig:
    """Scheduling policy; the runner owns processes and execution.

    pool: execute on the shared, CPU-sized process pool (the default).
    main: execute in the coordinator process when process locality is required.
    """

    process: Literal["pool", "main"] = "pool"

    def __post_init__(self) -> None:
        if self.process not in ("pool", "main"):
            raise ValueError("CaseConfig.process must be 'pool' or 'main'")


_REGISTRATION = ContextVar("case_registration", default=None)


@contextmanager
def collect_case_types(module_name: str):
    """Register concrete leaves during one test module import.

    Args:
        module_name: Import identity assigned by discovery. Nested imports are excluded.

    Yields:
        Local classes keyed by declaration name. The prior registry is restored on failure.
    """
    classes = {}
    token = _REGISTRATION.set((module_name, classes))
    try:
        yield classes
    finally:
        _REGISTRATION.reset(token)


class _DirectLeafMeta(ABCMeta):
    """Only the two public Case roots may directly implement ITestCase.

    User Case definitions must be concrete direct leaves of either root.
    The root interface is not a user-extensible third Case category.
    """

    def __new__(mcls, name, bases, namespace, **kwargs):
        result = super().__new__(mcls, name, bases, namespace, **kwargs)
        if result.__module__ == __name__ and name == "ITestCase":
            return result
        if (
            result.__module__ == __name__
            and name in ("TestCase", "StatefulTestCase")
            and bases == (ITestCase,)
        ):
            return result
        if len(bases) != 1 or bases[0] not in (TestCase, StatefulTestCase):
            raise TypeError(
                "Case must directly inherit TestCase or StatefulTestCase; "
                "direct ITestCase inheritance is reserved for the two standard roots"
            )
        if result.__abstractmethods__:
            raise TypeError("Case must implement all four abstract methods")
        registration = _REGISTRATION.get()
        if registration is not None and registration[0] == result.__module__:
            registration[1][name] = result
        return result


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class _CaseMetadata:
    """Store validated execution policy without adding value equality to Cases."""

    type: Outcome
    config: CaseConfig


class ITestCase(_CaseMetadata, ABC, metaclass=_DirectLeafMeta):
    """Sole abstract contract, including immutable execution metadata."""

    __slots__ = ()

    def __init__(
        self, *, type: Outcome = Outcome.RETURN, config: CaseConfig | None = None
    ) -> None:
        if not isinstance(type, Outcome):
            raise TypeError("Case type must be Outcome.RETURN or Outcome.EXCEPTION")
        if config is not None and not isinstance(config, CaseConfig):
            raise TypeError("Case config must be CaseConfig or None")
        super().__init__(type, config or CaseConfig())

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError(
            "Case metadata and state are immutable; use super().__init__"
        )

    @abstractmethod
    def get_enterpoint(self) -> Callable[..., Any]:
        """Return the real production callable or class, without invoking it."""

    @abstractmethod
    def get_input_data(self) -> Any:
        """Return an invocation or iterable of independent/ordered invocations."""

    @abstractmethod
    def get_output_data(self) -> Any:
        """Provide independently determined expected outputs or exceptions."""

    @abstractmethod
    def equals(self, expected: Any, actual: Any) -> bool:
        """Compare each independently specified oracle with one observation."""


class TestCase(ITestCase):
    """Execute independent inputs; classes/constructors are normal callables."""


class StatefulTestCase(ITestCase):
    """Execute an ordered input sequence while retaining the production state.

    For unbound instance methods, each (receiver, args[, kwargs]) row executes the method
    on the supplied receiver with a matching oracle. For class/factory targets,
    a leading (args, kwargs) constructs state, followed by ordered
    (method_or_None, args, kwargs) steps with independent oracles.
    """
