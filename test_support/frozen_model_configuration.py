"""创建真实 Git 源码与模型选择文档各自冻结的查询输入。"""

import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from runtime.src.analysis_snapshot import (
    index_analysis_snapshot,
    revision_analysis_snapshot,
)
from runtime.src.config import GuardConfig
from runtime.src.evidence_lookup import graph_session, query_graph
from runtime.src.native_audit import native_audit, native_query_root


def frozen_model_observation(mode, valid):
    """向真实 Graph 查询冻结导入；无效的冻结选择必须拒绝。"""
    with TemporaryDirectory(prefix="rqg-frozen-model-") as directory:
        root = Path(directory).resolve()

        def git(*args):
            subprocess.run(
                [
                    "git",
                    "-C",
                    directory,
                    "-c",
                    "user.name=Test",
                    "-c",
                    "user.email=test@example.org",
                    *args,
                ],
                check=True,
            )

        git("init", "-q")
        for name in ("a", "b", "c"):
            (root / f"{name}.py").write_text(f"def {name}(): return 1\n")
        document = root / ".bifrost" / "packs.json"
        document.parent.mkdir()

        def write(name, schema):
            document.write_text(
                json.dumps(
                    {
                        "schema_version": schema,
                        "ecosystems": ["python"],
                        "catalog": f"models-{name}",
                    }
                )
            )
            (root / "caller.py").write_text(f"from {name} import {name}\n{name}()\n")

        schema = 1 if valid else 999
        write("a", schema if mode == "base" else 1)
        git("add", ".")
        git("commit", "-qm", "base")
        write("b", schema if mode == "index" else 1)
        git("add", ".")
        write("c", 999 if valid else 1)
        config = GuardConfig()
        snapshot = (
            revision_analysis_snapshot(root, "HEAD", config)
            if mode == "base"
            else index_analysis_snapshot(root, config)
        )
        expected = "a" if mode == "base" else "b"
        captured = json.loads(snapshot.native_project_configs[".bifrost/packs.json"])
        assert captured["catalog"] == f"models-{expected}"
        assert captured["schema_version"] == schema
        try:
            with (
                native_audit(root),
                native_query_root(snapshot) as view,
                graph_session(view, 30),
            ):
                result = query_graph(
                    view, "imports", file="caller.py", language="python"
                )
                assert not result.query_failed
                record = result.records[0]
                assert record["resolution"]["target_files"] == [expected + ".py"]
                return record["local_name"]
        except RuntimeError as error:
            if not valid and "schema_version" in str(error):
                return "REJECTED_CONFIG"
            raise


def frozen_catalog_observation():
    """验证真实原生元数据按冻结选择、原仓安装目录解析。"""
    from runtime.src.evidence_lookup import native_model_catalog_present

    with TemporaryDirectory(prefix="rqg-frozen-catalog-") as directory:
        root = Path(directory).resolve()
        subprocess.run(["git", "init", "-q", directory], check=True)
        document = root / ".bifrost" / "packs.json"
        document.parent.mkdir()
        (root / "sample.py").write_text("value = 1\n")
        (root / "installed-models").mkdir()
        document.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "ecosystems": ["python"],
                    "catalog": "installed-models",
                }
            )
        )
        subprocess.run(["git", "-C", directory, "add", "."], check=True)
        snapshot = index_analysis_snapshot(root, GuardConfig())
        document.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "ecosystems": ["python"],
                    "catalog": "not-installed",
                }
            )
        )
        live = native_model_catalog_present(root)
        with native_audit(root), native_query_root(snapshot) as view:
            frozen = native_model_catalog_present(view)
        return live, frozen
