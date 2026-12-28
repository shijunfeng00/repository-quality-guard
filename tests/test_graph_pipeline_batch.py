"""共享 Graph 参数值域、脚本聚合和事实增量合同。"""

from pathlib import Path

from rqgtest import CaseConfig, StatefulTestCase, TestCase

from runtime.src import evidence_parameters, field_must_flow, multilang, typed_consumers
from runtime.src.config import GuardConfig
from runtime.src.language_coverage import (
    language_coverage_rows,
    zero_config_native_capabilities,
)
from runtime.src.relation_graph import normalized_topology
from tests.utils.graph_pipeline_inputs import (
    AGGREGATE_INSTANCE,
    SCRIPT_RECEIPTS,
    ordered_script_findings,
    parameter_inputs,
    parameter_signature,
    script_aggregate_inputs,
    script_batches,
    script_coverage_input,
    script_fact_projection,
    script_facts,
    typed_field_inputs,
)


class ParameterGraphPipelineCase(TestCase):
    """局部返回值域、实际 None 与未修改 owner 增量合同。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return evidence_parameters.local_default_contract_findings

    def get_input_data(self):
        yield from parameter_inputs()

    def get_output_data(self):
        baseline = [
            ("mixed.local", "value", "unused_default"),
            ("owner.local", "value", "unreachable_none_guard"),
            ("owner.local", "value", "unused_default"),
            ("rebind.local", "value", "unused_default"),
            ("unknown.local", "value", "unused_default"),
        ]
        modified = [
            ("mixed.local", "value", "unused_default"),
            ("rebind.local", "value", "unused_default"),
            ("unknown.local", "value", "unused_default"),
        ]
        first_work = [["source.py", "stable.py"]]
        changed_work = [*first_work, ["source.py"]]
        cold_work = [*changed_work, ["source.py", "stable.py"]]
        observations = {}
        yield "first", None, baseline, first_work, observations
        yield "warm", "first", baseline, first_work, observations
        yield "changed", None, modified, changed_work, observations
        yield "cold", "changed", modified, cold_work, observations

    def equals(self, expected, actual):
        stage, same_as, signature, work, observations = expected
        observations[stage] = actual
        calls = evidence_parameters._evaluate_local_default_contracts.call_args_list
        return (
            parameter_signature(actual) == signature
            and [sorted(call.args[1]) for call in calls] == work
            and (same_as is None or actual == observations[same_as])
        )


class ScriptGraphPipelineCase(TestCase):
    """项目增量只重建更改的 TS 项目，并返回完整冷缓存事实。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return multilang._node_facts_batch

    def get_input_data(self):
        yield from script_batches()

    def get_output_data(self):
        facts = script_facts()
        observations = {}
        first_work = [[("alpha", "REBUILT"), ("beta", "REBUILT")]]
        warm_work = [*first_work, [("alpha", "REUSED"), ("beta", "REUSED")]]
        target_work = [*warm_work, [("alpha", "REBUILT"), ("beta", "REUSED")]]
        yield "initial", None, facts["initial"], first_work, observations
        yield "warm", "initial", facts["initial"], warm_work, observations
        yield "target", None, facts["target"], target_work, observations
        yield "cold", "target", facts["target"], target_work, observations

    def equals(self, expected, actual):
        stage, same_as, fixture, work, observations = expected
        (rows,) = actual
        observations[stage] = rows
        projects = [
            [
                (Path(row["config"]).parent.name, row["status"])
                for row in batch["projects"]
            ]
            for batch in SCRIPT_RECEIPTS.get()
        ]
        return (
            script_fact_projection(rows) == script_fact_projection(fixture)
            and projects == work
            and (same_as is None or rows == observations[same_as])
        )


