"""为构建交接工具准备独立的资产摘要与失败状态，不模拟 Graph 协议。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory


def installation_asset_inputs():
    """依次提供匹配资产、错误可信摘要和构建后变异资产三种输入。"""
    with TemporaryDirectory(prefix="rqg-installation-tool-") as directory:
        root = Path(directory)
        binary = root / "asset"
        binary.write_bytes(b"current native binary\n")
        manifest = root / "BUILD-MANIFEST.json"
        manifest.write_text(
            json.dumps(
                {
                    "schema": "rqg.local-codex-build-record.v1",
                    "host_and_target_triple": "x86_64-unknown-linux-gnu",
                    "binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
                }
            ),
            encoding="utf-8",
        )
        trusted = hashlib.sha256(manifest.read_bytes()).hexdigest()
        yield binary, manifest, trusted
        yield binary, manifest, "0" * 64
        binary.write_bytes(b"changed native binary\n")
        yield binary, manifest, trusted


def failed_build_inputs():
    """提供真实非零退出以及没有构建前身份的输入，均不能产成功清单。"""
    with TemporaryDirectory(prefix="rqg-build-manifest-tool-") as directory:
        root = Path(directory)
        receipt = root / "inputs.json"
        receipt.write_text("{}", encoding="utf-8")
        yield receipt, root / "binary", root / "bundle", root / "build.log", 13
        yield receipt, root / "binary", root / "bundle", root / "build.log", 0
