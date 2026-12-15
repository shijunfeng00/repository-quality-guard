"""真实跨文件 Graph 的规则分区、撤销和完整报告对拍。"""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from rqgtest import CaseConfig, TestCase

from runtime.src import typed_producer_contract, typed_schema
from runtime.src.analysis_snapshot import directory_analysis_snapshot
from runtime.src.call_chain_rules import SingleUseChainRule, single_use_chain_findings
from runtime.src.config import GuardConfig
from runtime.src.relation_graph import RepositoryRelationGraph, normalized_topology
from runtime.src.rules import RuleEvaluator
from runtime.src.scanner import RepositoryScanner
from test_support.helper_usage_source import helper_usage_source


class GraphRuleLedgerBatchCase(TestCase):
    """共用生产规则执行，跨文件失效后保留完整当前报告。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        def graph_ledger_observation():
            """冷暖、上游 requiredness、调用关系、生产者删除共用一套完整扫描。"""
            with TemporaryDirectory(prefix="rqg-rule-ledger-") as directory:
                base = Path(directory)
                root = base / "repo"
                root.mkdir()
                schema = root / "schema.py"
                producer = root / "producer.py"
                caller = root / "caller.py"
                schema.write_text(
                    "from typing import TypedDict\nclass Record(TypedDict):\n    key: int\n"
                )
                producer.write_text(
                    "from schema import Record\ndef make() -> Record:\n    return {}\n"
                )
                (root / "reader.py").write_text(
                    "from schema import Record\ndef read(record: Record):\n    return record.get('key', 0)\n"
                )
                (root / "helper.py").write_text(
                    "def _helper(value):\n    return value + 1\n"
                )
                caller.write_text(
                    "from helper import _helper\ndef entry(value):\n    return _helper(value)\n"
                )
                (root / "chains.py").write_text(helper_usage_source("once"))
                (root / "stable.py").write_text(
                    "def retained(x):\n    return x.get('x', None)\n"
                )
                visits = {}
                current = []
                definitions = RuleEvaluator._definition_group_findings
                chains = SingleUseChainRule._evaluate_owner
                declarations = typed_schema._local_schema_declarations
                producers = typed_producer_contract._producer_rule_findings

                def definition_work(self, members):
                    current.append(("definition", members[0].path.as_posix()))
                    return definitions(self, members)

                def chain_work(self, members, eligible, topology, config):
                    current.append(("chain", eligible[members[0]][0].path.as_posix()))
                    return chains(self, members, eligible, topology, config)

                def schema_work(path, *args):
                    current.append(("schema", path))
                    return declarations(path, *args)

                def producer_work(tree, rows):
                    current.append(("producer", rows[0][0].path.as_posix()))
                    return producers(tree, rows)

                def scan(label, cache):
                    current.clear()
                    cfg = GuardConfig()
                    with patch.dict(
                        os.environ, {"REPO_QUALITY_GUARD_CACHE_DIR": str(base / cache)}
                    ):
                        snapshot = directory_analysis_snapshot(root, cfg)
                        graph = RepositoryRelationGraph(snapshot)
                        topology = normalized_topology(graph, quality_config=cfg)
                        report = (
                            RepositoryScanner(root, cfg, snapshot, topology=topology)
                            .scan()
                            .to_dict()
                        )
                        report["findings"].extend(
                            row.to_dict()
                            for row in single_use_chain_findings(root, cfg, topology)
                        )
                    visits[label] = sorted(set(current))
                    return report

                with (
                    patch.object(
                        RuleEvaluator, "_definition_group_findings", definition_work
                    ),
                    patch.object(SingleUseChainRule, "_evaluate_owner", chain_work),
                    patch.object(
                        typed_schema, "_local_schema_declarations", schema_work
                    ),
                    patch.object(
                        typed_producer_contract,
                        "_producer_rule_findings",
                        producer_work,
                    ),
                ):
                    initial = scan("initial", "warm")
                    warm = scan("warm", "warm")
                    schema.write_text(
                        "from typing import TypedDict\nclass Record(TypedDict, total=False):\n    key: int\n"
                    )
                    caller.write_text(
                        "from helper import _helper\ndef entry(value):\n    return _helper(value) + _helper(value)\n"
                    )
                    changed = scan("changed", "warm")
                    cold = scan("changed_cold", "cold")
                    schema.write_text(
                        "from typing import TypedDict\nclass Record(TypedDict):\n    key: int\n"
                    )
                    producer.unlink()
                    (root / "chains.py").write_text(helper_usage_source("callback"))
                    deleted = scan("deleted", "warm")
                    deleted_cold = scan("deleted_cold", "cold-deleted")

                def target(report, code, path):
                    return [
                        row
                        for row in report["findings"]
                        if row["code"] == code and row["path"] == path
                    ]

                def comparison(report):
                    """运行凭证必须属于真实运行；同源语义对拍仅排除每次运行身份。"""
                    from copy import deepcopy

                    result = deepcopy(report)
                    for row in result["findings"]:
                        native = row["evidence"].get("native_schema_reference")
                        if native is not None:
                            receipt = native.pop("provider_run_sha256")
                            if len(receipt) != 64 or len(bytes.fromhex(receipt)) != 32:
                                raise ValueError("原生运行身份无效")
                    return result

                return {
                    "complete_equality": (
                        comparison(initial) == comparison(warm),
                        comparison(changed) == comparison(cold),
                        comparison(deleted) == comparison(deleted_cold),
                    ),
                    "producer": tuple(
                        bool(target(report, "QG216", "producer.py"))
                        for report in (initial, changed, deleted)
                    ),
                    "helper": tuple(
                        bool(target(report, "QG001", "helper.py"))
                        for report in (initial, changed, deleted)
                    ),
                    "chain": tuple(
                        bool(target(report, "QG168", "chains.py"))
                        for report in (initial, changed, deleted)
                    ),
                    "retained": bool(target(initial, "QG026", "stable.py"))
                    and target(initial, "QG026", "stable.py")
                    == target(deleted, "QG026", "stable.py"),
                    "visits": visits,
                }

        return graph_ledger_observation

    def get_input_data(self):
        yield (), {}

    def get_output_data(self):
        yield True

    def equals(self, expected, actual):
        visits = actual["visits"]
        return (
            expected
            and actual["complete_equality"] == (True, True, True)
            and actual["producer"] == (True, False, False)
            and actual["helper"] == (True, False, False)
            and actual["chain"] == (True, True, False)
            and actual["retained"]
            and not visits["warm"]
            and ("definition", "helper.py") in visits["changed"]
            and ("schema", "schema.py") in visits["changed"]
            and ("schema", "producer.py") not in visits["changed"]
            and ("chain", "chains.py") not in visits["changed"]
            and ("definition", "stable.py") not in visits["changed"]
            and ("definition", "stable.py") not in visits["deleted"]
        )


class RegistrationGraphLedgerCase(TestCase):
    """协议证据从已认证变为未知，随后恢复；源码完全不变。"""

    def __init__(self):
        super().__init__(config=CaseConfig(process="main"))

    def get_enterpoint(self):
        def registration_ledger_observation():
            """外部注册身份变化使完全未改的 helper 重新评估。"""
            from runtime.src.python_dependency_facts import (
                StaticPythonDependencyResolver,
            )
            from test_support.framework_registration_inputs import (
                MODEL_SOURCE,
                SQL_SOURCE,
            )

            with TemporaryDirectory(prefix="rqg-registration-ledger-") as directory:
                base = Path(directory)
                root = base / "repo"
                root.mkdir()
                deps = base / "deps"
                deps.mkdir()
                (root / "model.py").write_text(MODEL_SOURCE)
                (root / "sql.py").write_text(SQL_SOURCE)
                (root / "stable.py").write_text(
                    "def retained(x):\n    return x.get('x', None)\n"
                )
                contracts = {
                    "pydantic/main.pyi": "class BaseModel: ...\n",
                    "pydantic/functional_validators.pyi": "def field_validator(*fields: str, mode: str = 'after'): ...\n",
                    "sqlalchemy/event/api.pyi": "def listens_for(target, identifier: str): ...\n",
                    "sqlalchemy/pool/events.pyi": "class PoolEvents:\n    def connect(self, connection, record): ...\n",
                }
                for relative, content in contracts.items():
                    path = deps / relative
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(content)
                visits = []
                current = []
                original = RuleEvaluator._definition_group_findings

                def evaluate(self, members):
                    current.append(members[0].path.as_posix())
                    return original(self, members)

                def scan(cache):
                    current.clear()
                    config = GuardConfig(require_docstrings=False)
                    with patch.dict(
                        os.environ, {"REPO_QUALITY_GUARD_CACHE_DIR": str(base / cache)}
                    ):
                        snapshot = directory_analysis_snapshot(root, config)
                        topology = normalized_topology(
                            RepositoryRelationGraph(snapshot),
                            StaticPythonDependencyResolver((deps,)),
                            quality_config=config,
                        )
                        report = (
                            RepositoryScanner(root, config, snapshot, topology)
                            .scan()
                            .to_dict()
                        )
                    visits.append(sorted(current))
                    hooks = sorted(
                        edge.target_id
                        for edge in topology.edges
                        if edge.kind == "protocol_hook"
                        and edge.source_id.endswith("._hook")
                    )
                    findings = sorted(
                        row["path"]
                        for row in report["findings"]
                        if row["code"] == "QG001" and row["symbol"].endswith("._hook")
                    )
                    return (hooks, findings)

                with patch.object(
                    RuleEvaluator, "_definition_group_findings", evaluate
                ):
                    first = scan("warm")
                    warm = scan("warm")
                    for relative in (
                        "pydantic/functional_validators.pyi",
                        "sqlalchemy/event/api.pyi",
                    ):
                        (deps / relative).unlink()
                    changed = scan("warm")
                    cold = scan("cold")
                    for relative in (
                        "pydantic/functional_validators.pyi",
                        "sqlalchemy/event/api.pyi",
                    ):
                        (deps / relative).write_text(contracts[relative])
                    restored = scan("warm")
                return first, warm, changed, cold, restored, visits

        return registration_ledger_observation

    def get_input_data(self):
        yield (), {}

    def get_output_data(self):
        yield True

    def equals(self, expected, actual):
        first, warm, changed, cold, restored, visits = actual
        return (
            expected
            and first
            == warm
            == restored
            == (
                [
                    "external:pydantic.functional_validators.field_validator",
                    "external:sqlalchemy.event.api.listens_for",
                ],
                [],
            )
            and changed == cold == ([], [])
            and visits
            == [
                ["model.py", "sql.py", "stable.py"],
                [],
                ["model.py", "sql.py"],
                ["model.py", "sql.py", "stable.py"],
                [],
            ]
        )
