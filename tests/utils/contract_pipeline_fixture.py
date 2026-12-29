"""数据契约流水线验收的固定源码与独立 return 数量预期。"""

_SCHEMA = "from typing import TypedDict\nclass Payload(TypedDict):\n    id: int\n"
_CONSUMER = (
    "def helper():\n    return 1\n"
    "def consume(data: Payload):\n    helper()\n    return data\n"
)
_SINGLE_RETURN = 'def produce() -> Payload:\n    return {"id": 1}\n'
_DIRECT_RUN = "def run(flag: bool):\n    return consume(produce())\n"
CONTRACT_PIPELINE_SCENARIOS = (
    (_SCHEMA + _SINGLE_RETURN + _CONSUMER + _DIRECT_RUN, 1),
    (
        _SCHEMA + "def produce(flag: bool) -> Payload:\n"
        '    if flag:\n        return {"id": 1}\n'
        '    return {"id": 2}\n'
        + _CONSUMER
        + "def run(flag: bool):\n    return consume(produce(flag))\n",
        2,
    ),
    (
        _SCHEMA
        + _SINGLE_RETURN
        + _CONSUMER
        + _DIRECT_RUN
        + "def reflected(name, value):\n    return globals()[name](value)\n",
        1,
    ),
)
