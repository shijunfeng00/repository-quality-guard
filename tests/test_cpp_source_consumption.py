"""无编译数据库的简单链，以及引用逃逸、重载、条件编译反例。"""

from pathlib import Path
from tempfile import TemporaryDirectory

from rqgtest import TestCase, CaseConfig
from test_support.cpp_native_proof_support import inspect_project


class SourceConsumptionCase(TestCase):
    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return inspect_project

    def get_input_data(self):
        body = (
            "static int bottom(int x) { return x + 1; }\n"
            "static int middle(int x) { return bottom(x); }\n"
            "static int top(int x) { return middle(x); }\n"
            "int run(int x) { return top(x); }\n"
        )
        for source in (
            body,
            body + "auto ptr = &middle;\n",
            body + "static int middle(double x) { return 0; }\n",
            "#ifdef ENABLE\n" + body + "#endif\n",
            body.replace("return top(x);", "auto ptr = &middle; return top(x);"),
        ):
            with TemporaryDirectory() as directory:
                root = Path(directory)
                (root / "entry.cpp").write_text(source)
                yield ((root,), {})

    def get_output_data(self):
        yield (3, 1)
        for _ in range(4):
            yield None

    def equals(self, expected, actual):
        return expected == actual
