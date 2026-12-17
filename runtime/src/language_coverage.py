"""Language capability inventory derived from one immutable repository snapshot."""

from __future__ import annotations

from collections import defaultdict
import hashlib
import shutil
from pathlib import Path

from .analysis_snapshot import RepositoryAnalysisSnapshot
from .config import GuardConfig, is_test_path
from .cpp_build_contract import NativeSyntaxState, TranslationUnitBuildSpec


# These are provider-observed capabilities, not full runtime/type-system proofs.
_SCRIPT_PROVIDER_CAPABILITIES = {
    "javascript": (
        "typescript-compiler-api",
        "COMPILER_BINDINGS_OBSERVED_NOT_RUNTIME_PROOF",
    ),
    "typescript": (
        "typescript-compiler-api",
        "COMPILER_BINDINGS_OBSERVED_NOT_RUNTIME_PROOF",
    ),
    "css": ("postcss", "SYNTAX_OBSERVED"),
    "html": ("html-parser", "STRUCTURE_OBSERVED"),
}


def _native_coverage_state(
    language: str,
    target: RepositoryAnalysisSnapshot,
    cpp_translation_units: tuple[str, ...],
    cpp_build_specs: dict[str, TranslationUnitBuildSpec],
    native_states: dict[str, NativeSyntaxState],
) -> str:
    """Classify real C/C++ translation-unit coverage from its authored build evidence.

    A header-only language candidate has no closed native TU contract; compiler
    unavailability and failure are separate from a successful no-output parse.
    """
    native_files = {
        path
        for path in cpp_translation_units
        if target.language_units[path].language == language
    }
    if not native_files or native_files - set(cpp_build_specs):
        return "UNKNOWN_NO_BUILD_CONTRACT"
    if any(native_states.get(path) is NativeSyntaxState.FAIL for path in native_files):
        return "COMPILER_REPORTED_FAILURE"
    if any(
        native_states.get(path) is not NativeSyntaxState.PASS for path in native_files
    ):
        return "UNKNOWN_COMPILER_UNAVAILABLE"
    return "NATIVE_SYNTAX_OBSERVED"


def language_coverage_rows(
    target: RepositoryAnalysisSnapshot,
    config: GuardConfig,
    cpp_translation_units: tuple[str, ...],
    cpp_build_specs: dict[str, TranslationUnitBuildSpec],
    native_states: dict[str, NativeSyntaxState],
    parser_facts: list[dict[str, object]] | None = None,
) -> list[dict[str, str | int]]:
    """Report observed source ownership and actual provider capability, never proof of safety.
    Args:
        target: Single shared repository snapshot, including unsupported candidates.
        config: Authored test directory and exclusion contract.
        cpp_translation_units: Real C/C++ translation units in scan scope.
        cpp_build_specs: Native build commands supplied by the actual project.
        native_states: Results of native compiler checks, keyed by source path.
        parser_facts: Optional parser-provider observations for the same snapshot.

    Returns:
        Stable rows with language counts, provider and explicit coverage uncertainty.
    """
    language_counts: defaultdict[str, dict[str, int]] = defaultdict(
        lambda: {"production": 0, "test": 0}
    )
    for path in (*target.paths, *target.language_paths):
        language = (
            "python" if path in target.units else target.language_units[path].language
        )
        classification = (
            "test" if is_test_path(path, test_roots=config.test_roots) else "production"
        )
        language_counts[language][classification] += 1
    for path, language in target.unsupported_sources:
        classification = (
            "test" if is_test_path(path, test_roots=config.test_roots) else "production"
        )
        language_counts[language][classification] += 1

    parsed_scripts = _observed_script_paths(target, parser_facts)
    language_coverage = []
    for language, row in sorted(language_counts.items()):
        if language in {"c", "cpp"}:
            provider = "authored-native-TU"
            status = _native_coverage_state(
                language, target, cpp_translation_units, cpp_build_specs, native_states
            )
        elif language == "python":
            provider = "python-ast"
            status = (
                "AST_OBSERVED"
                if all(unit.tree is not None for unit in target.units.values())
                else "SYNTAX_ERROR_OBSERVED"
            )
        elif language == "java":
            provider, status = "tree-sitter-java", "SYNTAX_OBSERVED_NOT_BINDING"
        elif language == "go":
            provider, status = "tree-sitter-go", "SYNTAX_OBSERVED_NOT_BINDING"
        elif language == "rust" and any(
            unit.language == "rust" for unit in target.syntax_candidate_units.values()
        ):
            provider, status = "tree-sitter-rust", "SYNTAX_OBSERVED_NOT_BINDING"
        elif language in {"javascript", "typescript"}:
            provider, status = _native_provider_status(
                language,
                target,
                tuple(
                    path
                    for path, unit in target.language_units.items()
                    if unit.language == language
                ),
                {},
                cpp_build_specs,
                native_states,
                parsed_scripts,
            )
        else:
            provider, status = _SCRIPT_PROVIDER_CAPABILITIES.get(
                language, ("UNSUPPORTED", "NOT_MEASURED")
            )
        language_coverage.append(
            {
                "language": language,
                "production_files": row["production"],
                "test_files": row["test"],
                "provider": provider,
                "status": status,
            }
        )
    return language_coverage


