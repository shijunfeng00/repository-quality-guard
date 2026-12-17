"""Closed public Case contract: metadata comes only from the base constructor."""

from __future__ import annotations

from abc import ABC, ABCMeta, abstractmethod
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Literal


class Outcome(Enum):
    """Expected observable result of a production invocation.
    RETURN records a returned value as the observation. EXCEPTION records a
    raised exception as the observation for comparison with the oracle.
    """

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
        """Reject scheduling modes that the runner does not implement.

        Returns:
            None after validation succeeds.

        Raises:
            ValueError: The process field is neither ``pool`` nor ``main``.
        """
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
        """Create a concrete Case leaf and register it during module discovery.
        Args:
            mcls: Metaclass constructing the Case type.
            name: Class declaration name.
            bases: Direct base classes from the class statement.
            namespace: Class attributes and methods being defined.
            kwargs: Metaclass options forwarded to ``ABCMeta``.

        Returns:
            The validated class object.

        Raises:
            TypeError: The class violates the direct-leaf or abstract-method contract.
        """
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
    """Store validated execution policy without adding value equality to Cases.
    The metadata is frozen separately so concrete Case equality retains normal
    object identity semantics.
    """

    type: Outcome
    config: CaseConfig


class ITestCase(_CaseMetadata, ABC, metaclass=_DirectLeafMeta):
    """Sole abstract contract, including immutable execution metadata.
    Concrete cases inherit directly from TestCase or StatefulTestCase and
    provide an invocation target, inputs, an independent oracle, and comparison.
    """

    __slots__ = ()

    def __init__(
        self, *, type: Outcome = Outcome.RETURN, config: CaseConfig | None = None
    ) -> None:
        """Initialize immutable outcome and scheduling metadata.
        Args:
            type: Whether the oracle expects a returned value or raised exception.
            config: Optional process scheduling policy, defaulting to the pool.

        Returns:
            None. The instance stores the supplied constructor arguments.

        Raises:
            TypeError: Either metadata value has an unsupported type.
        """
        if not isinstance(type, Outcome):
            raise TypeError("Case type must be Outcome.RETURN or Outcome.EXCEPTION")
        if config is not None and not isinstance(config, CaseConfig):
            raise TypeError("Case config must be CaseConfig or None")
        super().__init__(type, config or CaseConfig())

    def __setattr__(self, name: str, value: object) -> None:
        """Prevent mutation of Case metadata and instance state.
        Args:
            name: Attribute whose assignment was attempted.
            value: Proposed attribute value.

        Returns:
            Never returns normally. Assignment raises AttributeError.

        Raises:
            AttributeError: Case objects are immutable after construction.
        """
        raise AttributeError(
            "Case metadata and state are immutable; use super().__init__"
        )

    @abstractmethod
    def get_enterpoint(self) -> Callable[..., Any]:
        """Return the production callable or class without invoking it.
        Returns:
            The callable that receives each input sample.
        """

    @abstractmethod
    def get_input_data(self) -> Any:
        """Return one invocation or the case's invocation sequence.
        Returns:
            A direct invocation tuple, an iterable of invocation tuples, or the
            ordered iterable consumed by StatefulTestCase.
        """

    @abstractmethod
    def get_output_data(self) -> Any:
        """Provide independently determined expected outputs or exceptions.
        Returns:
            One oracle value, or an iterable aligned with the input samples.
        """

    @abstractmethod
    def equals(self, expected: Any, actual: Any) -> bool:
        """Compare an oracle with one production observation.
        Args:
            expected: Independently specified value or expected exception.
            actual: Value returned or exception raised by the production callable.

        Returns:
            True when this observation satisfies the oracle.
        """


class TestCase(ITestCase):
    """Execute independent inputs and compare each with its own oracle.
    A class or constructor can be the entry point like any other callable. Each
    sample is invoked independently without retaining instance state.
    """


class StatefulTestCase(ITestCase):
    """Execute an ordered input sequence while retaining the production state.

    For unbound instance methods, each (receiver, args[, kwargs]) row executes the method
    on the supplied receiver with a matching oracle. For class/factory targets,
    a leading (args, kwargs) constructs state, followed by ordered
    (method_or_None, args, kwargs) steps with independent oracles.
    """
