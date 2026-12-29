from __future__ import annotations

import ast
from collections import deque
from collections.abc import Iterable
from functools import cache

MAPPING_ANNOTATIONS = {
    "dict",
    "Dict",
    "Mapping",
    "MutableMapping",
    "TypedDict",
    "Json",
    "JSON",
}
TRIVIAL_WRAPPER_ASSIGN_RETURN_STATEMENTS = 2


def dotted_name(node: ast.AST) -> str:
    """
    提取名称或属性表达式的点分限定名称。

    Args:
        node: 待分析的 AST 节点。

    Returns:
        可解析时返回点分名称，否则返回空字符串。
    """
    parts: list[str] = []
    current = node
    while isinstance(current, ast.Attribute):
        parts.append(current.attr)
        current = current.value
    if isinstance(current, ast.Name):
        parts.append(current.id)
    else:
        return ""
    return ".".join(reversed(parts))


def inheritance_base_name(node: ast.AST) -> str:
    """Extract a declared base identity, omitting type parameters.

    Resolve only lexical Name/Attribute bases. Dynamic expressions stay unknown.

    Args:
        node: AST expression used as a class inheritance base.

    Returns:
        The dotted lexical identity, or an empty string when it is unresolved.
    """
    value = node.value if isinstance(node, ast.Subscript) else node
    return dotted_name(value)


def decorator_leaf(name: str) -> str:
    """Return the normalized leaf name of one resolved decorator.

    Args:
        name: Dotted decorator name such as ``abc.abstractmethod``.

    Returns:
        Lowercase final identifier without guessing by substring.
    """
    return name.rsplit(".", 1)[-1].lower()


def decorator_names(nodes: Iterable[ast.expr]) -> tuple[str, ...]:
    """
    提取装饰器表达式中的可解析名称。

    Args:
        nodes: 待分析的 AST 节点序列。

    Returns:
        按源码顺序排列的装饰器名称元组。
    """
    result: list[str] = []
    for node in nodes:
        target = node.func if isinstance(node, ast.Call) else node
        name = dotted_name(target)
        if name:
            result.append(name)
    return tuple(result)


