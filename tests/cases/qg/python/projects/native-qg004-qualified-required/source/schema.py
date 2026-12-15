from typing import TypedDict, NotRequired

class Payload(TypedDict):
    id: int
    note: NotRequired[str]
