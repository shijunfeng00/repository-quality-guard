from __future__ import annotations

import ast
from typing import TYPE_CHECKING

from .ast_utils import parent_nodes
from .agent_rules import (
    check_agent_rules,
    check_state_write_types,
    collect_registered_tools,
    collect_state_contracts,
)
from .state_boundary_rules import StateBoundaryEvaluator
from .architecture_rules import check_repository_architecture
from .class_quality_rules import check_class_rules
from .config import GuardConfig
from .contract_rules import check_contract_rules, check_side_effect_rules
from .facts import ModuleFacts
from .model import Definition, Finding
from .reflection_member_contract import member_contracts_for_path
from .module_quality_rules import check_module_rules
from .policy_common import (
    RepositorySignals,
    StateContract,
    is_boundary_module,
    iter_scoped_definitions,
    parse_modules,
)
from .private_boundary_rules import (
    check_private_boundary_rules,
    private_class_ownership,
)
from .return_rules import check_return_rules
from .signature_rules import (
    check_call_safety_rules,
    check_signature_rules,
    dynamic_execution_candidate_roots,
)


if TYPE_CHECKING:
    from .native_inert_calls import InertCallProof
    from .topology_facts import RepositoryTopology


class AdvancedRuleEvaluator:
    """
    协调契约、架构、Agent 和调用安全类静态规则。

    该评估器只负责编排。具体判断分布在签名、契约、架构和 Agent
    专项模块中，避免把全部规则堆入单个超大文件。
    """

    def __init__(
        self,
        config: GuardConfig,
        inert_history_call: InertCallProof | None = None,
        topology: RepositoryTopology | None = None,
    ) -> None:
        """
        初始化高级规则评估器。

        Args:
            config: 当前仓库质量检查配置。
            inert_history_call: 已验证的无副作用调用证据。
            topology: 可选的共享源码关系和字段观察事实。

        Returns:
            None。
        """
        self.config = config
        self.topology = topology
        self.inert_history_call = inert_history_call
        self.receiver_facts = None
        if topology is not None:
            facts_by_path = {}
            for fact in topology.instance_field_accesses:
                facts_by_path.setdefault(fact.path.as_posix(), []).append(fact)
            self.receiver_facts = (
                {item.symbol_id: item for item in topology.symbols},
                facts_by_path,
            )
        self.signals = RepositorySignals()

    def evaluate(
        self,
        definitions: list[Definition],
        facts: list[ModuleFacts],
    ) -> list[Finding]:
        """
        执行全部高级模块级和仓库级规则。

        Args:
            definitions: 基础扫描器收集的代码定义。
            facts: 各 Python 模块的源码与静态事实。

        Returns:
            高级规则产生的发现列表。
        """
        parsed = parse_modules(facts)
        private_ownership = private_class_ownership(parsed)
        contracts = collect_state_contracts(parsed, self.config)
        collect_registered_tools(parsed, self.config, self.signals)
        state_boundary = StateBoundaryEvaluator(parsed, self.config)
        findings: list[Finding] = []
        for module in parsed:
            self.signals.callback_names_by_module[module.facts.module] = (
                module.callback_names
            )
            findings.extend(self._evaluate_module(module.facts, module.tree, contracts))
            findings.extend(check_module_rules(module, self.config, self.signals))
            findings.extend(
                check_private_boundary_rules(
                    module,
                    private_ownership,
                    self.config.project_name,
                    self.receiver_facts,
                    member_contracts_for_path(self.topology, module.facts.path),
                )
            )
            findings.extend(state_boundary.check_module(module))
        findings.extend(check_state_write_types(self.signals))
        findings.extend(
            check_repository_architecture(definitions, self.signals, self.config)
        )
        return findings

    def _evaluate_module(
        self,
        facts: ModuleFacts,
        tree: ast.Module,
        contracts: dict[str, StateContract],
    ) -> list[Finding]:
        """
        对单个模块执行函数和类级高级规则。

        Args:
            facts: 当前模块静态事实。
            tree: 当前模块 AST。
            contracts: 仓库状态类型契约。

        Returns:
            当前模块产生的高级规则发现列表。
        """
        findings: list[Finding] = []
        boundary = is_boundary_module(facts.module, self.config.boundary_module_markers)
        call_parents = parent_nodes(tree)
        call_candidates = dynamic_execution_candidate_roots(tree)
        for node, qualname, class_name in iter_scoped_definitions(tree):
            if isinstance(node, ast.ClassDef):
                findings.extend(
                    check_class_rules(
                        facts,
                        node,
                        qualname,
                        self.config,
                        self.signals,
                    )
                )
                continue
            findings.extend(check_signature_rules(facts, node, qualname, self.config))
            findings.extend(check_return_rules(facts, node, qualname))
            if not boundary:
                findings.extend(check_contract_rules(facts, node, qualname))
            findings.extend(
                check_side_effect_rules(facts, node, qualname, allow_print=boundary)
            )
            findings.extend(
                check_call_safety_rules(
                    facts,
                    node,
                    qualname,
                    self.inert_history_call,
                    call_parents,
                    call_candidates,
                )
            )
            findings.extend(
                check_agent_rules(
                    facts,
                    node,
                    qualname,
                    class_name,
                    contracts,
                    self.config,
                    self.signals,
                    self.inert_history_call,
                )
            )
        return findings
