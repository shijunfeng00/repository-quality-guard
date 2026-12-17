"""从唯一 RepositoryAnalysisSnapshot 派生跨语言源级语法候选事实。

Tree-sitter 仅提供语法观察，不能替代 Python AST、TS/Clang 等原生语义
Provider 的类型或调用绑定。这里不读取磁盘、不维护第二份仓库图或源码 owner。
"""

from __future__ import annotations

from bisect import bisect_right

import ast
import hashlib
import ctypes
import sys
from pathlib import Path
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .analysis_snapshot import RepositoryAnalysisSnapshot

_NATIVE_KINDS: dict[str, dict[str, str]] = {
    "python": {
        "Module": "MODULE",
        "ClassDef": "TYPE",
        "FunctionDef": "FUNCTION",
        "AsyncFunctionDef": "FUNCTION",
        "Call": "CALL",
        "Assign": "ASSIGN",
        "AnnAssign": "ASSIGN",
        "AugAssign": "ASSIGN",
        "NamedExpr": "ASSIGN",
        "Return": "RETURN",
        "Import": "IMPORT",
        "ImportFrom": "IMPORT",
        "If": "CONTROL",
        "For": "CONTROL",
        "AsyncFor": "CONTROL",
        "While": "CONTROL",
        "Try": "CONTROL",
        "TryStar": "CONTROL",
        "With": "CONTROL",
        "AsyncWith": "CONTROL",
        "Match": "CONTROL",
    },
    "javascript": {
        "class_declaration": "TYPE",
        "class": "TYPE",
        "function_declaration": "FUNCTION",
        "function_expression": "FUNCTION",
        "arrow_function": "FUNCTION",
        "method_definition": "METHOD",
        "call_expression": "CALL",
        "assignment_expression": "ASSIGN",
        "variable_declarator": "ASSIGN",
        "return_statement": "RETURN",
        "import_statement": "IMPORT",
        "export_statement": "",
        "if_statement": "CONTROL",
        "for_statement": "CONTROL",
        "while_statement": "CONTROL",
        "do_statement": "CONTROL",
        "switch_statement": "CONTROL",
        "try_statement": "CONTROL",
    },
    "typescript": {},
    "tsx": {},
    "java": {
        "class_declaration": "TYPE",
        "interface_declaration": "TYPE",
        "enum_declaration": "TYPE",
        "record_declaration": "TYPE",
        "method_declaration": "METHOD",
        "constructor_declaration": "METHOD",
        "lambda_expression": "FUNCTION",
        "method_invocation": "CALL",
        "object_creation_expression": "CALL",
        "assignment_expression": "ASSIGN",
        "variable_declarator": "ASSIGN",
        "return_statement": "RETURN",
        "import_declaration": "IMPORT",
        "if_statement": "CONTROL",
        "for_statement": "CONTROL",
        "enhanced_for_statement": "CONTROL",
        "while_statement": "CONTROL",
        "do_statement": "CONTROL",
        "switch_expression": "CONTROL",
        "switch_statement": "CONTROL",
        "try_statement": "CONTROL",
        "catch_clause": "CONTROL",
        "switch_label": "CONTROL",
        "ternary_expression": "CONTROL",
    },
    "go": {
        "type_declaration": "TYPE",
        "type_spec": "TYPE",
        "function_declaration": "FUNCTION",
        "method_declaration": "METHOD",
        "call_expression": "CALL",
        "assignment_statement": "ASSIGN",
        "short_var_declaration": "ASSIGN",
        "var_spec": "ASSIGN",
        "return_statement": "RETURN",
        "import_declaration": "IMPORT",
        "if_statement": "CONTROL",
        "for_statement": "CONTROL",
        "expression_switch_statement": "CONTROL",
        "type_switch_statement": "CONTROL",
        "select_statement": "CONTROL",
    },
    "rust": {
        "struct_item": "TYPE",
        "enum_item": "TYPE",
        "trait_item": "TYPE",
        "impl_item": "",
        "type_item": "TYPE",
        "function_item": "FUNCTION",
        "function_signature_item": "METHOD",
        "mod_item": "MODULE",
        "call_expression": "CALL",
        "macro_invocation": "CALL",
        "assignment_expression": "ASSIGN",
        "let_declaration": "ASSIGN",
        "return_expression": "RETURN",
        "use_declaration": "IMPORT",
        "if_expression": "CONTROL",
        "for_expression": "CONTROL",
        "while_expression": "CONTROL",
        "match_expression": "CONTROL",
        "loop_expression": "CONTROL",
    },
    "c": {
        "struct_specifier": "TYPE",
        "enum_specifier": "TYPE",
        "function_definition": "FUNCTION",
        "call_expression": "CALL",
        "assignment_expression": "ASSIGN",
        "init_declarator": "ASSIGN",
        "return_statement": "RETURN",
        "preproc_include": "IMPORT",
        "if_statement": "CONTROL",
        "for_statement": "CONTROL",
        "while_statement": "CONTROL",
        "switch_statement": "CONTROL",
        "do_statement": "CONTROL",
    },
    "cpp": {},
}
_NATIVE_KINDS["typescript"] = {
    **_NATIVE_KINDS["javascript"],
    "interface_declaration": "TYPE",
    "type_alias_declaration": "TYPE",
    "enum_declaration": "TYPE",
    "abstract_class_declaration": "TYPE",
}
_NATIVE_KINDS["tsx"] = _NATIVE_KINDS["typescript"]
_NATIVE_KINDS["cpp"] = {
    **_NATIVE_KINDS["c"],
    "class_specifier": "TYPE",
    "namespace_definition": "MODULE",
    "using_declaration": "IMPORT",
    "template_declaration": "",
}
_GRAMMAR_NAMES = frozenset(_NATIVE_KINDS)


