from typing import Optional
def operation(candidate: Optional[str]):
    if not isinstance(candidate, str):
        raise ValueError('required')
    return candidate
