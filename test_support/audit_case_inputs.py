"""五组公开审计的输入和预期迭代器，共用相同样本顺序。"""

import hashlib
import json
from pathlib import Path


def configuration_authority_inputs():
    ROOT = Path(__file__).resolve().parents[1]
    FIXTURES = ROOT / "test_support/fixtures/configuration_authority"
    SAMPLE = """class ExportOptions:
    def __init__(self, setting):
        self.setting = self.normalize(setting)

    @staticmethod
    def normalize(setting):
        if isinstance(setting, int):
            return {"small": setting, "large": setting}
        return {"small": setting[0], "large": setting[1]}

    def produce(self, value):
        return {"limit": value}

    def startup(self):
        settings = self.produce(self.setting["small"])
        return settings

    def transform(self, request):
        result = dict(request)
        settings = self.produce(self.setting["large"])
        raw = result["options"]
        merged = dict(raw)
        merged.update(settings)
        result["options"] = merged
        return result
"""

    def inputs():
        """校验真实源码，并构造与项目命名无关的对照。"""
        for row in json.loads((FIXTURES / "sources.json").read_text()):
            raw = (FIXTURES / row["artifact"]).read_bytes()
            if hashlib.sha256(raw).hexdigest() != row["sha256"]:
                raise ValueError("真实源码身份不一致")
            yield row["label"], {row["path"]: raw}
        guarded = SAMPLE.replace(
            "self.setting = self.normalize(setting)",
            "self.setting = self.normalize(setting)\n        self.fixed = isinstance(setting, int)",
        ).replace(
            "result = dict(request)",
            'result = dict(request)\n        if self.fixed and "options" in result:\n            raise ValueError("固定配置不能覆盖")\n        if self.fixed:\n            return result',
        )
        for label, source in (
            ("independent", SAMPLE),
            ("guarded", guarded),
            (
                "partial_guard",
                guarded.replace(
                    'if self.fixed and "options" in result:',
                    'if self.fixed and "unrelated" in result:',
                ),
            ),
            (
                "mode_reassigned",
                guarded.replace(
                    "        if self.fixed:\n            return result",
                    "        self.fixed = False\n        if self.fixed:\n            return result",
                ),
            ),
            ("shadowed_dict", "def dict(value):\n    return value\n\n" + SAMPLE),
            (
                "shadowed_type",
                "def isinstance(value, typ):\n    return False\n\n" + SAMPLE,
            ),
            (
                "other_producer",
                SAMPLE.replace(
                    "    def startup(self):",
                    '    def alternative(self, value):\n        return {"other": value}\n\n    def startup(self):',
                ).replace(
                    'self.produce(self.setting["large"])',
                    'self.alternative(self.setting["large"])',
                ),
            ),
        ):
            yield label, {"sample.py": source.encode()}

    return inputs()


def guarded_producer_report_inputs():
    ROOT = Path(__file__).resolve().parents[1]
    FIXTURES = ROOT / "test_support/fixtures/guarded_producer"

    def cases():
        """使用真实 Git 历史原件，不从报告结果生成预期。"""
        for origin in json.loads((FIXTURES / "sources.json").read_text()):
            raw = (FIXTURES / origin["artifact"]).read_bytes()
            if hashlib.sha256(raw).hexdigest() != origin["sha256"]:
                raise ValueError("历史语料源码身份不一致")
            yield origin, raw

    return cases()


