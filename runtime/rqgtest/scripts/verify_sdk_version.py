"""Verify release versions from the actual native package manager metadata."""
from __future__ import annotations

import json
from pathlib import Path
import re
import sys
import tomllib
import xml.etree.ElementTree as ET


def verify(root: Path) -> str:
    """Require one candidate SDK release identity across shipped languages."""
    version = (root / "VERSION").read_text(encoding="utf-8").strip()
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-rc\.[0-9]+)?", version):
        raise ValueError("unexpected prerelease identity")
    python_version = version.replace("-rc.", "rc")
    if tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"] != python_version:
        raise ValueError("Python distribution version mismatch")
    if json.loads((root / "node/package.json").read_text())["version"] != version:
        raise ValueError("Node distribution version mismatch")
    if tomllib.loads((root / "rust/Cargo.toml").read_text())["package"]["version"] != version:
        raise ValueError("Rust crate version mismatch")
    namespace = {"m": "http://maven.apache.org/POM/4.0.0"}
    for pom in ("java/pom.xml", "java/junit-jupiter/pom.xml"):
        if ET.parse(root / pom).getroot().findtext("m:version", namespaces=namespace) != version:
            raise ValueError(f"Java POM version mismatch: {pom}")
    return version


if __name__ == "__main__":
    try:
        print(verify(Path(__file__).resolve().parents[1]))
    except (OSError, ValueError, KeyError, ET.ParseError) as error:
        print(f"SDK identity invalid: {error}", file=sys.stderr)
        raise SystemExit(3) from error
