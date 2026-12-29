"""返回覆盖与完成性反例；源码来自独立契约，不读取待测实现生成预期。"""

RETURN_COVERAGE_SOURCES = (
    'from typing import TypedDict\nclass Payload(TypedDict):\n    id: int\n'
    'def produce(flag) -> Payload:\n    if flag:\n        return {"id": 1}\n    return {"id": 2}\n'
    'def consume(data: Payload):\n    return data\n'
    'def run(flag):\n    return consume(produce(flag))\n',
    'from typing import TypedDict\nclass Payload(TypedDict):\n    id: int\n'
    'def produce(flag) -> Payload:\n    if flag:\n        return {"id": 1}\n    return {"id": 2}\n'
    'def consume(data: Payload):\n    return 0\n'
    'def run(flag):\n    return consume(produce(flag))\n',
    'from typing import TypedDict\nclass Payload(TypedDict):\n    id: int\n'
    'def produce(flag, fallback) -> Payload:\n    if flag:\n        return {"id": 1}\n    return fallback\n'
    'def consume(data: Payload):\n    return data\n'
    'def run(flag, fallback):\n    return consume(produce(flag, fallback))\n',
    'from typing import TypedDict\nclass Payload(TypedDict):\n    id: int\n'
    'def produce(flag) -> Payload:\n    if flag:\n        return {"id": 1}\n'
    'def consume(data: Payload):\n    return data\n'
    'def run(flag):\n    return consume(produce(flag))\n',
    'from typing import TypedDict\nclass Payload(TypedDict):\n    id: int\n'
    'def produce_a() -> Payload:\n    return {"id": 1}\n'
    'def produce_b() -> Payload:\n    return {"id": 2}\n'
    'def consume(left: Payload, right: Payload):\n    return left\n'
    'def run():\n    return consume(produce_a(), produce_b())\n',
)

COMPLETION_BODIES = (
    ('def helper():\n    return 1\n', '    helper()\n    return data\n'),
    ('def helper(value):\n    return value\ndef failure(problem):\n    raise problem\n',
     '    helper(failure(problem))\n    return data\n'),
    ('def helper():\n    while True:\n        pass\n', '    helper()\n    return data\n'),
    ('def helper():\n    return helper()\n', '    helper()\n    return data\n'),
    ('def helper(value):\n    return value\n', '    helper(not problem)\n    return data\n'),
    ('', '    callback()\n    return data\n'),
    ('def helper():\n    return 1\ndef bridge():\n    return helper()\n',
     '    bridge()\n    return data\n'),
    ('def helper():\n    return bridge()\ndef bridge():\n    return helper()\n',
     '    bridge()\n    return data\n'),
)
