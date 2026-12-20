"""Repository analysis source selection shared by scanners and snapshot caching."""

from __future__ import annotations

import ast
from dataclasses import asdict, dataclass, replace
from fnmatch import fnmatch, translate
from functools import lru_cache
import hashlib
from os.path import normcase
from pathlib import Path
import re

from .config import GuardConfig, PROJECT_CONFIG_FILES, is_test_path, is_test_source_path
from .git_utils import run_readonly_git_bytes


@dataclass(slots=True, frozen=True)
class SourceInput:
    """描述单个快照输入的路径、选择结果、职责和内容身份。
    `role` 记录源码选择器赋予文件的职责，`selection_reason` 与
    `role_reason` 说明该分类依据，摘要仅在捕获到正文时提供。
    """

    path: str
    role: str
    language: str
    selection_reason: str
    role_reason: str
    sha256: str | None = None
    excluded_by: tuple[str, ...] = ()
    git_object: str | None = None

    def to_dict(self) -> dict[str, object]:
        """将输入记录转换为公开 Audit JSON 使用的字段映射。
        Returns:
            包含路径、角色、选择理由及可用内容身份的字典。
        """
        return asdict(self)


def source_input(
    path: str,
    config: GuardConfig,
    source: str | None = None,
    *,
    boundary: str = "",
) -> SourceInput:
    """使用既有配置和语言选择器形成唯一、可说明的文件角色。

    Args:
        path: 已枚举的仓库相对路径。
        config: 本次审计冻结的同一配置和 Profile。
        source: 已由快照捕获的正文；没有读到的文件不伪造内容哈希。
        boundary: Gitlink、被排除子树或工作树缺失等明确边界。

    Returns:
        原选择器语义不变的输入项，未知/未读取状态保留明确原因。
    """
    excluded = tuple(pattern for pattern in config.exclude if fnmatch(path, pattern))
    language = {
        **SUPPORTED_SOURCE_LANGUAGES,
        **UNSUPPORTED_SOURCE_EXTENSIONS,
    }.get(Path(path).suffix.lower(), "")
    digest = (
        hashlib.sha256(source.encode("utf-8")).hexdigest()
        if source is not None
        else None
    )
    if boundary:
        return SourceInput(
            path, boundary, language, boundary, boundary, digest, excluded
        )
    if excluded and not audit_project_config(path):
        return SourceInput(
            path,
            "excluded",
            language,
            "配置排除；未送入源码 provider",
            "未参与业务源码判定",
            digest,
            excluded,
        )
    if (
        script_project_config(path, config)
        or native_project_config(path, config)
        or audit_project_config(path)
    ):
        return SourceInput(
            path,
            "project_config",
            "",
            "既有语言项目配置选择器",
            "provider 项目输入",
            digest,
        )
    if not language:
        return SourceInput(
            path,
            "other",
            "",
            "非源码文件；源码选择器不消费正文",
            "不推测业务源码角色",
            digest,
        )
    if is_test_source_path(path, config.test_roots):
        role, reason = "test", "已有测试目录或显式 test_roots 声明"
    elif is_test_path(path, config.project_name, config.test_roots):
        role, reason = "nonblocking", "Profile 非阻断路径；不认证为测试源"
    else:
        role, reason = "production", "已纳入源码；没有已证明的测试职责"
    selection = (
        "既有受支持语言选择器"
        if source_language(path, config)
        else "已识别语言，但完整语义 provider 尚未覆盖"
    )
    return SourceInput(path, role, language, selection, reason, digest)


def audit_project_config(path: str) -> bool:
    """识别现有 GuardConfig owner 实际读取的根级项目/测试配置。

    Args:
        path: 仓库相对路径，不根据任意文件名推断业务职责。

    Returns:
        是否为已存在的根级配置输入。
    """
    return path in PROJECT_CONFIG_FILES


def source_selection_policy(config: GuardConfig) -> dict[str, object]:
    """公开本次请求共用的角色/排除政策，不另解释基线配置文件。

    Args:
        config: 由既有配置和 Profile owner 冻结的本次审计配置。

    Returns:
        base 与 target 一致使用的配置来源和选择字段。
    """
    return {
        "scope": "effective request configuration shared by base and target",
        "test_roots": list(config.test_roots),
        "exclude": list(config.exclude),
        "project_name": config.project_name,
        "profile_source": config.profile_source,
        "profile_nonblocking_paths": list(config.profile_nonblocking_paths),
    }