def language_coverage_verdict(rows: list[dict[str, str | int]]) -> str:
    """Summarize actual source-capability coverage without changing the quality gate.

    Args:
        rows: Per-language capability facts from the current repository snapshot.

    Returns:
        REVIEW_REQUIRED for missing or unverified provider capability, else OBSERVED.
        An empty repository has no observed capability and is not reported as PASS.
    """
    verified_capabilities = {
        "AST_OBSERVED",
        "COMPILER_BINDINGS_OBSERVED_NOT_RUNTIME_PROOF",
        "SYNTAX_OBSERVED",
        "STRUCTURE_OBSERVED",
        "NATIVE_SYNTAX_OBSERVED",
    }
    if not rows or any(row["status"] not in verified_capabilities for row in rows):
        return "REVIEW_REQUIRED"
    return "OBSERVED"


def _native_provider_status(
    language: str,
    target: RepositoryAnalysisSnapshot,
    paths: tuple[str, ...],
    coverage: dict[str, dict[str, str | int]],
    build_specs: dict[str, TranslationUnitBuildSpec],
    syntax_states: dict[str, NativeSyntaxState],
    parsed_paths: set[str],
    java_result: dict[str, object] | None = None,
) -> tuple[str, str]:
    """Return one provider and observed state without claiming dynamic type proof."""
    if language in {"c", "cpp"}:
        translation_units = tuple(
            path
            for path in paths
            if Path(path).suffix.lower() in {".c", ".cc", ".cpp", ".cxx"}
        )
        if target.label not in {"WORKTREE", "DIRECTORY"}:
            return "authored-native-TU", "NOT_MEASURED"
        return "authored-native-TU", _native_coverage_state(
            language, target, translation_units, build_specs, syntax_states
        )
    if language == "python":
        return "python-ast", str(
            coverage.get(language, {}).get("status", "NOT_MEASURED")
        )
    if language in {"javascript", "typescript"}:
        status = (
            "COMPILER_BINDINGS_OBSERVED_NOT_RUNTIME_PROOF"
            if paths and all(path in parsed_paths for path in paths)
            else "NOT_MEASURED"
        )
        return "typescript-compiler-api", status
    if language == "go":
        return "tree-sitter-go", "SYNTAX_OBSERVED_NOT_BINDING"
    if language == "java":
        source_identifiers = tuple(
            (
                path,
                hashlib.sha256(
                    (
                        target.language_units[path].source
                        if path in target.language_units
                        else target.syntax_candidate_units[path].source
                    ).encode("utf-8")
                ).hexdigest(),
            )
            for path in paths
        )
        if (
            java_result is not None
            and java_result["status"] == "JAVA_SOURCE_SET_TYPECHECKED"
            and java_result["snapshot"] == target.label
            and java_result["sources"] == source_identifiers
            and java_result["classes"]
        ):
            return "javac-source-set", "JAVA_SOURCE_SET_TYPECHECKED"
        status = (
            "AVAILABLE_NOT_ANALYZED"
            if target.label in {"WORKTREE", "DIRECTORY"} and shutil.which("javac")
            else "NOT_MEASURED"
        )
        return "javac-candidate", status
    return "NO_NATIVE_PROVIDER", "NOT_MEASURED"


