"""Focused integration tests for installer detection and honest doctor output.

Only tests observable behavior; no release/CI/config-string snapshot tests.
"""
from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

INSTALLER = Path(__file__).resolve().parents[1] / "install.sh"


class InstallerDiscovery(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="rqgtest-detect-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def put(self, rel: str, text: str = "") -> None:
        target = self.root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    def run_cli(self, *args: str, path: str = "") -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        return subprocess.run(
            ["bash", str(INSTALLER), "--project", str(self.root), *args],
            text=True, capture_output=True, timeout=12, env=env,
        )

    def assert_languages(self, want: str) -> None:
        result = self.run_cli("--dry-run")
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
        self.assertIn(f"languages: {want}\n", result.stdout)
        self.assertIn("status: DRY_RUN", result.stdout)

    def test_python(self) -> None:
        self.put("pyproject.toml")
        self.assert_languages("python")

    def test_cmake_c_and_cpp(self) -> None:
        self.put("native/CMakeLists.txt")
        self.put("native/src/main.c")
        self.put("native/src/main.cpp")
        self.assert_languages("c,cpp")

    def test_c_and_cpp_sources_in_multiple_build_systems(self) -> None:
        self.put("native/CMakeLists.txt")
        self.put("native/src/app.cpp")
        self.put("unrelated/main.c")
        self.assert_languages("c,cpp")

    def test_build_system_independent_xmake_and_bazel(self) -> None:
        self.put("project/xmake.lua")
        self.put("project/main.cpp")
        self.put("other/BUILD.bazel")
        self.put("other/runtime.c")
        self.assert_languages("c,cpp")

    def test_installed_sdk_is_not_detected_as_project_source(self) -> None:
        self.put(".rqgtest/go/go.mod", "module rqgtest")
        self.put(".rqgtest/rust/Cargo.toml", "[package]")
        self.put(".rqgtest/native/include/rqgtest/testcase.hpp")
        self.put("app.py")
        result = self.run_cli("--dry-run")
        self.assertEqual(result.returncode, 2)
        self.assertIn("no supported language", result.stderr)

    def test_ts_declaration_only_does_not_activate_ts_backend(self) -> None:
        self.put("web/package.json")
        self.put("web/types/index.d.ts")
        self.assert_languages("js")

    def test_maven_and_gradle_monorepo(self) -> None:
        self.put("svc-a/pom.xml")
        self.put("svc-b/build.gradle.kts")
        self.assert_languages("java")

    def test_mixed_javascript_typescript(self) -> None:
        self.put("web/package.json")
        self.put("web/tsconfig.json")
        self.put("web/src/main.ts")
        self.put("web/src/legacy.js")
        self.assert_languages("ts,js")

    def test_ts_without_js(self) -> None:
        self.put("web/package.json")
        self.put("web/tsconfig.json")
        self.put("web/src/index.ts")
        self.assert_languages("ts")

    def test_js_without_tsconfig(self) -> None:
        self.put("web/package.json")
        self.assert_languages("js")

    def test_go_workspace(self) -> None:
        self.put("go.work", "go 1.22")
        self.put("services/api/go.mod", "module example.com/api")
        self.assert_languages("go")

    def test_cargo_workspace(self) -> None:
        self.put("Cargo.toml", "[workspace]")
        self.put("crate/Cargo.toml", "[package]")
        self.assert_languages("rust")

    def test_all_eight_in_multiple_modules(self) -> None:
        for path in ("pyproject.toml", "native/CMakeLists.txt", "native/lib.c", "native/lib.cpp",
                     "services/pom.xml", "web/package.json", "web/tsconfig.json", "web/app.js",
                     "services/go/go.mod", "rust/Cargo.toml"):
            self.put(path)
        self.assert_languages("python,c,cpp,java,ts,js,go,rust")

    def test_vendor_and_generated_modules_ignored(self) -> None:
        self.put("node_modules/dep/Cargo.toml")
        self.put("vendor/pkg/go.mod")
        self.put("target/build/pom.xml")
        self.put("dist/fake/tsconfig.json")
        self.put("web/package.json")
        self.assert_languages("js")

    def test_html_css_are_not_false_language_backend(self) -> None:
        self.put("index.html", "<html/>")
        self.put("style.css", "body {}")
        result = self.run_cli("--dry-run")
        self.assertEqual(result.returncode, 2)
        self.assertIn("no supported language", result.stderr)

    def test_explicit_select_and_dedup(self) -> None:
        self.put("index.html")
        result = self.run_cli("--language", "rust,go,rust", "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("languages: rust,go\n", result.stdout)

    def test_bad_language_fails_before_action(self) -> None:
        result = self.run_cli("--language", "python,pascal", "--dry-run")
        self.assertEqual(result.returncode, 2)
        self.assertIn("unsupported language: pascal", result.stderr)

    def test_non_dry_run_cannot_claim_success(self) -> None:
        self.put("pyproject.toml")
        result = self.run_cli()
        self.assertEqual(result.returncode, 3)
        self.assertIn("not yet enabled", result.stderr)
        self.assertEqual({p.name for p in self.root.iterdir()}, {"pyproject.toml"})

    def test_offline_unsupported_backend_does_not_write_project(self) -> None:
        self.put("go.mod", "module example.com/consumer")
        bundle = self.root / "bundle"
        bundle.mkdir()
        result = self.run_cli("--language", "go", "--offline", str(bundle))
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn("missing rqgtest-bundle.json", result.stderr)
        self.assertEqual({p.name for p in self.root.iterdir()}, {"go.mod", "bundle"})

    def test_doctor_missing_tool_is_not_pass(self) -> None:
        self.put("pyproject.toml")
        result = self.run_cli("--doctor", "--language", "rust")
        self.assertEqual(result.returncode, 4)
        self.assertIn("rustc MISSING", result.stdout)
        self.assertIn("no tests counted", result.stdout)
        self.assertEqual({p.name for p in self.root.iterdir()}, {"pyproject.toml"})

    def test_doctor_present_tool_is_not_installed(self) -> None:
        self.put("pyproject.toml")
        result = self.run_cli("--doctor", "--language", "go")
        self.assertEqual(result.returncode, 0)
        self.assertIn("go go OK", result.stdout)
        self.assertIn("installation and SDK validation not implied", result.stdout)

    def test_offline_invalid_directory_fails(self) -> None:
        self.put("pyproject.toml")
        result = self.run_cli("--offline", str(self.root / "missing"), "--dry-run")
        self.assertEqual(result.returncode, 2)
        self.assertIn("offline distribution directory", result.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
