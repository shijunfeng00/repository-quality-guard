def target(value: int) -> int:
    return value + 1

def wrapper(value: int) -> int:
    adjusted = value + 1
    result = target(adjusted)
    return result * 2
