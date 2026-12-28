"""真实跨文件 Graph 的规则分区、撤销和完整报告对拍。"""

from unittest.mock import patch

from rqgtest import CaseConfig, TestCase

from runtime.src import typed_producer_contract, typed_schema
from runtime.src.call_chain_rules import SingleUseChainRule, single_use_chain_findings
from runtime.src.relation_graph import normalized_topology
from runtime.src.rules import RuleEvaluator
from runtime.src.scanner import RepositoryScanner
from tests.utils.graph_rule_ledger_inputs import (
    graph_ledger_inputs,
    registration_ledger_inputs,
    report_comparison,
    target_findings,
)


class GraphRuleLedgerBatchCase(TestCase):
    """跨文件失效后保留扫描器的完整当前报告和未修改定义的复用。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return RepositoryScanner.scan

    def get_input_data(self):
        for snapshot, graph, config in graph_ledger_inputs():
            topology = normalized_topology(graph, quality_config=config)
            scanner = RepositoryScanner(
                snapshot.root, config, snapshot, topology=topology
            )
            with (
                patch.object(
                    RuleEvaluator,
                    "_definition_group_findings",
                    autospec=True,
                    side_effect=RuleEvaluator._definition_group_findings,
                ),
                patch.object(
                    typed_producer_contract,
                    "_producer_rule_findings",
                    wraps=typed_producer_contract._producer_rule_findings,
                ),
            ):
                yield (scanner,), {}

    def get_output_data(self):
        observations = {}
        yield "initial", None, True, observations
        yield "warm", "initial", True, observations
        yield "changed", None, False, observations
        yield "changed_cold", "changed", False, observations
        yield "deleted", None, False, observations
        yield "deleted_cold", "deleted", False, observations

    def equals(self, expected, actual):
        stage, same_as, expected_present, observations = expected
        report = report_comparison(actual.to_dict())
        observations[stage] = report
        findings = report["findings"]
        definitions = {
            call.args[1][0].path.as_posix()
            for call in RuleEvaluator._definition_group_findings.call_args_list
        }
        producer_calls = typed_producer_contract._producer_rule_findings.call_args_list
        if stage == "warm" and (definitions or producer_calls):
            return False
        if stage == "changed" and (
            "helper.py" not in definitions or "stable.py" in definitions
        ):
            return False
        retained = target_findings(findings, "QG026", "stable.py")
        if stage == "initial" and not retained:
            return False
        if stage == "deleted" and (
            "stable.py" in definitions
            or retained
            != target_findings(
                observations["initial"]["findings"], "QG026", "stable.py"
            )
        ):
            return False
        return (
            bool(target_findings(findings, "QG216", "producer.py")) == expected_present
            and bool(target_findings(findings, "QG001", "helper.py"))
            == expected_present
            and (same_as is None or report == observations[same_as])
        )


class GraphRuleLedgerChainCase(TestCase):
    """完整 QG168 结果随 callback 转换撤销，未改 owner 复用。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return single_use_chain_findings

    def get_input_data(self):
        for snapshot, graph, config in graph_ledger_inputs():
            topology = normalized_topology(graph, quality_config=config)
            with patch.object(
                SingleUseChainRule,
                "_evaluate_owner",
                autospec=True,
                side_effect=SingleUseChainRule._evaluate_owner,
            ):
                yield (snapshot.root, config, topology), {}

    def get_output_data(self):
        observations = {}
        yield "initial", None, True, observations
        yield "warm", "initial", True, observations
        yield "changed", None, True, observations
        yield "changed_cold", "changed", True, observations
        yield "deleted", None, False, observations
        yield "deleted_cold", "deleted", False, observations

    def equals(self, expected, actual):
        stage, same_as, expected_present, observations = expected
        findings = report_comparison({"findings": [row.to_dict() for row in actual]})[
            "findings"
        ]
        observations[stage] = findings
        owners = {
            call.args[2][call.args[1][0]][0].path.as_posix()
            for call in SingleUseChainRule._evaluate_owner.call_args_list
        }
        return (
            bool(target_findings(findings, "QG168", "chains.py")) == expected_present
            and (stage != "warm" or not owners)
            and (stage != "changed" or "chains.py" not in owners)
            and (same_as is None or findings == observations[same_as])
        )


class GraphRuleLedgerSchemaWorkCase(TestCase):
    """仅改变 schema 声明分区时保留未修改生产者的已解析声明。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return normalized_topology

    def get_input_data(self):
        for _, graph, config in graph_ledger_inputs():
            with patch.object(
                typed_schema,
                "_local_schema_declarations",
                wraps=typed_schema._local_schema_declarations,
            ):
                yield (graph,), {"quality_config": config}

    def get_output_data(self):
        for stage in (
            "initial",
            "warm",
            "changed",
            "changed_cold",
            "deleted",
            "deleted_cold",
        ):
            yield stage

    def equals(self, expected, actual):
        declarations = {
            call.args[0]
            for call in typed_schema._local_schema_declarations.call_args_list
        }
        if expected == "warm":
            return not declarations
        if expected == "changed":
            return "schema.py" in declarations and "producer.py" not in declarations
        return bool(actual.typed_schema_fields)


class RegistrationGraphLedgerCase(TestCase):
    """外部注册身份变化使完全未改的 helper 重新评估。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return RepositoryScanner.scan

    def get_input_data(self):
        for snapshot, graph, config, resolver in registration_ledger_inputs():
            topology = normalized_topology(graph, resolver, quality_config=config)
            scanner = RepositoryScanner(snapshot.root, config, snapshot, topology)
            with patch.object(
                RuleEvaluator,
                "_definition_group_findings",
                autospec=True,
                side_effect=RuleEvaluator._definition_group_findings,
            ):
                yield (scanner,), {}

    def get_output_data(self):
        for visits in (
            ["model.py", "sql.py", "stable.py"],
            [],
            ["model.py", "sql.py"],
            ["model.py", "sql.py", "stable.py"],
            [],
        ):
            yield [], visits

    def equals(self, expected, actual):
        hook_findings, visits = expected
        return (
            sorted(
                row.path
                for row in actual.findings
                if row.code == "QG001" and row.symbol.endswith("._hook")
            )
            == hook_findings
            and sorted(
                call.args[1][0].path.as_posix()
                for call in RuleEvaluator._definition_group_findings.call_args_list
            )
            == visits
        )


class RegistrationGraphTopologyCase(TestCase):
    """协议边从已认证变为未知，并在同一份源代码上恢复。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        return normalized_topology

    def get_input_data(self):
        for _, graph, config, resolver in registration_ledger_inputs():
            yield (graph, resolver), {"quality_config": config}

    def get_output_data(self):
        hooks = [
            "external:pydantic.functional_validators.field_validator",
            "external:sqlalchemy.event.api.listens_for",
        ]
        yield from (hooks, hooks, [], [], hooks)

    def equals(self, expected, actual):
        return (
            sorted(
                edge.target_id
                for edge in actual.edges
                if edge.kind == "protocol_hook" and edge.source_id.endswith("._hook")
            )
            == expected
        )
