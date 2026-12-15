"""构建交接工具的公开输入合同；文本资产不代签真实 Graph 验收。"""

from rqgtest import CaseConfig, StatefulTestCase

from maintainer.graph_build_manifest import finish_build_manifest
from maintainer.verify_graph_installation import read_installation_asset
from test_support.graph_installation_tools_fixture import (
    failed_build_inputs,
    installation_asset_inputs,
)


class GraphInstallationAssetIdentityCase(StatefulTestCase):
    """可信摘要与资产必须同时匹配，任一变化均拒绝进入安装流水线。"""

    def __init__(self):
        """在主进程依次验证独立临时资产的来源身份。"""
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """由 TestUnit 直接调用生产资产入口。"""
        return read_installation_asset

    def get_input_data(self):
        """独立 fixture 保持原清单，只分别改变可信摘要或资产字节。"""
        for arguments in installation_asset_inputs():
            yield None, arguments, {}

    def get_output_data(self):
        """合法输入保留既有 schema，错误身份必须是明确异常。"""
        yield "x86_64-unknown-linux-gnu"
        yield ValueError
        yield ValueError

    def equals(self, expected, actual):
        """观察真实返回或异常，不依据待测实现反算 Oracle。"""
        if expected is ValueError:
            return isinstance(actual, ValueError)
        return (
            isinstance(actual, dict)
            and actual["schema"] == "rqg.local-codex-build-record.v1"
            and actual["host_and_target_triple"] == expected
        )


class GraphBuildManifestFailureCase(StatefulTestCase):
    """失败构建或缺少构建前身份不能得到可安装的成功清单。"""

    def __init__(self):
        """在主进程执行失败构建的清单拒绝输入。"""
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """直接调用实际构建清单完成入口。"""
        return finish_build_manifest

    def get_input_data(self):
        """保留失败退出和缺少输入身份两个相邻拒绝边界。"""
        for arguments in failed_build_inputs():
            yield None, arguments, {}

    def get_output_data(self):
        """两项均须失败，不能补默认身份或忽略退出码。"""
        yield ValueError
        yield ValueError

    def equals(self, expected, actual):
        """实际明确异常才满足失败构建不可交付的合同。"""
        return isinstance(actual, expected)