class ScriptGraphAggregateCase(StatefulTestCase):
    """真实持久化、重复桶复用、增量发现和冷重建的完整对拍。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return multilang._ScriptAggregateIndex

    def get_input_data(self):
        yield from script_aggregate_inputs()

    def get_output_data(self):
        observations = {}
        growth = script_facts()["growth"]
        yield None, None, observations
        yield "initial", ["QG200"], observations
        yield None, None, observations
        yield None, None, observations
        yield None, None, observations
        yield "warm", (0, 0), observations
        yield None, None, observations
        yield "changed_files", 3, observations
        yield "target", ["QG195", "QG200"], observations
        yield "growth", growth, observations
        yield None, None, observations
        yield None, None, observations
        yield None, None, observations
        yield "cold", None, observations

    def equals(self, expected, actual):
        stage, value, observations = expected
        index = AGGREGATE_INSTANCE.get()
        if stage is None:
            return actual is None
        if stage == "changed_files":
            return actual is None and index.changed_files == value
        if stage == "initial":
            observations[stage] = actual
            return (
                sorted(row.code for row in actual) == value
                and index.evaluated_buckets > 0
            )
        if stage == "warm":
            return (
                actual == observations["initial"]
                and (index.changed_files, index.evaluated_buckets) == value
            )
        if stage == "growth":
            return (
                sorted(row.code for row in actual) == ["QG196"]
                and ordered_script_findings(actual) == value
            )
        if stage == "target":
            observations[stage] = ordered_script_findings(actual)
            return sorted(row.code for row in actual) == value
        return ordered_script_findings(actual) == observations["target"]


class ScriptGraphGrowthReferenceCase(TestCase):
    """全量脚本 diff 产生与持久化 index 一致的完整增长诊断。"""

    def get_enterpoint(self):
        return multilang._script_diff_findings

    def get_input_data(self):
        facts = script_facts()
        return (facts["initial"], facts["target"]), {}

    def get_output_data(self):
        return script_facts()["growth"]

    def equals(self, expected, actual):
        return ordered_script_findings(actual) == expected


class ScriptGraphLanguageCoverageCase(TestCase):
    """语法投影与编译器绑定事实需产生不同的覆盖状态。"""

    def get_enterpoint(self):
        return language_coverage_rows

    def get_input_data(self):
        for snapshot, syntax, target in script_coverage_input():
            for rows in (syntax, target):
                yield (snapshot, GuardConfig(), (), {}, {}, rows), {}

    def get_output_data(self):
        yield "NOT_MEASURED"
        yield "COMPILER_BINDINGS_OBSERVED_NOT_RUNTIME_PROOF"

    def equals(self, expected, actual):
        return actual[0]["status"] == expected


class ScriptGraphNativeCoverageCase(TestCase):
    """语法投影不构成零配置原生能力。"""

    def get_enterpoint(self):
        return zero_config_native_capabilities

    def get_input_data(self):
        for snapshot, syntax, _ in script_coverage_input():
            coverage = [
                {
                    "language": "typescript",
                    "production_files": 3,
                    "test_files": 0,
                    "provider": "typescript-compiler-api",
                    "status": "NOT_MEASURED",
                }
            ]
            yield (snapshot, coverage, {}, {}, syntax), {}

    def get_output_data(self):
        yield "NOT_MEASURED"

    def equals(self, expected, actual):
        return actual[0]["status"] == expected


class TypedFieldGraphPipelineCase(TestCase):
    """跨文件 schema 和字段初始化事实的冷暖对拍。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return normalized_topology

    def get_input_data(self):
        yield from typed_field_inputs()

    def get_output_data(self):
        first_fields = [("field.py", "MUST_AT_READ"), ("other.py", "MUST_AT_READ")]
        changed_fields = [("field.py", "UNKNOWN"), ("other.py", "MUST_AT_READ")]
        first_work = ([["field.py", "other.py"]], [["reader.py"]])
        changed_work = ([*first_work[0], ["field.py"]], [["reader.py"]] * 2)
        cold_work = ([*changed_work[0], ["field.py", "other.py"]], [["reader.py"]] * 3)
        observations = {}
        yield "first", None, True, first_fields, first_work, observations
        yield "warm", "first", True, first_fields, first_work, observations
        yield "changed", None, False, changed_fields, changed_work, observations
        yield "cold", "changed", False, changed_fields, cold_work, observations

    def equals(self, expected, actual):
        stage, same_as, required, fields, work, observations = expected
        observations[stage] = actual.typed_consumers, actual.field_initializations
        field_calls = (
            field_must_flow._evaluate_field_initialization_facts.call_args_list
        )
        typed_calls = typed_consumers._evaluate_typed_consumer_facts.call_args_list
        return (
            [(row.field, row.required) for row in actual.typed_consumers]
            == [("key", required)]
            and [
                (row.path.as_posix(), row.verdict)
                for row in actual.field_initializations
            ]
            == fields
            and (
                [sorted(call.args[2]) for call in field_calls],
                [sorted(call.args[3]) for call in typed_calls],
            )
            == work
            and (same_as is None or observations[stage] == observations[same_as])
        )