def script_fact_identity(row: dict[str, object], source: str) -> bool:
    """检查脚本事实是否绑定到当前源码和完整编译调用。
    Args:
        row: 待验证的脚本事实记录。
        source: 当前脚本源码文本。

    Returns:
        源码摘要、编译调用及事实字段均有效时返回 True。
    """
    return (
        row.get("source_sha256") == hashlib.sha256(source.encode("utf-8")).hexdigest()
        and all(
            isinstance(row.get(key), str)
            and len(row[key]) == 64
            and all(ch in "0123456789abcdef" for ch in row[key])
            for key in ("invocation_digest", "project_config_sha256")
        )
        and all(
            isinstance(row.get(key), str) and bool(row[key])
            for key in ("provider_version", "toolchain_id")
        )
        and isinstance(row.get("definitions"), list)
        and isinstance(row.get("diagnostics"), list)
    )


def _observed_script_paths(
    target: RepositoryAnalysisSnapshot,
    parser_facts: list[dict[str, object]] | None,
) -> set[str]:
    """两处 coverage 投影消费完全相同的源码、语言和编译器事实身份。"""
    return {
        str(row["path"])
        for row in (parser_facts or ())
        if row.get("language") in {"javascript", "typescript"}
        and str(row.get("path")) in target.language_units
        and row.get("language") == target.language_units[str(row["path"])].language
        and script_fact_identity(row, target.language_units[str(row["path"])].source)
        and not row.get("diagnostics")
    }


def zero_config_native_capabilities(
    target: RepositoryAnalysisSnapshot,
    coverage_rows: list[dict[str, str | int]],
    cpp_build_specs: dict[str, TranslationUnitBuildSpec],
    native_states: dict[str, NativeSyntaxState],
    parser_facts: list[dict[str, object]] | None = None,
    java_result: dict[str, object] | None = None,
) -> tuple[dict[str, str | int | tuple[str, ...]], ...]:
    """Summarize actual, source-bound native capabilities without a second parser.

    No project configuration scripts are executed here.  Python and TS/JS
    observations come from existing Snapshot/parsers; C/C++ uses the original
    compilation database and its already-executed native syntax outcomes.  Java
    is an explicit candidate stage: finding javac never proves Java binding.

    Args:
        target: One authoritative source snapshot, never a fresh disk scan.
        coverage_rows: Existing provider observations from the same scan.
        cpp_build_specs: Authoritative compilation database commands.
        native_states: Previously observed per-TU syntax results.
        parser_facts: Real TypeScript parser results from the same snapshot; missing
            results do not establish JS/TS compiler observations.
        java_result: Explicit javac source-set observation, never inferred from PATH.

    Returns:
        Stable per-language provenance/capability matrix, including UNKNOWN.
    """
    rows = {str(row["language"]): row for row in coverage_rows}
    observed: list[dict[str, str | int | tuple[str, ...]]] = []
    parsed_paths = _observed_script_paths(target, parser_facts)
    candidates = {**target.language_units, **target.syntax_candidate_units}
    languages = {"python"} if target.units else set()
    languages.update(unit.language for unit in candidates.values())
    for language in sorted(languages):
        paths = (
            tuple(sorted(target.units))
            if language == "python"
            else tuple(
                sorted(p for p, u in candidates.items() if u.language == language)
            )
        )
        source_hashes = tuple(
            hashlib.sha256(
                (
                    target.units[p].source
                    if language == "python"
                    else candidates[p].source
                ).encode("utf-8")
            ).hexdigest()
            for p in paths
        )
        native_compilers = tuple(
            sorted({cpp_build_specs[p].compiler for p in paths if p in cpp_build_specs})
        )
        provider, status = _native_provider_status(
            language,
            target,
            paths,
            rows,
            cpp_build_specs,
            native_states,
            parsed_paths,
            java_result,
        )
        observed.append(
            {
                "language": language,
                "provider": provider,
                "status": status,
                "source_count": len(paths),
                "paths": paths,
                "source_sha256": source_hashes,
                "compiler_commands": native_compilers,
                "snapshot": target.label,
                "semantic_proof": "UNKNOWN",
            }
        )
    return tuple(observed)
