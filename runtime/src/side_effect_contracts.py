"""Source-bound side-effect API contracts for typed external receivers.

This module deliberately uses exact imported type identities. It does not infer
side effects from method verbs or receiver variable names. A recognized callsite
proves an API contract and its possible outcomes, not that the call executed.
"""

from __future__ import annotations

import ast
import hashlib
from dataclasses import dataclass

from .analysis_snapshot import RepositoryAnalysisSnapshot
from .python_import_resolution import python_module_name
from .topology_facts import (
    RepositoryTopology,
    SideEffectFact,
    SideEffectState,
    SymbolFact,
)


@dataclass(frozen=True, slots=True)
class _ApiEffectContract:
    """One exact public API contract and its conditional completion outcomes."""

    operation: str
    failure_exceptions: tuple[str, ...] = ()
    cancellation_exceptions: tuple[str, ...] = ()
    success_effect: str = "normal return completes the documented operation"
    requires_await: bool = False


_API_EFFECT_CONTRACTS = {
    "queue.Queue.get": _ApiEffectContract(
        "CONSUME", success_effect="removes and returns one queued item"
    ),
    "queue.Queue.get_nowait": _ApiEffectContract(
        "CONSUME",
        ("queue.Empty",),
        success_effect="removes and returns one queued item",
    ),
    "queue.Queue.put": _ApiEffectContract(
        "PRODUCE", success_effect="adds one item to the queue"
    ),
    "queue.Queue.put_nowait": _ApiEffectContract(
        "PRODUCE", ("queue.Full",), success_effect="adds one item to the queue"
    ),
    "queue.SimpleQueue.get": _ApiEffectContract(
        "CONSUME", success_effect="removes and returns one queued item"
    ),
    "queue.SimpleQueue.put": _ApiEffectContract(
        "PRODUCE", success_effect="adds one item to the queue"
    ),
    "asyncio.Queue.get": _ApiEffectContract(
        "CONSUME",
        cancellation_exceptions=("asyncio.CancelledError",),
        success_effect="removes and returns one queued item",
        requires_await=True,
    ),
    "asyncio.Queue.get_nowait": _ApiEffectContract(
        "CONSUME",
        ("asyncio.QueueEmpty",),
        success_effect="removes and returns one queued item",
    ),
    "asyncio.Queue.put": _ApiEffectContract(
        "PRODUCE",
        cancellation_exceptions=("asyncio.CancelledError",),
        success_effect="adds one item to the queue",
        requires_await=True,
    ),
    "asyncio.Queue.put_nowait": _ApiEffectContract(
        "PRODUCE", ("asyncio.QueueFull",), success_effect="adds one item to the queue"
    ),
}


def _module_bindings(tree: ast.Module) -> tuple[dict[str, str], dict[str, str]]:
    """Resolve unique absolute module/type imports, rejecting module rebinding."""
    modules: dict[str, str] = {}
    types: dict[str, str] = {}
    seen: set[str] = set()
    duplicates: set[str] = set()
    rebound: set[str] = set()

    class ModuleWrites(ast.NodeVisitor):
        """Collect module-scope writes without entering nested lexical scopes."""

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            rebound.add(node.name)

        visit_AsyncFunctionDef = visit_FunctionDef
        visit_ClassDef = visit_FunctionDef

        def visit_Lambda(self, node: ast.Lambda) -> None:
            return

        def visit_Name(self, node: ast.Name) -> None:
            if isinstance(node.ctx, (ast.Store, ast.Del)):
                rebound.add(node.id)

    for statement in tree.body:
        if isinstance(statement, ast.Import):
            for item in statement.names:
                alias = item.asname or item.name.split(".", 1)[0]
                if alias in seen:
                    duplicates.add(alias)
                seen.add(alias)
                modules[alias] = (
                    item.name if item.asname else item.name.split(".", 1)[0]
                )
        elif isinstance(statement, ast.ImportFrom) and statement.level == 0:
            module = statement.module or ""
            for item in statement.names:
                alias = item.asname or item.name
                if alias in seen:
                    duplicates.add(alias)
                seen.add(alias)
                if item.name != "*":
                    types[alias] = f"{module}.{item.name}".strip(".")
        else:
            collector = ModuleWrites()
            collector.visit(statement)

    invalid = duplicates | rebound
    return (
        {name: value for name, value in modules.items() if name not in invalid},
        {name: value for name, value in types.items() if name not in invalid},
    )


def _qualified_type(
    annotation: ast.expr | None,
    modules: dict[str, str],
    types: dict[str, str],
) -> str | None:
    """Resolve a directly imported receiver type without evaluating annotations."""
    if isinstance(annotation, ast.Subscript):
        return _qualified_type(annotation.value, modules, types)
    if isinstance(annotation, ast.Name):
        return types.get(annotation.id)
    if isinstance(annotation, ast.Attribute) and isinstance(annotation.value, ast.Name):
        module = modules.get(annotation.value.id)
        return f"{module}.{annotation.attr}" if module else None
    return None