MAPPING_IMPORT_MEMBERS = {
    "typing": frozenset({"Dict", "Mapping", "MutableMapping", "TypedDict"}),
    "typing_extensions": frozenset({"TypedDict"}),
    "collections.abc": frozenset({"Mapping", "MutableMapping"}),
}


def mapping_import_demand(tree: ast.Module) -> bool:
    """按真实映射访问候选及类型用法选择需要原生导入证明的文件。

    Args:
        tree: 已冻结源码的唯一 Python AST，不再读取或解析第二份源码。

    Returns:
        本模块是否仍需查询可能被本地源码遮蔽的映射导入。未知成员访问或
        通配符保留查询；此选择器不提供导入身份或不存在本地目标的证明。
    """
    nodes = tuple(ast.walk(tree))
    if not any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in {"get", "setdefault", "pop"}
        for node in nodes
    ):
        return False
    loaded = {
        node.id
        for node in nodes
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
    }
    modules: dict[str, str] = {}
    for statement in tree.body:
        if isinstance(statement, ast.Import):
            for alias in statement.names:
                if alias.name in {*MAPPING_IMPORT_MEMBERS, "collections"}:
                    local = alias.asname or alias.name.split(".", 1)[0]
                    modules[local] = alias.name if alias.asname else local
        elif isinstance(statement, ast.ImportFrom) and statement.level == 0:
            if statement.module in MAPPING_IMPORT_MEMBERS:
                members = MAPPING_IMPORT_MEMBERS[statement.module]
                if any(
                    alias.name == "*"
                    or (
                        alias.name in members and (alias.asname or alias.name) in loaded
                    )
                    for alias in statement.names
                ):
                    return True
            elif statement.module == "collections":
                modules.update(
                    (alias.asname or alias.name, "collections.abc")
                    for alias in statement.names
                    if alias.name == "abc"
                )
    if not modules:
        return False
    parents = {
        child: parent for parent in nodes for child in ast.iter_child_nodes(parent)
    }
    for node in nodes:
        if (
            not isinstance(node, ast.Name)
            or node.id not in modules
            or not isinstance(node.ctx, ast.Load)
        ):
            continue
        expression: ast.AST = node
        members = []
        while isinstance(parents[expression], ast.Attribute):
            expression = parents[expression]
            members.append(expression.attr)
        # 裸模块可以被转交、反射或重新赋予别名；未知形状仍请求原证明。
        if not members:
            return True
        qualified = ".".join((modules[node.id], *members))
        module, _, member = qualified.rpartition(".")
        if member in MAPPING_IMPORT_MEMBERS.get(module, ()):
            return True
    return False


SUPPORTED_SOURCE_LANGUAGES: dict[str, str] = {
    ".py": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".css": "css",
    ".html": "html",
    ".htm": "html",
    ".c": "c",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".cxx": "cpp",
    ".h": "cpp",
    ".hpp": "cpp",
    ".hh": "cpp",
    ".hxx": "cpp",
    ".java": "java",
    ".go": "go",
}


# Source extension recognition only: no claim that an unsupported compiler exists.
UNSUPPORTED_SOURCE_EXTENSIONS: dict[str, str] = {
    ".rs": "rust",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".cs": "csharp",
    ".rb": "ruby",
    ".php": "php",
    ".swift": "swift",
    ".scala": "scala",
    ".lua": "lua",
}


@lru_cache(maxsize=32)
def _exclude_pattern(patterns: tuple[str, ...]) -> re.Pattern[str]:
    """Compile a policy once, preserving fnmatch's platform and end anchors."""
    return re.compile("|".join(translate(normcase(item)) for item in patterns))


def _excluded(path: str, config: GuardConfig) -> bool:
    """Match a path without caching its result across policy changes."""
    return bool(
        config.exclude and _exclude_pattern(tuple(config.exclude)).match(normcase(path))
    )


