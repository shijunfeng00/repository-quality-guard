"""Single owner of invocation and comparison. No user-written runner is needed."""

from __future__ import annotations
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
import asyncio
import inspect
from itertools import chain
from .case import ITestCase, TestCase, StatefulTestCase, Outcome
from .entrypoint import validate_production_entry
from .result import SampleResult, BatchResult, TestRunFailure
from ..data.loader import DataLoader

_MISSING = object()


class PartialCaseError(RuntimeError):
    """Retain already observed samples if an input/oracle iterator breaks.

    The runner reports them before recording the iterator failure.
    """

    def __init__(self, label, source, cause, samples):
        """Snapshot finished samples together with the failing iterator identity.

        Args:
            label: Public case label.
            source: Input or oracle iterator.
            cause: Exception raised while advancing the iterator.
            samples: Earlier observations in execution order.

        Returns:
            None. The immutable sample sequence stays attached to this error.
        """
        self.samples = tuple(samples)
        super().__init__(f"{label}: {source} iterator {type(cause).__name__}: {cause}")


# Retain the original exception identity for SDK clients.
_PartialCaseError = PartialCaseError


def _safe_next(iterator, label, source, samples):
    """Advance an input or oracle iterator while retaining prior observations.
    Args:
        iterator: Iterator whose next value is requested.
        label: Public Case identity used in error reporting.
        source: Whether the iterator supplies input or oracle rows.
        samples: Samples completed before this iterator step.

    Returns:
        The next item, or a private sentinel at ordinary end-of-stream.

    Raises:
        PartialCaseError: Advancing the iterator raised an exception.
    """
    try:
        return next(iterator, _MISSING)
    except Exception as exc:
        raise PartialCaseError(label, source, exc, samples) from exc


def _await_observation(value, loop=None):
    """Resolve an awaitable observation, reusing the Case event loop when supplied.
    Synchronous observations return directly. Awaitable values run on the provided
    loop or on a temporary loop managed by ``asyncio.run``.
    """
    if not inspect.isawaitable(value):
        return value

    async def observe():
        """Await the supplied observation and return its resolved value.

        Returns:
            The value produced by awaiting the observation.
        """
        return await value

    return (
        asyncio.run(observe()) if loop is None else loop.run_until_complete(observe())
    )


@contextmanager
def _stateful_loop():
    """Keep background tasks available across transitions and close at Case end.
    Yields:
        The event loop shared by initialization and operation observations.
    """
    loop = asyncio.new_event_loop()
    try:
        asyncio.set_event_loop(loop)
        yield loop
    finally:
        pending = asyncio.all_tasks(loop)
        for task in pending:
            task.cancel()
        if pending:
            loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        loop.run_until_complete(loop.shutdown_asyncgens())
        loop.run_until_complete(loop.shutdown_default_executor())
        asyncio.set_event_loop(None)
        loop.close()


def _invocation(value):
    """Normalize positional-only and positional/keyword invocation records.
    Args:
        value: A tuple containing positional arguments, optionally followed by
            a keyword-argument dictionary.

    Returns:
        Positional and keyword arguments as an ``(args, kwargs)`` pair.

    Raises:
        TypeError: The invocation record has an unsupported shape.
    """
    if not isinstance(value, tuple):
        raise TypeError("Each invocation must be (args,) or (args, kwargs)")
    if len(value) == 1 and isinstance(value[0], tuple):
        return value[0], {}
    if len(value) == 2 and isinstance(value[0], tuple) and isinstance(value[1], dict):
        return value
    raise TypeError("Each invocation must be (args,) or (args, kwargs)")