def _declared_syntax_name(node: object, source_bytes: bytes) -> str:
    """Read only a grammar-authored declaration name, never resolve a symbol.

    The C/C++ grammar stores a function name under one or more declarators,
    while other grammars expose a direct ``name`` field. A missing declarator
    does not justify inferring a name from arbitrary source text.
    """
    name_node = node.child_by_field_name("name")
    if name_node is None and node.type == "function_definition":
        declarator = node.child_by_field_name("declarator")
        while declarator is not None and declarator.type in {
            "function_declarator",
            "pointer_declarator",
            "reference_declarator",
            "parenthesized_declarator",
            "array_declarator",
        }:
            declarator = declarator.child_by_field_name("declarator")
        if declarator is not None and declarator.type in {
            "identifier",
            "field_identifier",
            "type_identifier",
            "qualified_identifier",
            "operator_name",
            "destructor_name",
        }:
            # A qualified declarator is an authored name, not a resolved
            # method or namespace binding. Preserve its exact spelling and
            # leave binding_proof UNKNOWN for the compiler Provider.
            name_node = declarator
    if name_node is None:
        return ""
    return source_bytes[name_node.start_byte : name_node.end_byte].decode("utf-8")


def _go_receiver_lexical_owner(node: object, source_bytes: bytes) -> str:
    """Read a Go method's explicitly authored named receiver, not its bound type.

    Anonymous, generic, or otherwise non-trivial receiver spellings remain
    UNKNOWN rather than making a guess about a symbol/type identity.
    """
    receiver = node.child_by_field_name("receiver")
    if receiver is None or len(receiver.named_children) != 1:
        return ""
    receiver_type = receiver.named_children[0].child_by_field_name("type")
    if receiver_type is None:
        return ""
    if receiver_type.type == "pointer_type":
        identifiers = [
            child
            for child in receiver_type.named_children
            if child.type == "type_identifier"
        ]
        if len(identifiers) != 1:
            return ""
        receiver_type = identifiers[0]
    if receiver_type.type != "type_identifier":
        return ""
    return source_bytes[receiver_type.start_byte : receiver_type.end_byte].decode(
        "utf-8"
    )


