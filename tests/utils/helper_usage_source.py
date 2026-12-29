"""公开 Helper Usage Audit 的固定业务源码准备器。"""


def helper_usage_source(use: str) -> str:
    methods = tuple(f"_step_{index}" for index in range(5))

    def uses(receiver: str) -> str:
        call = f"{receiver}(value)"
        if use == "repeated":
            return f"{call} + {call}"
        if use == "callback":
            return f"{call} + receive({receiver})"
        return call

    declarations = "".join(
        f"    def {method}(self, value):\n        return value + 1\n\n"
        for method in methods
    )
    method_uses = " + ".join(uses(f"self.{method}") for method in methods)
    return (
        "def receive(callback):\n"
        "    return 0 if callable(callback) else 1\n\n"
        "def _leaf(value):\n"
        "    return value + 1\n\n"
        "def _middle(value):\n"
        f"    return {uses('_leaf')}\n\n"
        "def _root(value):\n"
        "    return _middle(value)\n\n"
        "def entry(value):\n"
        "    return _root(value)\n\n"
        "class Worker:\n"
        f"{declarations}"
        "    def run(self, value):\n"
        f"        return {method_uses}\n"
    )