@cache
def parent_nodes(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    """
    建立 AST 子节点到直接父节点的映射。

    Args:
        tree: 模块或子树根节点。

    Returns:
        子节点到父节点的映射。
    """
    # Preserve ast.walk order, including the last parent of shared operators.
    parents = {}
    pending = deque([tree])
    while pending:
        parent = pending.popleft()
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent
            pending.append(child)
    return parents


def enclosing_class_name(
    node: ast.AST,
    parents: dict[ast.AST, ast.AST],
) -> str:
    """
    查找节点最近的外层类名称。

    Args:
        node: 起始 AST 节点。
        parents: 子节点到父节点的映射。

    Returns:
        最近外层类名称；不存在时返回空字符串。
    """
    current = parents.get(node)
    while current is not None:
        if isinstance(current, ast.ClassDef):
            return current.name
        current = parents.get(current)
    return ""


def annotation_is_mapping(node: ast.expr | None) -> bool:
    """
    判断类型标注是否表示映射类结构。

    Args:
        node: 待分析的 AST 节点。

    Returns:
        标注表示映射结构时返回 True，否则返回 False。
    """
    if node is None:
        return False
    if isinstance(node, ast.Name):
        return node.id in MAPPING_ANNOTATIONS
    if isinstance(node, ast.Attribute):
        return node.attr in MAPPING_ANNOTATIONS
    if isinstance(node, ast.Subscript):
        return annotation_is_mapping(node.value)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return annotation_is_mapping(node.left) or annotation_is_mapping(node.right)
    return False


def assigned_names(node: ast.expr) -> set[str]:
    """
    提取赋值目标中包含的名称。

    Args:
        node: 待分析的 AST 节点。

    Returns:
        赋值目标中出现的名称集合。
    """
    if isinstance(node, ast.Name):
        return {node.id}
    if isinstance(node, (ast.Tuple, ast.List)):
        names: set[str] = set()
        for item in node.elts:
            names.update(assigned_names(item))
        return names
    return set()


def is_constant_default(node: ast.stmt) -> bool:
    """
    判断语句是否把异常转换为固定默认结果。

    Args:
        node: 待分析的 AST 节点。

    Returns:
        语句返回固定默认结果或 pass 时返回 True。
    """
    if isinstance(node, ast.Pass):
        return True
    if not isinstance(node, ast.Return):
        return False
    value = node.value
    return value is None or isinstance(
        value, (ast.Constant, ast.Dict, ast.List, ast.Set, ast.Tuple)
    )


def body_without_docstring(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> list[ast.stmt]:
    """
    返回排除首部 docstring 后的函数体。

    Args:
        node: 待分析的 AST 节点。

    Returns:
        不包含 docstring 语句的函数体列表。
    """
    body = list(node.body)
    has_docstring = (
        bool(body)
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    )
    return body[1:] if has_docstring else body


def _property_private_target(statement: ast.stmt) -> str | None:
    """识别 property getter/setter/deleter 直接暴露的 private 属性。"""
    target: ast.expr | None = None
    if isinstance(statement, ast.Return):
        target = statement.value
    if (
        isinstance(statement, ast.Assign)
        and len(statement.targets) == 1
        and isinstance(statement.value, ast.Name)
    ):
        target = statement.targets[0]
    if isinstance(statement, ast.AnnAssign) and isinstance(statement.value, ast.Name):
        target = statement.target
    if isinstance(statement, ast.Delete) and len(statement.targets) == 1:
        target = statement.targets[0]
    if isinstance(target, ast.Attribute) and target.attr.startswith("_"):
        return dotted_name(target)
    return None


def _trivial_wrapper_value(
    body: list[ast.stmt],
    property_facade: bool,
) -> tuple[ast.expr | None, str]:
    """提取薄包装调用表达式，或 property 直接暴露的 private 目标。"""
    if len(body) == 1:
        statement = body[0]
        if property_facade:
            direct_target = _property_private_target(statement)
            if direct_target is not None:
                return None, direct_target
        value = (
            statement.value if isinstance(statement, (ast.Return, ast.Expr)) else None
        )
        return value, ""
    if len(body) != TRIVIAL_WRAPPER_ASSIGN_RETURN_STATEMENTS:
        return None, ""
    if not isinstance(body[1], ast.Return):
        return None, ""
    assignment = body[0]
    assigned_name = ""
    assigned_value: ast.expr | None = None
    if isinstance(assignment, ast.Assign) and len(assignment.targets) == 1:
        target = assignment.targets[0]
        assigned_name = target.id if isinstance(target, ast.Name) else ""
        assigned_value = assignment.value if assigned_name else None
    if isinstance(assignment, ast.AnnAssign) and isinstance(
        assignment.target, ast.Name
    ):
        assigned_name = assignment.target.id
        assigned_value = assignment.value
    returned = body[1].value
    if not assigned_name or not isinstance(returned, ast.Name):
        # A local alias is only a transparent wrapper fact when it is a pure
        # Name-to-Name assignment and the immediately returned call uses that
        # exact alias.  Graph resolution still has to prove the target; an
        # ambiguous import or rebinding therefore remains open-world.
        if (
            isinstance(assignment, ast.Assign)
            and isinstance(assigned_value, ast.Name)
            and isinstance(returned, ast.Call)
            and isinstance(returned.func, ast.Name)
            and returned.func.id == assigned_name
        ):
            return returned, assigned_value.id
        return None, ""
    return (assigned_value, "") if returned.id == assigned_name else (None, "")


def is_trivial_wrapper(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    """识别单层调用转发，以及只暴露 private 字段的 property 外壳。

    Args:
        node: 待分析的函数或异步函数 AST 节点。

    Returns:
        薄包装目标的点分名称；函数包含独立逻辑时返回空字符串。
    """
    body = body_without_docstring(node)
    decorators = decorator_names(node.decorator_list)
    property_facade = any(
        name.rsplit(".", 1)[-1] in {"property", "cached_property", "setter", "deleter"}
        for name in decorators
    )
    value, direct_target = _trivial_wrapper_value(body, property_facade)
    if direct_target:
        return direct_target
    # A call expression or an assignment-then-return is not automatically a
    # replaceable function layer. Preserve QG185's separate facade contract.
    if len(body) != 1 or not isinstance(body[0], ast.Return):
        return ""
    if (
        decorators
        or node.args.defaults
        or any(value is not None for value in node.args.kw_defaults)
    ):
        return ""
    if isinstance(value, ast.Await):
        return ""
    if not isinstance(value, ast.Call):
        return ""
    formals = [
        argument.arg
        for argument in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)
        if argument.arg not in {"self", "cls"}
    ]
    if node.args.vararg or node.args.kwarg:
        return ""
    positional = [
        argument.id if isinstance(argument, ast.Name) else None
        for argument in value.args
    ]
    keyword_values = [
        keyword.value.id
        if keyword.arg is not None and isinstance(keyword.value, ast.Name)
        else None
        for keyword in value.keywords
    ]
    forwarded = positional + keyword_values
    if len(forwarded) != len(formals) or sorted(forwarded, key=str) != sorted(formals):
        return ""
    # Unknown receivers and computed/injected arguments must not be inferred
    # to be identity delegates merely because original parameters survived.
    return dotted_name(value.func)


def normalized_function_body(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    """
    生成忽略源码位置的标准化函数体指纹。

    Args:
        node: 待分析的 AST 节点。

    Returns:
        可用于重复实现比较的 AST 字符串。
    """
    module = ast.Module(body=body_without_docstring(node), type_ignores=[])
    return ast.dump(module, annotate_fields=True, include_attributes=False)


class ComplexityVisitor(ast.NodeVisitor):
    """
    统计函数体中的分支数量与最大控制流嵌套。

    遍历时忽略嵌套定义，避免把内部函数复杂度计入外层函数。
    """

    def __init__(self) -> None:
        """
        初始化复杂度统计状态。

        Returns:
            None。
        """
        self.branches = 0
        self.current_nesting = 0
        self.max_nesting = 0

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        """
        跳过嵌套同步函数定义。

        Args:
            node: 待分析的 AST 节点。

        Returns:
            None。
        """
        return None

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        """
        跳过嵌套异步函数定义。

        Args:
            node: 待分析的 AST 节点。

        Returns:
            None。
        """
        return None

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        """
        跳过嵌套类定义。

        Args:
            node: 待分析的 AST 节点。

        Returns:
            None。
        """
        return None

    def _visit_nested(self, node: ast.AST, branch_weight: int = 1) -> None:
        """
        统计一个会增加控制流嵌套的 AST 节点。

        Args:
            node: 待分析的 AST 节点。
            branch_weight: 该节点对分支计数的权重。

        Returns:
            None。
        """
        self.branches += branch_weight
        self.current_nesting += 1
        self.max_nesting = max(self.max_nesting, self.current_nesting)
        self.generic_visit(node)
        self.current_nesting -= 1

    def visit_If(self, node: ast.If) -> None:
        """
        统计 if 控制流节点。

        Args:
            node: 待分析的 AST 节点。

        Returns:
            None。
        """
        self._visit_nested(node)

    def visit_For(self, node: ast.For) -> None:
        """
        统计同步 for 控制流节点。

        Args:
            node: 待分析的 AST 节点。

        Returns:
            None。
        """
        self._visit_nested(node)

    def visit_AsyncFor(self, node: ast.AsyncFor) -> None:
        """
        统计异步 for 控制流节点。

        Args:
            node: 待分析的 AST 节点。

        Returns:
            None。
        """
        self._visit_nested(node)

    def visit_While(self, node: ast.While) -> None:
        """
        统计 while 控制流节点。

        Args:
            node: 待分析的 AST 节点。

        Returns:
            None。
        """
        self._visit_nested(node)

    def visit_With(self, node: ast.With) -> None:
        """
        统计同步上下文管理节点。

        Args:
            node: 待分析的 AST 节点。

        Returns:
            None。
        """
        self._visit_nested(node, branch_weight=0)

    def visit_AsyncWith(self, node: ast.AsyncWith) -> None:
        """
        统计异步上下文管理节点。

        Args:
            node: 待分析的 AST 节点。

        Returns:
            None。
        """
        self._visit_nested(node, branch_weight=0)

    def visit_Try(self, node: ast.Try) -> None:
        """
        统计异常处理控制流节点。

        Args:
            node: 待分析的 AST 节点。

        Returns:
            None。
        """
        self._visit_nested(node, branch_weight=max(1, len(node.handlers)))

    def visit_Match(self, node: ast.Match) -> None:
        """
        统计模式匹配控制流节点。

        Args:
            node: 待分析的 AST 节点。

        Returns:
            None。
        """
        self._visit_nested(node, branch_weight=max(1, len(node.cases)))

    def visit_BoolOp(self, node: ast.BoolOp) -> None:
        """
        统计布尔表达式中的额外分支。

        Args:
            node: 待分析的 AST 节点。

        Returns:
            None。
        """
        self.branches += max(0, len(node.values) - 1)
        self.generic_visit(node)


@cache
def _cached_direct_body_nodes(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> tuple[ast.AST, ...]:
    """
    缓存函数直接控制的 AST 节点遍历结果。

    Args:
        node: 待遍历的函数定义。

    Returns:
        当前函数直接控制的 AST 节点元组。
    """
    result: list[ast.AST] = []
    pending = list(reversed(node.body))
    while pending:
        child = pending.pop()
        result.append(child)
        if isinstance(
            child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
        ):
            continue
        pending.extend(reversed(list(ast.iter_child_nodes(child))))
    return tuple(result)


def direct_body_nodes(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[ast.AST]:
    """
    枚举函数体节点但跳过嵌套定义。

    Args:
        node: 待遍历的函数定义。

    Returns:
        当前函数直接控制的 AST 节点列表。
    """
    return list(_cached_direct_body_nodes(node))
