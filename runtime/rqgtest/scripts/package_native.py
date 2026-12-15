"""Package an installed CMake rqgtest prefix into a reproducible offline ZIP."""
from __future__ import annotations

import argparse
from pathlib import Path
import zipfile

from install_offline import inspect_native


def package(prefix: Path, output: Path, version: str) -> None:
    """Archive only a real CMake install tree; preserve its version contract."""
    if not prefix.is_dir() or output.exists():
        raise ValueError("CMake prefix must exist and output must not already exist")
    files = sorted(entry for entry in prefix.rglob("*") if entry.is_file())
    if not files or any(entry.is_symlink() for entry in prefix.rglob("*")):
        raise ValueError("missing CMake install files or symlink detected")
    with zipfile.ZipFile(output, "x") as archive:
        for path in files:
            entry = zipfile.ZipInfo(path.relative_to(prefix).as_posix(), (1980, 1, 1, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, path.read_bytes())
    try:
        inspect_native(output, version)
    except (ValueError, zipfile.BadZipFile):
        output.unlink()
        raise


def main() -> None:
    """Build one native package from cmake --install output."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--version", required=True)
    args = parser.parse_args()
    package(args.prefix.resolve(), args.output.resolve(), args.version)


if __name__ == "__main__":
    main()
