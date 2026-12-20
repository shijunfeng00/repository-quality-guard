"""Preserve lexical identity across conditional writes in nested scopes."""

import ast

from rqgtest import CaseConfig, TestCase
from runtime.src.state_boundary_rules import resolve_lexical_expression_identity


class NestedDeclarationBindingCase(TestCase):
    """Cross-scope writes invalidate aliases, ordinary local writes do not."""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return resolve_lexical_expression_identity

    def get_input_data(self):
        for declaration in (
            "if flag:\n            global target\n            target = other",
            "try:\n            pass\n        except Exception:\n            global target\n            target = other",
            "match flag:\n            case 1:\n                global target\n                target = other",
            "target = other",
            "values = [target for target in []]",
        ):
            source = (
                "from builtins import eval as target\n"
                "def outer():\n    def inner(flag):\n        "
                + declaration
                + "\n    return target('1')\n"
            )
            tree = ast.parse(source)
            call = tree.body[1].body[-1].value
            parents = {
                child: node
                for node in ast.walk(tree)
                for child in ast.iter_child_nodes(node)
            }
            yield ((call.func, call, tree, parents, frozenset()),)

    def equals(self, expected, actual):
        return expected == actual

    def get_output_data(self):
        yield from (None, None, None, "builtins.eval", "builtins.eval")
