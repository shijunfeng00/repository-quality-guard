def _target(value: int) -> int:
    return value + 1

def _wrapper(value: int) -> int:
    return _target(value)

def render(value: int) -> int:
    return _wrapper(value)
