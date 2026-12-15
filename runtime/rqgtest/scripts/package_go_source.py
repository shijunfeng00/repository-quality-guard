"""Package the native Go SDK as portable source, without assuming a remote module owner."""
from __future__ import annotations

import argparse
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from install_offline import inspect_go_source


def package(source: Path, output: Path) -> None:
    """Build a reproducible, test-free local Go source archive."""
    if not (source / "go.mod").is_file() or output.exists():
        raise ValueError("Go SDK source missing or output already exists")
    files = [source / "go.mod", *(p for p in source.glob("*.go") if not p.name.endswith("_test.go"))]
    if any(not p.is_file() or p.is_symlink() for p in files):
        raise ValueError("Go SDK source contains symlinks or missing files")
    with ZipFile(output, "x") as archive:
        for path in sorted(files):
            info = ZipInfo(path.name, (1980, 1, 1, 0, 0, 0))
            info.compress_type = ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            archive.writestr(info, path.read_bytes())
    try:
        inspect_go_source(output)
    except (ValueError, OSError):
        output.unlink()
        raise


def main() -> None:
    """Package the Go source module from a selected directory."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    package(args.source, args.output)


if __name__ == "__main__":
    main()
