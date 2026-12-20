from __future__ import annotations

import ast
from dataclasses import replace
from typing import TYPE_CHECKING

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
        *,
        pool=None,
    ) -> list[Finding]:
        """
        执行全部高级模块级和仓库级规则。

        Args:
            definitions: 基础扫描器收集的代码定义。
            facts: 各 Python 模块的源码与静态事实。
            pool: 仅用于无原生会话依赖的模块计算。

        Returns:
            高级规则产生的发现列表。
        """
        parsed = parse_modules(facts)
        private_ownership = private_class_ownership(parsed)
        contracts = collect_state_contracts(parsed, self.config)
        collect_registered_tools(parsed, self.config, self.signals)
        state_boundary = StateBoundaryEvaluator(parsed, self.config)
        findings: list[Finding] = []
        tasks = {}
        if pool is not None:
            for module in sorted(
                parsed, key=lambda item: len(item.facts.source), reverse=True
            ):
                # Never serialize live AST graphs, sessions, or cross-module topology.
                work = replace(
                    module.facts,
                    tree=None,
                    usages=[],
                    findings=[],
                    contracts=[],
                    external_api_lexical_bindings={},
                )
                tasks[work.path] = pool.submit(
                    _local_rules,
                    work,
                    contracts,
                    self.config,
                    self.signals.registered_tools,
                    self.inert_history_call is not None,
                    state_boundary,
                )
        for module in parsed:
            self.signals.callback_names_by_module[module.facts.module] = (
                module.callback_names
            )
            result = tasks.pop(module.facts.path).result() if pool is not None else None
            if result is None:
                findings.extend(
                    _evaluate_module(
                        self, module.facts, module.tree, contracts, module.parents
                    )
                )
                findings.extend(check_module_rules(module, self.config, self.signals))
                boundary_findings = state_boundary.check_module(module)
            else:
                local, signals, boundary_findings = result
                findings.extend(local)
                _merge_signals(self.signals, signals)
                # Keep multi-target prompt evidence on the original interpreter.
                if self.config.enable_prompt_rules:
                    findings.extend(
                        check_module_rules(module, self.config, self.signals)
                    )
            findings.extend(
                check_private_boundary_rules(
                    module,
                    private_ownership,
                    self.config.project_name,
                    self.receiver_facts,
                    member_contracts_for_path(self.topology, module.facts.path),
                )
            )
            findings.extend(boundary_findings)
        findings.extend(check_state_write_types(self.signals))
        findings.extend(
            check_repository_architecture(definitions, self.signals, self.config)
        )
        return findings


def _evaluate_module(
    evaluator: AdvancedRuleEvaluator,
    facts: ModuleFacts,
    tree: ast.Module,
    contracts: dict[str, StateContract],
    call_parents: dict[ast.AST, ast.AST],
) -> list[Finding]:
    """
    对单个模块执行函数和类级高级规则。

    Args:
        evaluator: 持有规则配置、汇总信号和可选原生证据的执行器。
        facts: 当前模块静态事实。
        tree: 当前模块 AST。
        contracts: 仓库状态类型契约。
        call_parents: 当前模块已构建的 AST 父节点映射。

    Returns:
        当前模块产生的高级规则发现列表。
    """
    findings: list[Finding] = []
    boundary = is_boundary_module(
        facts.module, evaluator.config.boundary_module_markers
    )
    call_candidates = dynamic_execution_candidate_roots(tree)
    for node, qualname, class_name in iter_scoped_definitions(tree):
        if isinstance(node, ast.ClassDef):
            findings.extend(
                check_class_rules(
                    facts,
                    node,
                    qualname,
                    evaluator.config,
                    evaluator.signals,
                )
            )
            continue
        findings.extend(check_signature_rules(facts, node, qualname, evaluator.config))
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
                evaluator.inert_history_call,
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
                evaluator.config,
                evaluator.signals,
                evaluator.inert_history_call,
            )
        )
    return findings


class _RequiresNativeProof(Exception):
    """The owning process must evaluate this module with the live Graph session."""


def _request_proof(path: str, call: ast.Call) -> bool:
    """Return the entire unit to the owner before applying a native-dependent decision."""
    raise _RequiresNativeProof


def _local_rules(facts, contracts, config, tools, needs_proof, boundary):
    """Evaluate one isolated module without using the owner’s live Graph session.

    Args:
        facts: Source and collected inputs for one immutable unit.
        contracts: Shared state contracts.
        config: Effective profile.
        tools: Registered tool names.
        needs_proof: Whether the owner has a native evidence reader.
        boundary: Profile-specific state boundary facts.
    Returns:
        Ordered module results and local signals, or None when native evidence is needed.
    """
    facts.tree = ast.parse(facts.source, filename=str(facts.path), type_comments=True)
    (module,) = parse_modules([facts])
    evaluator = AdvancedRuleEvaluator(config, _request_proof if needs_proof else None)
    signals = evaluator.signals
    signals.registered_tools = tools
    signals.callback_names_by_module[facts.module] = module.callback_names
    try:
        findings = _evaluate_module(
            evaluator, facts, module.tree, contracts, module.parents
        )
    except _RequiresNativeProof:
        return None
    if not config.enable_prompt_rules:
        findings.extend(check_module_rules(module, config, signals))
    return findings, signals, boundary.check_module(module)


def _merge_signals(target: RepositorySignals, source: RepositorySignals) -> None:
    """Reduce module-local observations in the original scan order.

    Args:
        target: Repository observations consumed after all modules complete.
        source: Observations of exactly one module.
    """
    for target_map, local_map in (
        (target.env_reads, source.env_reads),
        (target.config_defaults, source.config_defaults),
        (target.state_writes, source.state_writes),
        (target.subclass_bases, source.subclass_bases),
        (target.prompt_literals, source.prompt_literals),
        (target.module_constants, source.module_constants),
    ):
        for name, items in local_map.items():
            target_map[name].extend(items)
    target.abstract_classes.update(source.abstract_classes)
    target.referenced_names.update(source.referenced_names)
