"""Build a versioned offline Go module proxy from the dependency-free native SDK.

Run only with an explicitly selected canonical module path. This packages a
module archive without rewriting the development repository or assuming that
an unowned remote namespace is a published release.
"""
import argparse
import json
import re
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--module", required=True, help="Full owned module import path")
    parser.add_argument("--version", required=True, help="Version such as v0.2.8-dev.1")
    parser.add_argument("--output", type=Path, required=True, help="Offline GOPROXY directory")
    parser.add_argument("--timestamp", default="1970-01-01T00:00:00Z", help="Reproducible UTC version timestamp")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]*\.[a-z]{2,}(?:/[a-z0-9][a-z0-9._-]*)+", args.module):
        parser.error("--module must be a full slash-qualified module path with a domain")
    if not re.fullmatch(r"v(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)(?:-[0-9A-Za-z.-]+)?", args.version):
        parser.error("--version must be a semantic Go module version")
    source = Path(__file__).resolve().parents[1] / "go"
    modules = sorted(p for p in source.glob("*.go") if not p.name.endswith("_test.go"))
    if not modules or not (source / "go.mod").exists():
        parser.error("native Go source missing")
    module_file = f"module {args.module}\n\ngo 1.22\n".encode()
    dest = args.output / args.module / "@v"
    dest.mkdir(parents=True, exist_ok=True)
    version = args.version
    (dest / (version + ".mod")).write_bytes(module_file)
    (dest / (version + ".info")).write_text(json.dumps({"Version": version, "Time": args.timestamp})+"\n")
    index = dest / "list"
    known = index.read_text().splitlines() if index.exists() else []
    index.write_text("\n".join(sorted(set(known + [version]))) + "\n")
    with ZipFile(dest / (version + ".zip"), "w", ZIP_DEFLATED) as output:
        output.writestr(f"{args.module}@{version}/go.mod", module_file)
        for path in modules:
            output.write(path, f"{args.module}@{version}/{path.name}")
    print(dest / (version + ".zip"))


if __name__ == "__main__":
    main()
