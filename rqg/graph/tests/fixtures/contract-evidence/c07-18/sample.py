from typing import TypedDict

class Payload(TypedDict):
    id: int

payload: Payload = {"id": 1}

def consume(data: Payload):
    if "id" not in data:
        return
    return handoff_opaque_17(data["id"])

def dispatch():
    consume(payload)