def _c_function_metrics(node: object, source_bytes: bytes) -> tuple[int, int]:
    """统计 C/C++ 函数的分支与嵌套，不跨越局部类和匿名函数。"""
    body = node.child_by_field_name("body")
    if body is None:
        return 0, 0
    branch_kinds = {
        "if_statement",
        "for_statement",
        "while_statement",
        "do_statement",
        "case_statement",
        "conditional_expression",
    }
    nesting_kinds = {
        "if_statement",
        "for_statement",
        "while_statement",
        "do_statement",
        "switch_statement",
    }
    nested_scopes = {
        "function_definition",
        "struct_specifier",
        "union_specifier",
        "lambda_expression",
        "class_specifier",
    }
    branch_kinds.update(("for_range_loop", "catch_clause"))
    nesting_kinds.update(("for_range_loop", "try_statement"))
    branches = 0
    max_nesting = 0
    stack = [(body, 0)]
    while stack:
        current, depth = stack.pop()
        if current is not body and current.type in nested_scopes:
            continue
        if current.type in branch_kinds:
            branches += 1
        if current.type == "binary_expression":
            operator = current.child_by_field_name("operator")
            if operator is not None and source_bytes[
                operator.start_byte : operator.end_byte
            ] in {b"&&", b"||"}:
                branches += 1
        next_depth = depth + (current.type in nesting_kinds)
        max_nesting = max(max_nesting, next_depth)
        stack.extend((child, next_depth) for child in reversed(current.named_children))
    return branches, max_nesting


def _go_function_metrics(node: object, source_bytes: bytes) -> tuple[int, int]:
    """统计 Go 函数的控制分支与最大嵌套层数。"""
    body = node.child_by_field_name("body")
    if body is None:
        return 0, 0
    branch_kinds = {
        "if_statement",
        "for_statement",
        "expression_case",
        "type_case",
        "communication_case",
        "default_case",
    }
    nesting_kinds = {
        "if_statement",
        "for_statement",
        "expression_switch_statement",
        "type_switch_statement",
        "select_statement",
    }
    branches = 0
    max_nesting = 0
    stack = [(body, 0)]
    while stack:
        current, depth = stack.pop()
        if current is not body and current.type == "func_literal":
            continue
        if current.type in branch_kinds:
            branches += 1
        if current.type == "binary_expression":
            operator = current.child_by_field_name("operator")
            if operator is not None and source_bytes[
                operator.start_byte : operator.end_byte
            ] in {b"&&", b"||"}:
                branches += 1
        next_depth = depth + (current.type in nesting_kinds)
        max_nesting = max(max_nesting, next_depth)
        stack.extend((child, next_depth) for child in reversed(current.named_children))
    return branches, max_nesting


def _rust_function_metrics(node: object, source_bytes: bytes) -> tuple[int, int]:
    """统计 Rust 函数的分支数与最大控制流嵌套。"""
    body = node.child_by_field_name("body")
    if body is None:
        return 0, 0
    branch_kinds = {
        "if_expression",
        "for_expression",
        "while_expression",
        "match_arm",
    }
    nesting_kinds = {
        "if_expression",
        "for_expression",
        "while_expression",
        "match_expression",
        "loop_expression",
    }
    nested_scopes = {
        "function_item",
        "closure_expression",
        "async_block",
        "mod_item",
        "impl_item",
        "trait_item",
    }
    branches = 0
    max_nesting = 0
    stack = [(body, 0)]
    while stack:
        current, depth = stack.pop()
        if current is not body and current.type in nested_scopes:
            continue
        if current.type in branch_kinds:
            branches += 1
        if current.type == "binary_expression":
            operator = current.child_by_field_name("operator")
            if operator is not None and source_bytes[
                operator.start_byte : operator.end_byte
            ] in {b"&&", b"||"}:
                branches += 1
        next_depth = depth + (current.type in nesting_kinds)
        max_nesting = max(max_nesting, next_depth)
        stack.extend((child, next_depth) for child in reversed(current.named_children))
    return branches, max_nesting


