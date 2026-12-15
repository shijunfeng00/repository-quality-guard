#!/usr/bin/env bash
# Cross-language bootstrap: repository discovery, doctor and verified offline native install.
# Backends without complete artifacts remain explicitly unavailable.
set -euo pipefail
project="${PWD}"
languages="auto"
offline=""
dry_run=0
doctor=0
usage() {
  echo 'Usage: ./install.sh [--project DIR] [--language auto|all|python,c,cpp,java,ts,js,go,rust] [--offline DIR] [--dry-run] [--doctor]'
}
while (($#)); do
  case "$1" in
    --project|--language|--offline)
      key="$1"; shift
      if (($# == 0)); then echo "missing argument for $key" >&2; exit 2; fi
      case "$key" in --project) project="$1";; --language) languages="$1";; --offline) offline="$1";; esac
      ;;
    --dry-run) dry_run=1;;
    --doctor) doctor=1;;
    -h|--help) usage; exit 0;;
    *) echo "unknown argument: $1" >&2; usage >&2; exit 2;;
  esac
  shift
done
if [[ ! -d "$project" ]]; then echo 'project directory does not exist' >&2; exit 2; fi
project="$(cd "$project" && pwd -P)"
if [[ -n "$offline" && ! -d "$offline" ]]; then echo 'offline distribution directory does not exist' >&2; exit 2; fi

# Only files from relevant source trees are considered; exclude generated outputs
# and vendor data so a dependency cannot falsely activate a language backend.
scan() {
  find "$project" \
    \( -type d \( -name .git -o -name node_modules -o -name .venv -o -name venv \
       -o -name target -o -name build -o -name dist -o -name .gradle \
       -o -name vendor -o -name .next -o -name __pycache__ -o -name .tox -o -name .rqgtest \) -prune \) -o \
    \( -type f -print \)
}
contains_name() {
  local filename="$1" file
  for file in "${files[@]}"; do
    [[ "${file##*/}" == "$filename" ]] && return 0
  done
  return 1
}
contains_extension() {
  local file
  for file in "${files[@]}"; do
    # Standalone TypeScript declaration files are not executable TS sources.
    if [[ "$1" == ts && "$file" == *.d.ts ]]; then continue; fi
    case "$file" in *.$1) return 0;; esac
  done
  return 1
}
# This read is intentionally local: no package manager or external tool invoked.
files=()
while IFS= read -r file; do
  files+=("$file")
done < <(scan)
if [[ "$languages" == auto ]]; then
  detected=()
  if contains_name pyproject.toml || contains_name setup.py; then detected+=(python); fi
  if contains_extension c; then detected+=(c); fi
  if contains_extension cpp || contains_extension cc || contains_extension cxx; then detected+=(cpp); fi
  if contains_name pom.xml || contains_name build.gradle || contains_name build.gradle.kts; then detected+=(java); fi
  if contains_name tsconfig.json || contains_extension ts || contains_extension tsx; then
    if contains_name package.json || contains_name tsconfig.json; then detected+=(ts); fi
  fi
  if contains_name package.json; then
    if ! contains_name tsconfig.json || contains_extension js || contains_extension jsx || contains_extension mjs || contains_extension cjs; then
      detected+=(js)
    fi
  fi
  if contains_name go.mod || contains_name go.work; then detected+=(go); fi
  if contains_name Cargo.toml; then detected+=(rust); fi
  if ((${#detected[@]} == 0)); then
    echo 'no supported language detected (HTML/CSS alone requires no SDK); specify --language explicitly' >&2
    exit 2
  fi
  languages="$(IFS=,; echo "${detected[*]}")"
elif [[ "$languages" == all ]]; then
  languages='python,c,cpp,java,ts,js,go,rust'
fi
if [[ -z "$languages" ]]; then echo 'language list must not be empty' >&2; exit 2; fi
IFS=',' read -r -a selected <<< "$languages"
ordered=()
for lang in "${selected[@]}"; do
  case "$lang" in python|c|cpp|java|ts|js|go|rust) ;; *) echo "unsupported language: $lang" >&2; exit 2;; esac
  already_selected=0
  for existing in "${ordered[@]}"; do
    if [[ "$existing" == "$lang" ]]; then already_selected=1; break; fi
  done
  if (( ! already_selected )); then ordered+=("$lang"); fi
done
if ((${#ordered[@]} == 0)); then echo 'no selected language' >&2; exit 2; fi
printf 'rqgtest install plan\nproject: %s\nlanguages: %s\n' "$project" "$(IFS=,; echo "${ordered[*]}")"
if [[ -n "$offline" ]]; then printf 'offline source: %s\n' "$offline"; fi

if ((doctor)); then
  missing=0
  check_tool() {
    local lang="$1" tool="$2"
    if command -v "$tool" >/dev/null 2>&1; then
      printf 'tool: %s %s OK\n' "$lang" "$tool"
    else
      printf 'tool: %s %s MISSING\n' "$lang" "$tool"
      missing=1
    fi
  }
  for lang in "${ordered[@]}"; do
    case "$lang" in
      python) check_tool python python3; check_tool python pip;;
      c) if command -v gcc >/dev/null 2>&1; then check_tool c gcc; else check_tool c clang; fi;;
      cpp) if command -v g++ >/dev/null 2>&1; then check_tool cpp g++; else check_tool cpp clang++; fi;;
      java) check_tool java javac; check_tool java java;;
      ts) check_tool ts node; check_tool ts npm;;
      js) check_tool js node; check_tool js npm;;
      go) check_tool go go;;
      rust) check_tool rust rustc; check_tool rust cargo;;
    esac
  done
  if ((missing)); then echo 'status: INCOMPLETE (toolchain missing; nothing installed; no tests counted)'; exit 4; fi
  if [[ -n "$offline" ]]; then
    python3 "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)/scripts/offline_bundle.py" \
      "$offline" --language "$(IFS=,; echo "${ordered[*]}")" || exit 3
    echo 'status: TOOLS_PRESENT_BUNDLE_VERIFIED (SDK not installed by doctor)'
    exit 0
  fi
  echo 'status: TOOLS_PRESENT (installation and SDK validation not implied)'
  exit 0
fi
if ((dry_run)); then echo 'status: DRY_RUN (no files changed; SDK dependencies not installed)'; exit 0; fi
# Only native backends with a verified installer are enabled in this iteration.
# The Python bootstrap verifies all selected artifact identities before any write.
if [[ -z "$offline" ]]; then
  echo 'online installation not yet enabled; supply --offline with a verified native bundle' >&2
  exit 3
fi
exec python3 "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)/scripts/install_offline.py" \
  --project "$project" --bundle "$offline" --language "$(IFS=,; echo "${ordered[*]}")"
