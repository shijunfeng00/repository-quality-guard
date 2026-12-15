from typing import TypedDict

class Payload(TypedDict):
    id: int

payload: Payload = {"id": 1}

def consume(data: Payload):
    return None

def dispatch():
    consume(payload)