def local_parameter_quality_contract_inputs():
    SAMPLE = """def owner(value, provider):
    def local(p: str | None = None, q: str | None = None, r: str | None = None):
        if p is not None:
            print(p)
        if q is not None:
            print(q)
        if r is not None:
            print(r)
    if value is not None:
        local(value, q=None)
    local(str(value), q=provider())


def shadow(str, value):
    def local(p: str | None = None):
        if p is not None:
            print(p)
    local(str(value))


def escape():
    def local(p=None):
        return p
    local(3)
    return local
"""

    def quality_oracles():
        """独立真实原件和需求样本；固定预期只核对计划中的目标函数。"""
        root = Path(__file__).resolve().parents[1]
        fixtures = root / "test_support/fixtures/default_contract"
        yield (
            "sample",
            "sample.py",
            SAMPLE.encode(),
            {
                "owner.local": {
                    ("p", "unused_default"),
                    ("q", "unused_default"),
                    ("p", "unreachable_none_guard"),
                },
                "shadow.local": {("p", "unused_default")},
                "escape.local": set(),
            },
        )
        expected = {
            "rag": {
                "mount_infra_parse_route.infra_parse.update_task": {
                    ("status", "unused_default"),
                    ("message", "unused_default"),
                    ("status", "unreachable_none_guard"),
                    ("message", "unreachable_none_guard"),
                }
            },
            "agent": {"Tools._invoke_records.emit_debug": {("call", "unused_default")}},
        }
        for origin in json.loads((fixtures / "sources.json").read_text()):
            raw = (fixtures / origin["artifact"]).read_bytes()
            if hashlib.sha256(raw).hexdigest() != origin["sha256"]:
                raise ValueError("真实历史源码身份不一致")
            yield origin["label"], origin["path"], raw, expected[origin["label"]]

    return quality_oracles()


def outcome_guard_contract_inputs():
    ROOT = Path(__file__).resolve().parents[1]
    FIXTURES = ROOT / "test_support/fixtures/outcome_guard"

    def inputs():
        """按原始 Git 源码和独立需求对照准备公开审计输入。"""
        yield "sample", {"sample.py": (FIXTURES / "contract.py.txt").read_bytes()}
        for origin in json.loads((FIXTURES / "sources.json").read_text()):
            raw = (FIXTURES / origin["artifact"]).read_bytes()
            if hashlib.sha256(raw).hexdigest() != origin["sha256"]:
                raise ValueError("真实语料源码身份不一致")
            if origin["label"] in {"int_before", "int_after"}:
                yield origin["label"], {origin["path"]: raw}
        plate = ROOT / "test_support/fixtures/helper_quality/plate_export.txt"
        if (
            hashlib.sha256(plate.read_bytes()).hexdigest()
            != "8a952829bd2105ad8901e5e5ac7fa6ea1487fd79190742ae481d71c9d8ce81d9"
        ):
            raise ValueError("车牌导出原始源码身份不一致")
        yield "plate", {"license_plate_recognizer/onnx.py": plate.read_bytes()}

    return inputs()


def reflection_member_contract_inputs():
    ROOT = Path(__file__).resolve().parents[1]
    FIXTURES = ROOT / "test_support/fixtures/reflection_member"

    def inputs():
        """恢复原始源码字节及对照样本。"""
        cases = {}
        for origin in json.loads((FIXTURES / "sources.json").read_text()):
            raw = (FIXTURES / origin["artifact"]).read_bytes()
            if hashlib.sha256(raw).hexdigest() != origin["sha256"]:
                raise ValueError("真实源码身份不一致")
            cases.setdefault(origin["label"], {})[origin["path"]] = raw
        yield from cases.items()

    return inputs()


def helper_quality_contract_inputs():
    ROOT = Path(__file__).resolve().parents[1]
    FIXTURES = ROOT / "test_support/fixtures/helper_quality"

    def inputs():
        """逐字恢复真实源码，并独立构造目标绑定不同的需求样本。"""
        yield (
            "sample",
            {
                p.name.removesuffix(".txt"): p.read_bytes()
                for p in FIXTURES.glob("*.py.txt")
            },
        )
        for origin in json.loads((FIXTURES / "sources.json").read_text()):
            if origin["label"] not in {
                "rag_before",
                "rag_after",
                "validator",
                "sql_hook",
            }:
                continue
            raw = (FIXTURES / origin["artifact"]).read_bytes()
            if hashlib.sha256(raw).hexdigest() != origin["sha256"]:
                raise ValueError("真实源码身份不一致")
            yield origin["label"], {origin["path"]: raw}

    return inputs()