def _function_declarations(
    snapshot: RepositoryAnalysisSnapshot, topology: RepositoryTopology
) -> tuple[tuple[SymbolFact, ast.FunctionDef | ast.AsyncFunctionDef, ast.Module], ...]:
    """Join top-level functions and direct class methods to exact graph symbols."""
    symbols = {
        (symbol.path.as_posix(), symbol.line): symbol
        for symbol in topology.symbols
        if symbol.language == "python"
        and symbol.kind in {"function", "method"}
        and not symbol.foreign
        and not symbol.nested
    }
    result = []
    for path in snapshot.paths:
        unit = snapshot.units[path]
        if unit.tree is None:
            continue
        declarations: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
        for statement in unit.tree.body:
            if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
                declarations.append(statement)
            elif isinstance(statement, ast.ClassDef):
                declarations.extend(
                    child
                    for child in statement.body
                    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                )
        for declaration in declarations:
            symbol = symbols.get((path, declaration.lineno))
            if symbol is not None and not declaration.decorator_list:
                result.append((symbol, declaration, unit.tree))
    return tuple(result)


def _assigned_names(declaration: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """Find parameter rebinding in one lexical body."""
    assigned: set[str] = set()

    class Writes(ast.NodeVisitor):
        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            return

        visit_AsyncFunctionDef = visit_FunctionDef
        visit_ClassDef = visit_FunctionDef
        visit_Lambda = visit_FunctionDef

        def visit_Name(self, node: ast.Name) -> None:
            if isinstance(node.ctx, (ast.Store, ast.Del)):
                assigned.add(node.id)

    visitor = Writes()
    for statement in declaration.body:
        visitor.visit(statement)
    return assigned


def _calls(
    declaration: ast.FunctionDef | ast.AsyncFunctionDef,
) -> tuple[tuple[ast.Call, ...], dict[ast.AST, ast.AST]]:
    """Collect calls and parent links in one pass, excluding nested scopes."""
    rows: list[ast.Call] = []
    parents: dict[ast.AST, ast.AST] = {}

    class Calls(ast.NodeVisitor):
        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            return

        visit_AsyncFunctionDef = visit_FunctionDef
        visit_ClassDef = visit_FunctionDef
        visit_Lambda = visit_FunctionDef
        visit_GeneratorExp = visit_FunctionDef
        visit_ListComp = visit_FunctionDef
        visit_SetComp = visit_FunctionDef
        visit_DictComp = visit_FunctionDef

        def generic_visit(self, node: ast.AST) -> None:
            for child in ast.iter_child_nodes(node):
                parents[child] = node
                self.visit(child)

        def visit_Call(self, node: ast.Call) -> None:
            rows.append(node)
            self.generic_visit(node)

    visitor = Calls()
    for statement in declaration.body:
        visitor.visit(statement)
    return tuple(rows), parents


def _call_argument(
    call: ast.Call, position: int, keyword: str, default: ast.expr
) -> ast.expr:
    """Return one literal argument expression or its documented default."""
    if len(call.args) > position:
        return call.args[position]
    for item in call.keywords:
        if item.arg == keyword:
            return item.value
    return default


def _contract_for_call(api_id: str, call: ast.Call) -> _ApiEffectContract | None:
    """Apply conditional exception contracts from the exact API signature."""
    contract = _API_EFFECT_CONTRACTS.get(api_id)
    if contract is None:
        return None
    failures = list(contract.failure_exceptions)
    if api_id in {"queue.Queue.get", "queue.SimpleQueue.get"}:
        block = _call_argument(call, 0, "block", ast.Constant(True))
        timeout = _call_argument(call, 1, "timeout", ast.Constant(None))
        blocks_forever = isinstance(block, ast.Constant) and block.value is True
        no_timeout = isinstance(timeout, ast.Constant) and timeout.value is None
        if not (blocks_forever and no_timeout):
            failures.append("queue.Empty")
    elif api_id == "queue.Queue.put":
        block = _call_argument(call, 1, "block", ast.Constant(True))
        timeout = _call_argument(call, 2, "timeout", ast.Constant(None))
        blocks_forever = isinstance(block, ast.Constant) and block.value is True
        no_timeout = isinstance(timeout, ast.Constant) and timeout.value is None
        if not (blocks_forever and no_timeout):
            failures.append("queue.Full")
    return _ApiEffectContract(
        contract.operation,
        tuple(dict.fromkeys(failures)),
        contract.cancellation_exceptions,
        contract.success_effect,
        contract.requires_await,
    )


def side_effect_facts(
    snapshot: RepositoryAnalysisSnapshot,
    topology: RepositoryTopology,
) -> tuple[SideEffectFact, ...]:
    """Project exact typed API effects into the shared repository topology.

    Known contracts emit ATTEMPT plus their conditional normal-return COMMIT,
    documented FAILURE, and CANCEL states. Typed external APIs without a known
    effect contract remain UNKNOWN. Unannotated/name-only receivers are omitted.
    """
    local_modules = {python_module_name(path) for path in snapshot.paths}
    results: set[SideEffectFact] = set()
    for symbol, declaration, tree in _function_declarations(snapshot, topology):
        modules, types = _module_bindings(tree)
        assigned = _assigned_names(declaration)
        calls, parents = _calls(declaration)
        receiver_types: dict[str, str] = {}
        arguments = (
            *declaration.args.posonlyargs,
            *declaration.args.args,
            *declaration.args.kwonlyargs,
        )
        for argument in arguments:
            resolved = _qualified_type(argument.annotation, modules, types)
            if resolved is not None and argument.arg not in assigned:
                receiver_types[argument.arg] = resolved
        if not receiver_types:
            continue
        source = snapshot.units[symbol.path.as_posix()].source
        digest = hashlib.sha256(source.encode()).hexdigest()
        for call in calls:
            target = call.func
            if not isinstance(target, ast.Attribute) or not isinstance(
                target.value, ast.Name
            ):
                continue
            receiver = target.value.id
            receiver_type = receiver_types.get(receiver)
            if receiver_type is None:
                continue
            api_id = f"{receiver_type}.{target.attr}"
            contract = _contract_for_call(api_id, call)
            if contract is not None:
                if contract.requires_await:
                    parent = parents.get(call)
                    if isinstance(parent, ast.Expr) and parent.value is call:
                        # Calling an async API only creates a coroutine. A discarded
                        # coroutine never enters the API operation.
                        continue
                    if not isinstance(parent, ast.Await) or parent.value is not call:
                        # Aliased, returned, wrapped or scheduled coroutines may be
                        # awaited elsewhere; preserve the exact API identity while
                        # leaving execution and outcome unresolved.
                        results.add(
                            SideEffectFact(
                                caller_symbol_id=symbol.symbol_id,
                                path=symbol.path,
                                line=call.lineno,
                                column=call.col_offset + 1,
                                source_sha256=digest,
                                receiver=receiver,
                                receiver_type=receiver_type,
                                api_id=api_id,
                                operation=contract.operation,
                                proof_status="PROVEN",
                                execution_certainty="MAY",
                                effect_states=(SideEffectState.UNKNOWN,),
                                witness=(
                                    f"stdlib-api:{api_id}",
                                    "async-call:coroutine-created",
                                    "async-execution:deferred-or-escaped",
                                ),
                            )
                        )
                        continue
                states = [SideEffectState.ATTEMPT, SideEffectState.COMMIT]
                if contract.failure_exceptions:
                    states.append(SideEffectState.FAILURE)
                if contract.cancellation_exceptions:
                    states.append(SideEffectState.CANCEL)
                results.add(
                    SideEffectFact(
                        caller_symbol_id=symbol.symbol_id,
                        path=symbol.path,
                        line=call.lineno,
                        column=call.col_offset + 1,
                        source_sha256=digest,
                        receiver=receiver,
                        receiver_type=receiver_type,
                        api_id=api_id,
                        operation=contract.operation,
                        proof_status="PROVEN",
                        execution_certainty="MAY",
                        effect_states=tuple(states),
                        witness=(
                            f"stdlib-api:{api_id}",
                            f"normal-return:{contract.success_effect}",
                            *(f"raises:{name}" for name in contract.failure_exceptions),
                            *(
                                f"cancels:{name}"
                                for name in contract.cancellation_exceptions
                            ),
                        ),
                    )
                )
                continue
            module = receiver_type.rpartition(".")[0]
            root_module = module.split(".", 1)[0]
            is_local = module in local_modules or any(
                candidate.startswith(module + ".") for candidate in local_modules
            )
            if is_local or root_module in {
                "builtins",
                "typing",
                "typing_extensions",
            }:
                continue
            results.add(
                SideEffectFact(
                    caller_symbol_id=symbol.symbol_id,
                    path=symbol.path,
                    line=call.lineno,
                    column=call.col_offset + 1,
                    source_sha256=digest,
                    receiver=receiver,
                    receiver_type=receiver_type,
                    api_id=api_id,
                    operation="UNKNOWN",
                    proof_status="UNKNOWN",
                    execution_certainty="MAY",
                    effect_states=(SideEffectState.UNKNOWN,),
                    witness=(
                        f"receiver-type:{receiver_type}",
                        "api-effect-contract:unavailable",
                    ),
                    capability="SOURCE_BOUND_EXTERNAL_API_EFFECT_UNKNOWN",
                )
            )
    return tuple(
        sorted(
            results,
            key=lambda item: (
                item.path.as_posix(),
                item.line,
                item.column,
                item.caller_symbol_id,
                item.api_id,
            ),
        )
    )
