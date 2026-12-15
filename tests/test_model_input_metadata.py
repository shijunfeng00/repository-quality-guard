"""原生模型元数据读取真实配置与目录，且不启动源码分析。"""

import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from rqgtest import CaseConfig, TestCase


class NativeModelInputMetadataCase(TestCase):
    """新增、删除 catalog 和损坏配置都由下一次元数据请求观察。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """执行真实原生 CLI 的元数据协议。"""
        return subprocess.run

    def get_input_data(self):
        """准备配置和目录状态，不通过分析工作区创建模型输入。"""
        with TemporaryDirectory(prefix="rqg-model-inputs-") as directory:
            root = Path(directory)
            (root / "sample.py").write_bytes(b"\xff\xfe\n")
            config = root / ".bifrost" / "packs.json"
            config.parent.mkdir()
            catalog = root / "models"
            valid = json.dumps(
                {"schema_version": 1, "ecosystems": ["python"], "catalog": "models"}
            )
            config.write_text(valid, encoding="utf-8")
            environment = {
                **os.environ,
                "BIFROST_CACHE_DIR": str(root / "native-cache"),
                "BIFROST_SEMANTIC_PACK_CACHE_ROOT": str(root / "default-models"),
            }
            for phase in (
                "absent",
                "created",
                "removed",
                "invalid",
                "restored",
                "default",
            ):
                if phase == "created":
                    catalog.mkdir()
                elif phase == "removed":
                    catalog.rmdir()
                elif phase == "invalid":
                    config.write_text(
                        '{"schema_version": 999, "ecosystems": ["python"]}',
                        encoding="utf-8",
                    )
                elif phase == "restored":
                    config.write_text(valid, encoding="utf-8")
                elif phase == "default":
                    config.unlink()
                yield (
                    (
                        [
                            os.environ["RQG_GRAPH_CLI"],
                            "model-inputs",
                            "--repo",
                            str(root),
                        ],
                    ),
                    {
                        "capture_output": True,
                        "text": True,
                        "check": False,
                        "env": environment,
                    },
                )

    def get_output_data(self):
        """配置优先于默认目录；损坏配置不能被缺失 catalog 掩盖。"""
        yield False, "models"
        yield True, "models"
        yield False, "models"
        yield "ERROR", "schema_version"
        yield False, "models"
        yield False, "default-models"

    def equals(self, expected, actual):
        """检查返回内容和未创建分析缓存这一可观察副作用。"""
        root = Path(actual.args[actual.args.index("--repo") + 1])
        if (root / "native-cache").exists():
            return False
        present, location = expected
        if present == "ERROR":
            return actual.returncode != 0 and location in actual.stderr
        if actual.returncode != 0:
            return False
        document = json.loads(actual.stdout)
        catalog = Path(document["catalog_root"])
        expected_location = (
            catalog.parent == root / location
            if location == "default-models"
            else catalog == root / location
        )
        return (
            document["schema"] == "rqg.graph.model-inputs.v1"
            and document["repository"] == str(root.resolve())
            and document["catalog_present"] is present
            and expected_location
        )
