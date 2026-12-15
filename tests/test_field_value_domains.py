"""字段流的独立公开行为 Case；初始化证明不等于非空证明。"""

from rqgtest import CaseConfig, TestCase
from test_support.field_value_domain_inputs import observe_field_value_domains


class FieldValueDomainCase(TestCase):
    """读点必须区分 None、非 None、可能为空及未证明。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return observe_field_value_domains

    def get_input_data(self):
        yield (
            (
                "class Record:\n    def run(self):\n        self.x = None\n        a = self.x\n        self.x = 0\n        b = self.x\n",
            ),
        )
        yield (
            (
                "class Record:\n    def run(self, flag):\n        self.x = None\n        if flag:\n            self.x = 1\n        return self.x\n",
            ),
        )
        yield (
            (
                "class Record:\n    def run(self, flag):\n        if flag:\n            self.x = 1\n        else:\n            self.x = 2\n        return self.x\n",
            ),
        )
        yield (
            (
                "class Record:\n    def run(self, flag):\n        if flag:\n            self.x = 1\n        return self.x\n",
            ),
        )
        yield (
            (
                "class Record:\n    def run(self, value):\n        self.x = value\n        return self.x\n",
            ),
        )
        yield (
            (
                "class Record:\n    def run(self):\n        self.x, self.y = None, 1\n        return self.x\n",
            ),
        )
        yield (
            (
                "class Record:\n    def run(self, values):\n        self.x = 1\n        for value in values:\n            self.x = value\n        return self.x\n",
            ),
        )
        yield (
            (
                "class Record:\n    def __init__(self):\n        self.x = 1\n    def run(self):\n        return self.x\n",
            ),
        )
        yield (
            (
                "class Record:\n    @property\n    def x(self):\n        return None\n    def run(self):\n        self.x = 1\n        return self.x\n",
            ),
        )

    def get_output_data(self):
        yield (
            (4, "x", "MUST_AT_READ", "NONE", (3,)),
            (6, "x", "MUST_AT_READ", "NON_NONE", (5,)),
        )
        yield ((6, "x", "MUST_AT_READ", "MAYBE", (3, 5)),)
        yield ((7, "x", "MUST_AT_READ", "NON_NONE", (4, 6)),)
        yield ((5, "x", "UNKNOWN", "UNKNOWN", ()),)
        yield ((4, "x", "MUST_AT_READ", "UNKNOWN", (3,)),)
        yield ((4, "x", "MUST_AT_READ", "UNKNOWN", (3,)),)
        yield ((6, "x", "UNKNOWN", "UNKNOWN", ()),)
        yield ((5, "x", "MUST_AT_READ", "UNKNOWN", (3,)),)
        yield ((7, "x", "MUST_AT_READ", "UNKNOWN", (6,)),)

    def equals(self, expected, actual):
        return expected == actual


class FieldAliasValueDomainCase(TestCase):
    """别名的实际赋值与读取必须保留同一 receiver，未知调用或重绑不沿用旧值。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return observe_field_value_domains

    def get_input_data(self):
        yield (
            (
                "class Record:\n    def run(self):\n        self.x = 1\n        alias = self\n        a = alias.x\n        alias.x = None\n        b = self.x\n",
            ),
        )
        yield (
            (
                "class Record:\n    def run(self, other):\n        self.x = 1\n        alias = self\n        alias = other\n        alias.x = None\n        return self.x\n",
            ),
        )
        yield (
            (
                "class Record:\n    def run(self, callback):\n        self.x = 1\n        alias = self\n        callback(alias)\n        return self.x\n",
            ),
        )
        yield (
            (
                "class Record:\n    def run(self):\n        self.x = 1\n        alias = self\n        second = alias\n        return second.x\n",
            ),
        )
        yield (
            (
                "class Record:\n    def run(self, other, flag):\n        self.x = 1\n        alias = self\n        if flag:\n            alias = other\n        alias.x = None\n        return self.x\n",
            ),
        )

    def get_output_data(self):
        yield (
            (5, "x", "MUST_AT_READ", "NON_NONE", (3,)),
            (7, "x", "MUST_AT_READ", "NONE", (6,)),
        )
        yield ((7, "x", "UNKNOWN", "UNKNOWN", ()),)
        yield ((6, "x", "UNKNOWN", "UNKNOWN", ()),)
        yield ((6, "x", "MUST_AT_READ", "NON_NONE", (3,)),)
        yield ((8, "x", "UNKNOWN", "UNKNOWN", ()),)

    def equals(self, expected, actual):
        return expected == actual