def _java_method_metrics(node: object, source_bytes: bytes) -> tuple[int, int]:
    """Count Java method branches and maximum control nesting from its real AST."""
    body = node.child_by_field_name("body")
    if body is None:
        return 0, 0
    branch_kinds = {
        "if_statement",
        "for_statement",
        "enhanced_for_statement",
        "while_statement",
        "do_statement",
        "catch_clause",
        "switch_label",
        "ternary_expression",
    }
    nesting_kinds = {
        "if_statement",
        "for_statement",
        "enhanced_for_statement",
        "while_statement",
        "do_statement",
        "switch_expression",
        "switch_statement",
        "try_statement",
    }
    nested_scopes = {
        "lambda_expression",
        "class_declaration",
        "interface_declaration",
        "enum_declaration",
        "record_declaration",
        "annotation_type_declaration",
        "class_body",
        "method_declaration",
        "constructor_declaration",
    }
    branches = 0
    max_nesting = 0
    stack = [(body, 0)]
    while stack:
        current, depth = stack.pop()
        if current is not body and current.type in nested_scopes:
            continue
        if current.type in branch_kinds:
            branches += 1
        if current.type == "binary_expression":
            operator = current.child_by_field_name("operator")
            if operator is not None and source_bytes[
                operator.start_byte : operator.end_byte
            ] in {b"&&", b"||"}:
                branches += 1
        next_depth = depth + (current.type in nesting_kinds)
        max_nesting = max(max_nesting, next_depth)
        stack.extend((child, next_depth) for child in reversed(current.named_children))
    return branches, max_nesting


@dataclass(frozen=True, slots=True)
class SyntaxFact:
    """保存单一仓库快照派生的源级语法事实。

    语法节点已被真实解析，故 syntax_proof 为 MUST；binding_proof 始终
    UNKNOWN，除非未来有独立编译器绑定见证，不得把语法事实升级为类型证明。
    source_sha256、原始节点名称、起止字节偏移与提供方用于复核来源身份。
    """

    node_id: str
    source_sha256: str
    path: str
    language: str
    kind: str
    raw_kind: str
    name: str
    scope: str
    line: int
    column: int
    end_line: int
    end_column: int
    start_byte: int
    end_byte: int
    provider: str
    provider_version: str
    syntax_proof: str
    binding_proof: str
    snapshot_label: str
    signature: str = ""
    branch_count: int | None = None
    max_nesting: int | None = None


def _node_id(path: str, digest: str, kind: str, start: int, end: int, raw: str) -> str:
    """为一次快照的节点位置及原生种类产生稳定标识。"""
    raw_identity = f"{path}\0{digest}\0{kind}\0{start}\0{end}\0{raw}".encode("utf-8")
    return "syntax:" + hashlib.sha256(raw_identity).hexdigest()[:24]


def offline_parser(grammar: str, path: str):
    """从本地语法缓存加载 Tree-sitter parser 和对应动态库。
    Args:
        grammar: 缓存中的 Tree-sitter 语法名称。
        path: 出错时用于报告的源码路径。

    Returns:
        持有动态库引用的 parser，确保解析期间库仍处于加载状态。

    Raises:
        RuntimeError: Tree-sitter 依赖或指定语法缓存缺失时抛出。
    """
    try:
        from tree_sitter import Language, Parser
        from tree_sitter_language_pack import cache_dir
    except ImportError as error:
        raise RuntimeError(
            "缺少离线 Tree-sitter 运行依赖；禁止无声丢弃事实"
        ) from error
    library_cache = Path(cache_dir())
    suffix = (
        ".dll"
        if sys.platform == "win32"
        else (".dylib" if sys.platform == "darwin" else ".so")
    )
    library_path = library_cache / f"libtree_sitter_{grammar}{suffix}"
    if not library_path.is_file():
        raise RuntimeError(
            f"Grammar 缓存缺失（拒绝联网）: {grammar}: {path}"
        )
    try:
        library = ctypes.CDLL(str(library_path))
        symbol = library[f"tree_sitter_{grammar}"]
        symbol.restype = ctypes.c_void_p
        grammar_pointer = symbol()
        if not grammar_pointer:
            raise RuntimeError("Grammar 符号指针为空")
        # Load exactly the cached native grammar, never the pack's
        # auto-fetching get_parser() path.
        return library, Parser(Language(grammar_pointer))
    except (OSError, AttributeError, ValueError, RuntimeError) as error:
        raise RuntimeError(
            f"Grammar 无法离线加载: {grammar}: {path}"
        ) from error