def unsupported_source_language(path: str, config: GuardConfig) -> str:
    """Identify a source-language candidate with no active analysis provider.

    The extension is evidence only for the candidate classification; no compiler,
    syntax validation or runtime language contract is inferred from the filename.

    Args:
        path: Repository-relative source candidate path.
        config: Active quality-guard exclusion contract.

    Returns:
        Candidate language when explicitly recognized but unsupported, else empty.
    """
    language = UNSUPPORTED_SOURCE_EXTENSIONS.get(Path(path).suffix.lower(), "")
    return "" if language and _excluded(path, config) else language


def source_language(path: str, config: GuardConfig) -> str:
    """Return the canonical analysis language for a repository-relative path.

    Args:
        path: Repository-relative POSIX path.
        config: Active quality-guard configuration.

    Returns:
        Canonical language name, or an empty string when the path is not analyzed.
    """
    language = SUPPORTED_SOURCE_LANGUAGES.get(Path(path).suffix.lower(), "")
    return "" if language and _excluded(path, config) else language


def script_project_config(path: str, config: GuardConfig) -> bool:
    """Recognize snapshot-owned TypeScript project configuration source bytes.

    Args:
        path: Repository-relative path being classified.
        config: Active scanner configuration, including excluded path patterns.

    Returns:
        Whether this path is a TypeScript/JavaScript project config input.
    """
    name = Path(path).name
    is_config = name in {"tsconfig.json", "jsconfig.json"} or (
        name.endswith(".json")
        and (name.startswith("tsconfig.") or name.startswith("jsconfig."))
    )
    return is_config and not _excluded(path, config)


def native_project_config(path: str, config: GuardConfig) -> bool:
    """Recognize compiler build contracts and native project configuration inputs.

    Args:
        path: Repository-relative path being classified.
        config: Active scanner configuration, including excluded path patterns.

    Returns:
        Whether the path names a native project config or compilation database.
    """
    name = Path(path).name
    is_cmake_config = (
        name == "CMakeLists.txt"
        or name == "CMakePresets.json"
        or Path(path).suffix == ".cmake"
    )
    return (
        is_cmake_config
        or path == ".bifrost/packs.json"
        or name in {".gitignore", ".ignore", ".bifrostignore"}
        or name
        in {
            "go.mod",
            "go.sum",
            "go.work",
            "go.work.sum",
            "Cargo.toml",
            "Cargo.lock",
            "compile_commands.json",
        }
    ) and not _excluded(path, config)


def gitlink_source_inputs(
    root: Path,
    config: GuardConfig,
    revision: str | None = None,
    *,
    require_merged_index: bool = False,
    records: bytes | None = None,
) -> dict[str, SourceInput]:
    """记录父仓 Gitlink 身份，不递归把依赖仓当业务源码。

    Args:
        root: 父 Git 仓库根。
        config: 同次审计的冻结配置。
        revision: 不可变历史修订；省略时记录当前 index 指针。
        require_merged_index: INDEX 审计要求所有已列文件均有唯一 stage 0 输入。
        records: 同次快照已经捕获的 ls-tree 或 ls-files --stage 原始记录。

    Returns:
        每个真实 160000 Gitlink 的唯一输入身份；未合并的指针明确失败。
    """
    command = (
        ("ls-tree", "-r", "-z", revision)
        if revision is not None
        else ("ls-files", "--stage", "-z")
    )
    if records is None:
        listed = run_readonly_git_bytes(root, command)
        if listed.returncode != 0:
            detail = listed.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(detail or "无法读取 Gitlink 输入身份")
        records = listed.stdout
    result: dict[str, SourceInput] = {}
    for entry in records.split(b"\0"):
        if not entry:
            continue
        metadata, raw_path = entry.split(b"\t", 1)
        fields = metadata.decode("ascii").split()
        if revision is None and fields[2] != "0":
            if require_merged_index or fields[0] == "160000":
                path = raw_path.decode("utf-8", errors="surrogateescape")
                raise RuntimeError(f"Git INDEX 输入尚未解决合并：{path}")
            continue
        if fields[0] != "160000":
            continue
        path = raw_path.decode("utf-8", errors="surrogateescape")
        result[path] = replace(
            source_input(path, config, boundary="gitlink"),
            git_object=fields[2] if revision is not None else fields[1],
            selection_reason="父仓 Gitlink；独立依赖仓不递归进入本次业务源码域",
        )
    return result
