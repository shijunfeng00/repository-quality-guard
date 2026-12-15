"""Build the JDK-only Java core SDK JAR from its original typed source tree."""
from __future__ import annotations

import argparse
from pathlib import Path
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET

from install_offline import inspect_java


def package(source: Path, output: Path, version: str) -> None:
    """Compile Java 17 core sources and include the actual Case annotation processor."""
    if not source.is_dir() or output.exists():
        raise ValueError("Java source tree must exist and output must not already exist")
    files = sorted((source / "src/main/java").rglob("*.java"))
    if not files:
        raise ValueError("Java core sources missing")
    pom = ET.parse(source / "pom.xml").getroot()
    namespace = {"m": "http://maven.apache.org/POM/4.0.0"}
    if pom.findtext("m:version", namespaces=namespace) != version:
        raise ValueError("Java source POM version does not match requested package")
    with tempfile.TemporaryDirectory(prefix="rqgtest-java-build-") as temp:
        work = Path(temp)
        classes = work / "classes"
        classes.mkdir()
        subprocess.run(["javac", "--release", "17", "-proc:none", "-d", str(classes),
                        *(str(item) for item in files)], check=True)
        resources = source / "src/main/resources"
        if not resources.is_dir():
            raise ValueError("Java annotation processor service registration missing")
        shutil.copytree(resources, classes, dirs_exist_ok=True)
        manifest = work / "manifest.mf"
        manifest.write_text(f"Manifest-Version: 1.0\nImplementation-Title: rqgtest-java\n"
                            f"Implementation-Version: {version}\n", encoding="utf-8")
        subprocess.run(["jar", "--create", "--date=1980-01-01T00:00:02Z",
                        "--file", str(output), "--manifest", str(manifest),
                        "-C", str(classes), "."], check=True)
    inspect_java(output, version)


def main() -> None:
    """Create one Java JAR without Maven/Gradle tooling or network access."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--version", required=True)
    args = parser.parse_args()
    package(args.source.resolve(), args.output.resolve(), args.version)


if __name__ == "__main__":
    main()
