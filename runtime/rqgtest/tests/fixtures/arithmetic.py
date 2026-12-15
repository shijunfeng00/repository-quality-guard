"""Public production functions for behavior-sensitive SDK acceptance."""


def public_add(a: int, b: int) -> int:
    """Return the sum through a private implementation."""
    return _internal_add(a, b)


def _internal_add(a: int, b: int) -> int:
    return a + b


def public_add_broken(a: int, b: int) -> int:
    """Return intentionally incorrect production behavior."""
    return a + b + 1


def public_add_refactored(a: int, b: int) -> int:
    """Compute the same public result with a changed private representation."""
    intermediate = a - (-b)
    return intermediate
