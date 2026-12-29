"""准备同一 Graph Session 内有效、损坏和恢复的模型配置输入。"""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from runtime.src.evidence_lookup import graph_session


def model_configuration_session_inputs(operation: str):
    """依次准备三个配置状态，由 TestUnit 执行各次真实查询。"""
    with TemporaryDirectory(prefix="rqg-model-session-") as directory:
        root = Path(directory)
        (root / "sample.py").write_text(
            "def entry():\n    return 1\n", encoding="utf-8"
        )
        config = root / ".bifrost" / "packs.json"
        config.parent.mkdir()
        original = json.dumps({"schema_version": 1, "ecosystems": ["python"]})
        config.write_text(original, encoding="utf-8")
        arguments = {"language": "python"}
        if operation == "flow-state":
            arguments.update(file="sample.py")
        with graph_session(root, timeout_seconds=30):
            yield (root, operation), arguments
            config.write_text(
                json.dumps({"schema_version": 999, "ecosystems": ["python"]}),
                encoding="utf-8",
            )
            yield (root, operation), arguments
            config.write_text(original, encoding="utf-8")
            yield (root, operation), arguments
