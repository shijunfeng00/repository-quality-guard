"""通过公开 Audit 验证布尔参数合同只消费参数本身的类型候选。"""

from __future__ import annotations

import json

from rqgtest import CaseConfig, TestCase
from scripts.quality_guard import main

from test_support.native_schema_support import audit_workspace, audit_workspace_root


class ContainerBooleanAnnotationCase(TestCase):
    """容器的键、元素、回调签名和 Annotated 元数据不是参数的联合成员。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return main

    def get_input_data(self):
        with audit_workspace() as root:
            project = root / "project"
            project.mkdir()
            (project / "sample.py").write_text(
                "from typing import Annotated, Callable\n"
                "def dictionary(value: dict[str, bool]):\n    return value\n"
                "def sequence(value: list[bool | str]):\n    return value\n"
                "def callable_value(value: Callable[[bool], str]):\n    return value\n"
                "def mixed_container(value: bool | list[str]):\n    return value\n"
                "def annotated(value: Annotated[bool, str]):\n    return value\n",
                encoding="utf-8",
            )
            yield (([
                "audit", str(project), "--json-output", str(root / "audit.json"),
                "--report-output", str(root / "audit.md"),
            ],), {})

    def get_output_data(self):
        yield set()

    def equals(self, expected, actual):
        if actual not in {0, 3}:
            return False
        report = json.loads((audit_workspace_root() / "audit.json").read_text())
        return {
            finding["symbol"]
            for finding in report["scan"]["findings"]
            if finding["code"] == "QG032"
        } == expected


class TopLevelMixedBooleanAnnotationCase(TestCase):
    """顶层联合中的 bool 与外部表示继续触发原 QG032 合同。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return main

    def get_input_data(self):
        with audit_workspace() as root:
            project = root / "project"
            project.mkdir()
            (project / "sample.py").write_text(
                "from typing import Annotated, Optional, Union\n"
                "def text_union(value: bool | str):\n    return value\n"
                "def integer_union(value: Union[bool, int]):\n    return value\n"
                "def optional_union(value: Optional[Union[bool, str]]):\n    return value\n"
                "def annotated_union(value: Annotated[bool | int, 'metadata']):\n    return value\n",
                encoding="utf-8",
            )
            yield (([
                "audit", str(project), "--json-output", str(root / "audit.json"),
                "--report-output", str(root / "audit.md"),
            ],), {})

    def get_output_data(self):
        yield {"text_union", "integer_union", "optional_union", "annotated_union"}

    def equals(self, expected, actual):
        if actual not in {0, 3}:
            return False
        report = json.loads((audit_workspace_root() / "audit.json").read_text())
        return {
            finding["symbol"]
            for finding in report["scan"]["findings"]
            if finding["code"] == "QG032"
        } == expected
