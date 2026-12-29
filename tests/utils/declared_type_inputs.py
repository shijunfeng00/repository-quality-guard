"""类型合同公开审计的独立正反输入；预期来自声明语义与调用规则。"""

TYPE_CONTRACT_SCENARIOS = (
    (
        {"sample.py": """def repeated(value: int):
    return isinstance(value, int)
def incompatible(value: int):
    return isinstance(value, list)
def subtype(value: int):
    return isinstance(value, bool)
def numeric(value: float):
    return isinstance(value, float)
def union(value: int | str):
    return isinstance(value, int)
def external(value: object):
    return isinstance(value, int)
def unresolved_tuple(value: int, dynamic):
    return isinstance(value, (dynamic, int))
class Base:
    pass
class Child(Base):
    pass
def dispatch(value: Base):
    return isinstance(value, Child)
"""},
        (("QG060", "sample.py", "repeated", "warning", "redundant_under_declared_contract"),
         ("QG060", "sample.py", "incompatible", "critical", "disjoint_builtin")),
    ),
    (
        {"conditional.py": """if enabled:
    int = str
def inspect_value(value: int):
    return isinstance(value, int)
""",
         "closure.py": """def inspect_value(value: int):
    def replace():
        nonlocal value
        value = 'text'
    replace()
    return isinstance(value, int)
""",
         "predicate.py": """if enabled:
    isinstance = predicate
def inspect_value(value: int):
    return isinstance(value, int)
""",
         "global_write.py": """def replace():
    global int
    int = str
def inspect_value(value: int):
    replace()
    return isinstance(value, int)
""",
         "shadow.py": """class int:
    pass
def inspect_value(value: int):
    return isinstance(value, int)
"""},
        (),
    ),
    (
        {"sample.py": """from builtins import isinstance as check
from builtins import int as Integer
def outside(value: int):
    items = [value for value in ('a', 'b')]
    return isinstance(value, int), items
def inside(value: int):
    return [isinstance(value, int) for value in ('a', 'b')]
def alias(value: Integer):
    return check(value, Integer)
def rebound(value: int):
    value = 'text'
    return isinstance(value, int)
def assigned_expression(value: int):
    values = [(value := text) for text in ('a',)]
    return isinstance(value, int), values
"""},
        (("QG060", "sample.py", "outside", "warning", "redundant_under_declared_contract"),
         ("QG060", "sample.py", "alias", "warning", "redundant_under_declared_contract")),
    ),
    (
        {"sample.py": """def fixed(value: list[int]):
    return value if isinstance(value, list) else [value]
def union(value: int | list[int]):
    return value if isinstance(value, list) else [value]
def separate(value: list[int], other):
    return other if isinstance(value, list) else [value]
def separate_wrap(value: list[int], other):
    return value if isinstance(value, list) else [other]
def scalar(value: int):
    return value if isinstance(value, list) else [value]
def unknown(value):
    return value if isinstance(value, list) else [value]
"""},
        (("QG061", "sample.py", "fixed", "critical", "PROVEN_DECLARED_CONTAINER"),
         ("QG060", "sample.py", "separate", "warning", "redundant_under_declared_contract"),
         ("QG060", "sample.py", "separate_wrap", "warning", "redundant_under_declared_contract"),
         ("QG060", "sample.py", "scalar", "critical", "disjoint_builtin"),
         ("QG061", "sample.py", "unknown", "info", "UNKNOWN_BOUNDARY")),
    ),
    (
        {"sample.py": """def accept(value: int):
    return value
def floating():
    return accept(1.5)
def textual():
    return accept('1')
def correct():
    return accept(1)
def boolean():
    return accept(True)
def typed(value: float):
    return accept(value)
def accept_float(value: float):
    return value
def widening():
    return accept_float(1)
"""},
        (("QG209", "sample.py", "sample.accept", "warning", "float->int"),
         ("QG209", "sample.py", "sample.accept", "warning", "str->int"),
         ("QG209", "sample.py", "sample.accept", "warning", "float->int")),
    ),
    (
        {"api.py": """def accept(value: int, /, *, count: int = 1):
    return value + count
""",
         "caller.py": """from api import accept as selected
import api as service
def positional():
    return selected('1')
def keyword():
    return service.accept(1, count='2')
def missing():
    return selected()
def invalid_keyword():
    return selected(value=1)
def dynamic(values):
    return selected(*values)
def unknown(value):
    return selected(value)
def method(owner):
    return owner.accept('1')
"""},
        (("QG209", "caller.py", "api.accept", "warning", "str->int"),
         ("QG209", "caller.py", "api.accept", "warning", "str->int"),
         ("QG209", "caller.py", "api.accept", "warning", "argument_binding"),
         ("QG209", "caller.py", "api.accept", "warning", "argument_binding")),
    ),
    (
        {"sample.py": """def accept(value: int):
    return value
def run(accept):
    return accept('text')
""",
         "shadow.py": """if enabled:
    int = str
def accept(value: int):
    return value
def run():
    return accept('text')
""",
         "forward.py": """def accept(value: 'int'):
    return value
def run():
    return accept('text')
"""},
        (),
    ),
)