class TestUnit:
    """Final executor for Case invocations and independent oracle comparisons.
    The runner owns scheduling. This class validates each observation and keeps
    stateful transitions on one event loop for the duration of their Case.
    """

    def __init_subclass__(cls, **kwargs):
        """Keep execution semantics fixed at the public TestUnit boundary.
        Args:
            cls: Proposed subclass created by Python's class statement.
            kwargs: Metaclass options accepted by the class declaration.

        Returns:
            Never returns normally. Declaring a subclass raises TypeError.

        Raises:
            TypeError: TestUnit is a final runner class.
        """
        raise TypeError("TestUnit is final; use python -m rqgtest.run")

    @staticmethod
    def run(case: ITestCase, name: str, max_samples: int = 10000) -> list[SampleResult]:
        """Execute a Case and compare every observation with its oracle.
        Args:
            case: Concrete independent or stateful Case instance.
            name: Stable public identity used to label each sample.
            max_samples: Maximum accepted rows in an input/oracle stream.

        Returns:
            Ordered sample results, including FAIL and INVALID outcomes.

        Raises:
            TypeError: The Case, invocation shape, or oracle stream is invalid.
            ValueError: A sample limit is invalid or a stream is empty.
            PartialCaseError: Inputs and oracles end unevenly or iteration fails.
        """
        if not isinstance(case, (TestCase, StatefulTestCase)):
            raise TypeError("Expected a concrete TestCase or StatefulTestCase")
        if not isinstance(max_samples, int) or max_samples < 1:
            raise ValueError("max_samples must be positive")
        entry = case.get_enterpoint()
        if not callable(entry):
            raise TypeError("get_enterpoint() must return a callable")
        validate_production_entry(entry)
        if isinstance(case, StatefulTestCase):
            return TestUnit._stateful(case, entry, name, max_samples)
        inputs = case.get_input_data()
        expected = case.get_output_data()
        if isinstance(inputs, tuple) and (
            (len(inputs) == 1 and isinstance(inputs[0], tuple))
            or (len(inputs) == 2 and isinstance(inputs[1], dict))
        ):
            args, kwargs = _invocation(inputs)
            if isinstance(expected, (Iterator, DataLoader)):
                raise TypeError(
                    "Single input requires one scalar oracle, not an iterator or DataLoader"
                )
            return [TestUnit._invoke(case, entry, args, kwargs, expected, name)]
        if isinstance(inputs, (str, bytes, Mapping)) or not isinstance(
            inputs, Iterable
        ):
            raise TypeError("Multi input must be iterable of (args,kwargs) tuples")
        if isinstance(expected, (str, bytes, Mapping)) or not isinstance(
            expected, Iterable
        ):
            raise TypeError(
                "Multi input requires an iterable of independent expected values"
            )
        results = []
        input_iterator, oracle_iterator = iter(inputs), iter(expected)
        i = 0
        while True:
            inputs_row = _safe_next(input_iterator, name, "input", results)
            expected_row = _safe_next(oracle_iterator, name, "oracle", results)
            if inputs_row is _MISSING and expected_row is _MISSING:
                break
            i += 1
            if i > max_samples:
                raise PartialCaseError(
                    name,
                    "input",
                    ValueError(
                        f"max_samples exceeded (limit={max_samples}); refusing unbounded stream"
                    ),
                    results,
                )
            if inputs_row is _MISSING or expected_row is _MISSING:
                raise PartialCaseError(
                    name,
                    "paired sample",
                    ValueError(f"Input/output stream lengths differ at row {i}"),
                    results,
                )
            args, kwargs = _invocation(inputs_row)
            results.append(
                TestUnit._invoke(
                    case, entry, args, kwargs, expected_row, f"{name}[{i}]"
                )
            )
        if not results:
            raise ValueError(f"Empty input/output stream for {name}")
        return results

    @staticmethod
    def _invoke(case, entry, args, kwargs, expected, name, outcome=None, loop=None):
        """Execute once and compare its observation with an independent oracle.
        Target exceptions and oracle exceptions are evaluated as distinct outcomes.
        Oracle errors and non-boolean comparisons are reported as INVALID samples.
        """
        expected_type = case.type if outcome is None else outcome
        if not isinstance(expected_type, Outcome):
            return SampleResult(name, "INVALID", "Unrecognized expected outcome")
        try:
            actual = entry(*args, **kwargs)
            actual = _await_observation(actual, loop)
        except (Exception, asyncio.CancelledError) as exc:
            if expected_type is Outcome.RETURN:
                return SampleResult(
                    name, "FAIL", f"Unexpected {type(exc).__name__}: {exc}"
                )
            actual = exc
        else:
            if expected_type is Outcome.EXCEPTION:
                return SampleResult(
                    name, "FAIL", f"Expected exception, returned {actual!r}"
                )
        try:
            matches = case.equals(expected, actual)
        except Exception as exc:
            return SampleResult(name, "INVALID", f"Oracle {type(exc).__name__}: {exc}")
        if not isinstance(matches, bool):
            return SampleResult(name, "INVALID", "equals must return bool")
        return SampleResult(
            name,
            "PASS" if matches else "FAIL",
            "" if matches else f"expected {expected!r}, got {actual!r}",
        )

    @staticmethod
    def require_pass(report: BatchResult) -> None:
        """Raise when the batch is invalid or any sample failed.
        Args:
            report: Complete batch ledger to evaluate.

        Returns:
            None when every sample passes.

        Raises:
            TestRunFailure: The ledger is unsuccessful and is attached to the error.
        """
        if not report.succeeded:
            raise TestRunFailure(report)

    @staticmethod
    def _stateful(case, entry, name, max_samples):
        """Run an ordered stateful Case inside one managed event loop.
        Args:
            case: Stateful Case supplying initialization and ordered operations.
            entry: Callable or class returned by the Case entry point.
            name: Stable public Case identity.
            max_samples: Maximum number of measured operations.

        Returns:
            One result for each operation and its corresponding oracle.
        """
        # One loop for the entire ordered case, including an async factory.
        with _stateful_loop() as loop:
            return TestUnit._stateful_sequence(case, entry, name, max_samples, loop)

    @staticmethod
    def _stateful_sequence(case, entry, name, max_samples, loop):
        """Read only get_input_data(), retaining a target across ordered calls.
        Initialization: a leading (args, kwargs) row, if present, constructs
        a class or calls a function factory. It is not a measured operation.
        Operations: (method_or_None, args, kwargs), or (receiver, args[, kwargs])
        for a declared unbound method. Every operation has one oracle.

        Args:
            case: Stateful Case instance supplying operations and expected values.
            entry: Production callable or unbound method under test.
            name: Stable public Case identity.
            max_samples: Maximum number of measured operations.
            loop: Event loop shared by initialization and every operation.

        Returns:
            Ordered sample results for all validated state transitions.

        Raises:
            TypeError: Input rows or callable targets violate the stateful contract.
            ValueError: The operation stream is empty.
            PartialCaseError: An iterator fails, is too long, or has no paired oracle.
        """
        inputs = case.get_input_data()
        if isinstance(inputs, (str, bytes, Mapping)) or not isinstance(
            inputs, Iterable
        ):
            raise TypeError("Stateful get_input_data() must be an ordered iterable")
        if (
            isinstance(inputs, tuple)
            and len(inputs) == 2
            and isinstance(inputs[1], dict)
        ):
            raise TypeError(
                "Stateful get_input_data() must yield the initialization and operations, not return a bare invocation"
            )
        iterator = iter(inputs)
        first = _safe_next(iterator, name, "input", [])
        if first is _MISSING:
            raise ValueError(f"Empty stateful input stream for {name}")
        if (
            isinstance(first, tuple)
            and len(first) == 2
            and isinstance(first[0], tuple)
            and isinstance(first[1], dict)
        ):
            args, kwargs = _invocation(first)
            try:
                target = entry(*args, **kwargs)
                target = _await_observation(target, loop)
            except (Exception, asyncio.CancelledError) as exc:
                return [
                    SampleResult(
                        name, "FAIL", f"Initialization {type(exc).__name__}: {exc}"
                    )
                ]
            operations = iterator
        else:
            if inspect.isclass(entry):
                raise TypeError(
                    "Class entry requires a leading constructor (args, kwargs) row"
                )
            target = entry
            operations = chain((first,), iterator)
        expected = case.get_output_data()
        if isinstance(expected, (str, bytes, Mapping)) or not isinstance(
            expected, Iterable
        ):
            raise TypeError(
                "Stateful get_output_data() must provide an iterable oracle stream"
            )
        results = []
        operation_iterator, oracle_iterator = iter(operations), iter(expected)
        i = 0
        while True:
            call = _safe_next(operation_iterator, name, "input", results)
            oracle = _safe_next(oracle_iterator, name, "oracle", results)
            if call is _MISSING and oracle is _MISSING:
                break
            i += 1
            if i > max_samples:
                raise PartialCaseError(
                    name, "input", ValueError("max_samples exceeded"), results
                )
            if call is _MISSING or oracle is _MISSING:
                raise PartialCaseError(
                    name,
                    "paired sample",
                    ValueError(f"Stateful input/output lengths differ at row {i}"),
                    results,
                )
            # Each explicit receiver row executes the declared instance method.
            # One row maps to exactly one independent Oracle.
            receiver_row = (
                isinstance(call, tuple)
                and len(call) in (2, 3)
                and isinstance(call[1], tuple)
                and (len(call) == 2 or isinstance(call[2], dict))
                and not isinstance(call[0], (str, type(None)))
            )
            if receiver_row:
                if inspect.isclass(entry):
                    raise TypeError("Receiver operations require a method entrypoint")
                receiver, raw_args = call[:2]
                operation = entry
                args = (receiver, *raw_args)
                kwargs = call[2] if len(call) == 3 else {}
                label = "call"
            else:
                if not isinstance(call, tuple) or len(call) != 3:
                    raise TypeError(
                        f"Stateful operation {i} must be (receiver, args[, kwargs]) or (method_or_None, args, kwargs)"
                    )
                method, raw_args, raw_kwargs = call
                if method is not None and (not isinstance(method, str) or not method):
                    raise TypeError(
                        f"Stateful operation {i} has an invalid method name"
                    )
                args, kwargs = _invocation((raw_args, raw_kwargs))
                operation = target if method is None else getattr(target, method)
                label = method if method is not None else "call"
            if not callable(operation):
                raise TypeError(
                    f"Stateful operation target is not callable: {name}[{i}]"
                )
            # An exception class as the independent oracle explicitly states
            # that this one transition is expected to throw. This supports
            # mixed return/exception FSM sequences without Step/type metadata.
            exception_oracle = isinstance(oracle, type) and issubclass(
                oracle, Exception
            )
            transition_type = Outcome.EXCEPTION if exception_oracle else case.type
            results.append(
                TestUnit._invoke(
                    case,
                    operation,
                    args,
                    kwargs,
                    oracle,
                    f"{name}[{i}].{label}",
                    outcome=transition_type,
                    loop=loop,
                )
            )
        if not results:
            raise ValueError(f"No stateful operations for {name}")
        return results
