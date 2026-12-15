"""Create and verify exact native SDK artifact inventories for offline distribution.

The manifest describes release artifacts, not development-only dependencies under
RQG's shared 3rd_party directory. No artifact is extracted or executed here.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path, PurePosixPath

SCHEMA = "rqgtest/offline-bundle/v1"
PROTOCOL = "rqgtest/result/v1"
LANGUAGES = ("python", "c", "cpp", "java", "ts", "js", "go", "rust")
SHA256_RE = re.compile(r"[a-f0-9]{64}\Z")
VERSION_RE = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:[a-zA-Z0-9.+_-]*)\Z")


def artifact_path(root: Path, name: str) -> Path:
    """Resolve a manifest-owned artifact name without allowing path escape."""
    if not isinstance(name, str) or not name or "\\" in name:
        raise ValueError("artifact path must be a nonempty POSIX relative path")
    path = PurePosixPath(name)
    if path.is_absolute() or any(part in ("", ".", "..") for part in name.split("/")):
        raise ValueError(f"unsafe artifact path: {name!r}")
    candidate = root.joinpath(*path.parts)
    for component in (root.joinpath(*path.parts[:i]) for i in range(1, len(path.parts) + 1)):
        if component.is_symlink():
            raise ValueError(f"artifact path contains symlink: {name!r}")
    if not candidate.resolve().is_relative_to(root.resolve()):
        raise ValueError(f"artifact escapes bundle root: {name!r}")
    if not candidate.is_file():
        raise ValueError(f"artifact missing, not a file or a symlink: {name!r}")
    return candidate


def digest(path: Path) -> str:
    """Compute actual bytes' SHA256 in bounded memory."""
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(chunk)
    return sha.hexdigest()


def reject_duplicate_json_keys(pairs: list[tuple[str, object]]) -> dict:
    """Reject ambiguous object member names instead of last-write-wins parsing."""
    document: dict = {}
    for key, value in pairs:
        if key in document:
            raise ValueError(f"duplicate JSON member: {key}")
        document[key] = value
    return document


def verify(root: Path, languages: tuple[str, ...]) -> dict:
    """Validate bundle schema, version closure and requested native artifacts.

    Reject unknown fields and malformed identities before claiming any artifact
    is installed. A partial bundle can only satisfy an explicit language subset.
    """
    manifest_path = root / "rqgtest-bundle.json"
    if not manifest_path.is_file() or manifest_path.is_symlink():
        raise ValueError("missing rqgtest-bundle.json")
    document = json.loads(manifest_path.read_text(encoding="utf-8"),
                          object_pairs_hook=reject_duplicate_json_keys)
    if not isinstance(document, dict) or set(document) != {"schema", "sdk_version", "protocol", "artifacts"}:
        raise ValueError("invalid bundle root keys")
    if document["schema"] != SCHEMA or document["protocol"] != PROTOCOL:
        raise ValueError("unsupported bundle schema or protocol version")
    version = document["sdk_version"]
    if not isinstance(version, str) or not VERSION_RE.fullmatch(version):
        raise ValueError("invalid SDK version")
    artifacts = document["artifacts"]
    if not isinstance(artifacts, list) or not artifacts:
        raise ValueError("bundle artifacts must be a nonempty list")
    seen_paths: dict[str, set[str]] = {}
    seen_languages: set[str] = set()
    found: set[str] = set()
    for item in artifacts:
        if not isinstance(item, dict) or set(item) != {"language", "version", "path", "sha256"}:
            raise ValueError("invalid artifact keys")
        lang, item_version, name, expected = (item[key] for key in ("language", "version", "path", "sha256"))
        if not isinstance(lang, str) or lang not in LANGUAGES:
            raise ValueError(f"unsupported artifact language: {lang!r}")
        if item_version != version:
            raise ValueError(f"mixed SDK versions for {lang}")
        if not isinstance(expected, str) or not SHA256_RE.fullmatch(expected):
            raise ValueError("invalid artifact SHA256")
        users = seen_paths.setdefault(name, set())
        if users and not (users | {lang} <= {"js", "ts"} or users | {lang} <= {"c", "cpp"}):
            raise ValueError(f"artifact path shared by unrelated languages: {name!r}")
        users.add(lang)
        if lang in seen_languages:
            raise ValueError(f"duplicate artifact language: {lang}")
        seen_languages.add(lang)
        actual = digest(artifact_path(root, name))
        if actual != expected:
            raise ValueError(f"SHA256 mismatch for {name!r}")
        found.add(lang)
    missing = set(languages) - found
    if missing:
        raise ValueError("missing selected language artifacts: " + ",".join(sorted(missing)))
    return document


def create(root: Path, version: str, artifacts: tuple[str, ...]) -> dict:
    """Write an inventory of existing native release files, never copying them."""
    if not VERSION_RE.fullmatch(version):
        raise ValueError("invalid SDK version")
    if not artifacts:
        raise ValueError("at least one language=path artifact is required")
    entries = []
    seen = set()
    for spec in artifacts:
        language, separator, name = spec.partition("=")
        if not separator or language not in LANGUAGES or language in seen:
            raise ValueError(f"invalid or duplicate language=path: {spec!r}")
        seen.add(language)
        entries.append({"language": language, "version": version,
                        "path": name, "sha256": digest(artifact_path(root, name))})
    document = {"schema": SCHEMA, "sdk_version": version, "protocol": PROTOCOL,
                "artifacts": sorted(entries, key=lambda item: LANGUAGES.index(item["language"]))}
    manifest = root / "rqgtest-bundle.json"
    if manifest.is_symlink():
        raise ValueError("refusing to write symlink manifest")
    if manifest.exists():
        raise ValueError("manifest already exists; do not overwrite release identity")
    content = json.dumps(document, ensure_ascii=False, indent=2) + "\n"
    manifest.write_text(content, encoding="utf-8")
    verify(root, tuple(sorted(seen)))
    return document


def main() -> int:
    """Validate a complete or explicitly scoped offline native artifact set."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--language", help="comma-separated languages or all, required for verify")
    parser.add_argument("--create", action="store_true", help="write a new manifest from actual native files")
    parser.add_argument("--version", help="release-wide SDK version for --create")
    parser.add_argument("--artifact", action="append", default=[], help="language=relative/path for --create")
    args = parser.parse_args()
    if not args.root.is_dir():
        parser.error("bundle directory does not exist")
    if args.create:
        if args.language is not None or args.version is None:
            parser.error("--create requires --version, without --language")
        try:
            result = create(args.root, args.version, tuple(args.artifact))
        except (ValueError, OSError) as exc:
            print(f"rqgtest bundle creation failed: {exc}", file=sys.stderr)
            return 3
        print(f"rqgtest bundle created: {result['sdk_version']}, artifacts={len(result['artifacts'])}")
        return 0
    if args.language is None or args.artifact or args.version is not None:
        parser.error("verification requires --language; --artifact and --version are only for --create")
    requested = LANGUAGES if args.language == "all" else tuple(args.language.split(","))
    if not requested or any(lang not in LANGUAGES for lang in requested):
        parser.error("invalid selected language")
    try:
        verified = verify(args.root, requested)
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(f"rqgtest bundle invalid: {exc}", file=sys.stderr)
        return 3
    print(f"rqgtest bundle verified: {verified['sdk_version']} / {verified['protocol']} / {','.join(requested)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