def project_source_syntax(
    snapshot: RepositoryAnalysisSnapshot,
    *,
    cpp_structure_only: bool = False,
) -> tuple[SyntaxFact, ...]:
    """只消费 Snapshot 已有源码；Python 直接复用 Snapshot AST。

    对非 Python 语言明确要求已安装的 Grammar；本函数不联网、不读磁盘，
    不证明类型、控制流到达关系或动态调用目标。未纳入 Snapshot 的语言不做虚假扫描。

    Args:
        snapshot: 拥有原始源码和 Python AST 的唯一仓库快照。
        cpp_structure_only: 只投影无需预处理即可确定结构的完整 C++ 单元。

    Returns:
        带源码哈希、原生节点身份和保守 UNKNOWN 绑定等级的只读记录。

    Raises:
        RuntimeError: 依赖或离线 Grammar 不存在、源码语法损坏时拒绝投影。
    """
    facts: list[SyntaxFact] = []
    for path in snapshot.paths:
        unit = snapshot.units[path]
        if unit.tree is None:
            continue
        digest = hashlib.sha256(unit.source.encode("utf-8")).hexdigest()
        offsets = [0]
        for line in unit.source.splitlines(keepends=True):
            offsets.append(offsets[-1] + len(line.encode("utf-8")))

        def visit(node: ast.AST, scope: str, parent_kind: str) -> None:
            """遍历唯一 Snapshot AST 并记录节点及所属作用域。

            Args:
                node: 真实 Python AST 节点。
                scope: 当前节点所在的已确认词法作用域。
                parent_kind: 实际父级语法类型。

            Returns:
                None；结果追加到当前快照的事实序列。
            """
            raw_kind = type(node).__name__
            kind = _NATIVE_KINDS["python"].get(raw_kind)
            if kind == "FUNCTION" and parent_kind == "ClassDef":
                kind = "METHOD"
            name = (
                node.name
                if isinstance(
                    node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
                )
                else ""
            )
            if isinstance(node, (ast.expr, ast.stmt)):
                line, column = node.lineno, node.col_offset
                end_line = node.end_lineno or line
                end_column = node.end_col_offset or 0
            else:
                line, column = 1, 0
                end_line = max(1, len(offsets) - 1)
                end_column = (
                    len(unit.source.splitlines()[-1].encode("utf-8"))
                    if unit.source.splitlines()
                    else 0
                )
            start_byte = offsets[line - 1] + column
            end_byte = offsets[end_line - 1] + end_column
            if kind:
                facts.append(
                    SyntaxFact(
                        _node_id(path, digest, kind, start_byte, end_byte, raw_kind),
                        digest,
                        path,
                        "python",
                        kind,
                        raw_kind,
                        name,
                        scope,
                        line,
                        column,
                        end_line,
                        end_column,
                        start_byte,
                        end_byte,
                        "python-ast",
                        "stdlib",
                        "MUST",
                        "UNKNOWN",
                        snapshot.label,
                    )
                )
            child_scope = (
                f"{scope}.{name}"
                if name
                and raw_kind in {"ClassDef", "FunctionDef", "AsyncFunctionDef"}
                and scope
                else (
                    name
                    if name
                    and raw_kind in {"ClassDef", "FunctionDef", "AsyncFunctionDef"}
                    else scope
                )
            )
            for field_name, field_value in ast.iter_fields(node):
                # Decorators, defaults, annotations and class bases belong to
                # the enclosing definition scope; only the body is lexically
                # inside the declared function or class.
                member_scope = child_scope
                if (
                    isinstance(
                        node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
                    )
                    and field_name != "body"
                ):
                    member_scope = scope
                if isinstance(field_value, ast.AST):
                    visit(field_value, member_scope, raw_kind)
                elif isinstance(field_value, list):
                    for child in field_value:
                        if isinstance(child, ast.AST):
                            visit(child, member_scope, raw_kind)

        visit(unit.tree, "", "")
    language_units = {**snapshot.language_units, **snapshot.syntax_candidate_units}
    if language_units:
        try:
            provider_version = version("tree-sitter-language-pack")
        except PackageNotFoundError as error:
            raise RuntimeError("缺少 tree-sitter-language-pack 运行依赖") from error
        # Reuse the native grammar and Parser within this single Snapshot pass.
        # Keep its CDLL alive with the Parser; never maintain a second snapshot.
        parsers = {}
        for path in sorted(language_units):
            unit = language_units[path]
            grammar = "tsx" if path.endswith(".tsx") else unit.language
            if grammar not in _GRAMMAR_NAMES:
                continue
            source_bytes = unit.source.encode("utf-8")
            digest = hashlib.sha256(source_bytes).hexdigest()
            line_starts = [0]
            line_starts.extend(
                offset + 1 for offset, byte in enumerate(source_bytes) if byte == 10
            )
            if grammar not in parsers:
                parsers[grammar] = offline_parser(grammar, path)
            tree = parsers[grammar][1].parse(source_bytes)
            root = tree.root_node
            if cpp_structure_only and grammar == "cpp" and root.has_error:
                continue
            projection_start = len(facts)
            requires_preprocessing = False
            if root.has_error:
                raise RuntimeError(f"语法存在错误，不能声称已获得可用投影: {path}")

            def walk(
                node: object,
                scope: str,
                enclosing_type: bool = False,
            ) -> None:
                """Read exact grammar syntax and its lexical declaration owner.

                Args:
                    node: Original node returned by the verified local grammar.
                    scope: Names of enclosing authored declarations, not resolved symbols.
                    enclosing_type: Whether the nearest declaration container is a
                        type/trait/implementation rather than a free function.

                Returns:
                    None; observed facts are appended to this snapshot's projection.
                """
                nonlocal requires_preprocessing
                raw_kind = node.type
                if (
                    cpp_structure_only
                    and raw_kind.startswith("preproc_")
                    and raw_kind != "preproc_include"
                ):
                    requires_preprocessing = True
                    return
                kind = (
                    "MODULE" if node is root else _NATIVE_KINDS[grammar].get(raw_kind)
                )
                if (
                    kind == "FUNCTION"
                    and enclosing_type
                    and (
                        (grammar == "rust" and raw_kind == "function_item")
                        or (grammar == "cpp" and raw_kind == "function_definition")
                    )
                ):
                    kind = "METHOD"
                name = _declared_syntax_name(node, source_bytes)
                if grammar == "go" and raw_kind == "method_declaration":
                    owner = _go_receiver_lexical_owner(node, source_bytes)
                    if owner:
                        scope = f"{scope}.{owner}" if scope else owner
                if grammar == "rust" and raw_kind == "impl_item":
                    implemented_type = node.child_by_field_name("type")
                    if implemented_type is not None and implemented_type.type in {
                        "type_identifier",
                        "scoped_type_identifier",
                    }:
                        name = source_bytes[
                            implemented_type.start_byte : implemented_type.end_byte
                        ].decode("utf-8")
                if kind:
                    start_line_index = bisect_right(line_starts, node.start_byte) - 1
                    end_line_index = bisect_right(line_starts, node.end_byte) - 1
                    start_line = start_line_index + 1
                    start_column = node.start_byte - line_starts[start_line_index]
                    end_line = end_line_index + 1
                    end_column = node.end_byte - line_starts[end_line_index]
                    signature = ""
                    branch_count = None
                    max_nesting = None
                    if grammar == "java" and raw_kind in {
                        "method_declaration",
                        "constructor_declaration",
                    }:
                        signature_parts = []
                        for field_name in ("type_parameters", "parameters"):
                            signature_node = node.child_by_field_name(field_name)
                            if signature_node is not None:
                                signature_parts.append(
                                    source_bytes[
                                        signature_node.start_byte : signature_node.end_byte
                                    ].decode("utf-8")
                                )
                        signature = "".join(signature_parts)
                        branch_count, max_nesting = _java_method_metrics(
                            node, source_bytes
                        )
                    elif grammar in {"c", "cpp"} and raw_kind == "function_definition":
                        branch_count, max_nesting = _c_function_metrics(
                            node, source_bytes
                        )
                    elif grammar == "go" and raw_kind in {
                        "function_declaration",
                        "method_declaration",
                    }:
                        branch_count, max_nesting = _go_function_metrics(
                            node, source_bytes
                        )
                    elif grammar == "rust" and raw_kind == "function_item":
                        branch_count, max_nesting = _rust_function_metrics(
                            node, source_bytes
                        )
                    facts.append(
                        SyntaxFact(
                            _node_id(
                                path,
                                digest,
                                kind,
                                node.start_byte,
                                node.end_byte,
                                raw_kind,
                            ),
                            digest,
                            path,
                            grammar,
                            kind,
                            raw_kind,
                            name,
                            scope,
                            start_line,
                            start_column,
                            end_line,
                            end_column,
                            node.start_byte,
                            node.end_byte,
                            "tree-sitter-language-pack",
                            provider_version,
                            "MUST",
                            "UNKNOWN",
                            snapshot.label,
                            signature,
                            branch_count,
                            max_nesting,
                        )
                    )
                declares_scope = bool(name) and (
                    kind in {"TYPE", "FUNCTION", "METHOD"}
                    or raw_kind in {"impl_item", "mod_item", "namespace_definition"}
                )
                next_scope = (
                    (f"{scope}.{name}" if scope else name) if declares_scope else scope
                )
                child_enclosing_type = enclosing_type
                if kind in {"FUNCTION", "METHOD"}:
                    child_enclosing_type = False
                elif raw_kind in {
                    "impl_item",
                    "trait_item",
                    "struct_specifier",
                    "class_specifier",
                    "union_specifier",
                }:
                    child_enclosing_type = True
                declaration_body = node.child_by_field_name("body")
                for child in node.named_children:
                    # A class header is evaluated/resolved in the enclosing
                    # lexical environment. The new class scope starts at its
                    # body, not at decorators, heritage or base-class clauses.
                    # Function parameters are deliberately unaffected: JS/TS
                    # default initializers have their own parameter scope.
                    in_enclosing_scope = (
                        raw_kind
                        in {
                            "class_declaration",
                            "abstract_class_declaration",
                            "class",
                            "class_specifier",
                            "struct_specifier",
                            "interface_declaration",
                            "record_declaration",
                            "enum_declaration",
                        }
                        and declaration_body is not None
                        and child != declaration_body
                    ) or (
                        raw_kind in {"method_definition", "method_declaration"}
                        and child.type in {"decorator", "modifiers"}
                    )
                    walk(
                        child,
                        scope if in_enclosing_scope else next_scope,
                        enclosing_type if in_enclosing_scope else child_enclosing_type,
                    )

            walk(root, "")
            if requires_preprocessing:
                # 互斥编译分支或本地宏不能相加，交回原生语义路径。
                del facts[projection_start:]
    return tuple(
        sorted(
            facts, key=lambda f: (f.path, f.start_byte, f.end_byte, f.kind, f.raw_kind)
        )
    )
