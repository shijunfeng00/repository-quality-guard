"""Audit 的结构候选与显式 Graph 的调度回执各自保持真实含义。"""

import hashlib

from rqgtest import CaseConfig, TestCase

from runtime.src.cli import scan_target
from runtime.src.config import GuardConfig
from runtime.src.relation_graph import normalized_topology
from runtime.src.topology_policy import HelperUsageEvidence, ephemeral_helper_candidate
from test_support.async_helper_coverage_fixture import async_helper_coverage_input
from test_support.async_helper_fixture import async_helper_source


class AsyncHelperCoverageCase(TestCase):
    """Task 回执或 OPEN 均不自动移除同一份源码的结构审查候选。"""

    def __init__(self):
        """保持固定传输上下文，让官方执行器调用真实扫描入口。"""
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """公开扫描入口拥有拓扑、规则评估及最终 Finding。"""
        return scan_target

    def get_input_data(self):
        """原三份源码保留；固定对端拒绝所有不属于 Audit 的 Task 查询。"""
        for mode in ("binding_open", "certified", "dispatch_open"):
            with async_helper_coverage_input(mode) as arguments:
                yield ((arguments,), {})

    def get_output_data(self):
        """候选指向待审查的短 helper，不声称调度已证明业务缺陷。"""
        yield from ("sample._leaf",) * 3

    def equals(self, expected, actual):
        """三条规则保持共同候选口径，不伪造未请求的失败或零计数。"""
        _target, report, _interfaces = actual
        indexed = {(row.code, row.symbol): row for row in report.findings}
        helper = indexed.get(("QG001", expected))
        owner = indexed.get(("QG013", "module:sample.py"))
        chain = indexed.get(("QG168", "sample._root"))
        unrelated = indexed.get(("QG001", "sample._aux_0"))
        if any(row is None for row in (helper, owner, chain, unrelated)):
            return False
        return (
            all("async_usage" not in row.evidence for row in (helper, owner, unrelated))
            and "async_usage" not in chain.evidence["usage"][expected]
            and owner.evidence["ephemeral_helpers"] == 5
            and chain.evidence["chain"]
            == ["sample.entry", "sample._root", "sample._middle", "sample._leaf"]
        )


class ExplicitAsyncCoverageCase(TestCase):
    """原三份 OPEN/receipt 通过真实 JSONL 对端进入显式 Graph。"""

    def __init__(self):
        """传输上下文持续到真实 Graph 返回，不替换任何生产查询函数。"""
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """quality_config 缺省的公开图路径继续要求完整原生投影。"""
        return normalized_topology

    def get_input_data(self):
        """复用原源码及固定协议，不把传输样本冒充原生 authority 验收。"""
        for mode in ("binding_open", "certified", "dispatch_open"):
            with async_helper_coverage_input(mode, explicit_graph=True) as graph:
                yield ((graph,), {})

    def get_output_data(self):
        """固定构造数、调度回执数及 OPEN 原因来自独立协议输入。"""
        yield (1, 0, "ConstructionBindingOpen")
        yield (1, 1, "DispatchUnavailable")
        yield (0, 0, "dispatch_domain_open")

    def equals(self, expected, actual):
        """检查原生投影身份与原始 OPEN；文件查询保留无关调用的边界。"""
        constructions, scheduled, reason = expected
        if len(actual.async_usage_queries) != 1:
            return False
        coverage = actual.async_usage_queries[0].as_dict()
        digest = hashlib.sha256(
            async_helper_source("unactivated_task").encode()
        ).hexdigest()
        calls = actual.deferred_async_calls
        tasks = tuple(task for call in calls for task in call.task_scheduling)
        return (
            coverage["path"] == "sample.py"
            and coverage["scope"] == "selected_file_async_usage"
            and coverage["source_sha256"] == digest
            and coverage["source_snapshot_sha256"] == "e" * 64
            and coverage["provider_run_sha256"] == "f" * 64
            and coverage["semantic_model_sha256"] == "d" * 64
            and coverage["status"] == "PARTIAL"
            and coverage["flow_analysis"]
            == (
                "not_required_without_witnessed_origins"
                if constructions == 0
                else "whole_file"
            )
            and reason in {row["reason"] for row in coverage["open_boundaries"]}
            and len(calls) == constructions
            and all(call.target_symbol_id == "sample._leaf" for call in calls)
            and all(
                call.source_sha256 == call.target_source_sha256 == digest
                for call in calls
            )
            and len(tasks) == scheduled
            and all(
                task.provider_model_sha256 == "d" * 64
                and task.model_content_sha256 == "a" * 64
                and task.model_manifest_sha256 == "b" * 64
                and task.model_configuration_sha256 == "c" * 64
                and task.model_preconditions
                == ("ACTIVATED_REVIEWED_DEFAULT_EVENT_LOOP",)
                for task in tasks
            )
        )


class SchedulingEvidenceReviewCase(TestCase):
    """独立调度是一项事实，单凭该事实不能证明短 helper 的设计必要性。"""

    def __init__(self):
        """纯投影策略对照不启动原生环境或额外进程。"""
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        """共享候选策略直接接受已有使用事实，不做原生运行时证明。"""
        return ephemeral_helper_candidate

    def get_input_data(self):
        """一个调用方的短内部 leaf 带调度正证，仍需审查完整 owner。"""
        evidence = HelperUsageEvidence(
            direct_callers=1,
            direct_call_sites=1,
            callable_consumers=0,
            protocol_edges=0,
            visibility="internal",
            exported=False,
            owner_id="module:sample.py",
            independent_task_sites=1,
        )
        yield (("function", "_leaf", 2, evidence, GuardConfig(), False), {})

    def get_output_data(self):
        """True 仅表示候选；例如 Event 握手仍不能机械替换成串行 await。"""
        yield True

    def equals(self, expected, actual):
        """只比较候选资格，不将其解释为业务可删除证明。"""
        return actual is expected
