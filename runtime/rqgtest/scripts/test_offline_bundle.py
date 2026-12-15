"""Functional verification of offline native bundle integrity and selection."""
from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from offline_bundle import PROTOCOL, SCHEMA, create, verify


class OfflineBundleContract(unittest.TestCase):
    """Exercise real artifact bytes, path isolation and release-version closure."""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="rqgtest-bundle-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        (self.root / "sdk").mkdir()
        (self.root / "sdk/python.whl").write_bytes(b"native wheel bytes")
        (self.root / "sdk/go.zip").write_bytes(b"native Go zip bytes")
        self.data = {"schema": SCHEMA, "protocol": PROTOCOL, "sdk_version": "0.3.0-dev.0", "artifacts": []}
        for language, name in (("python", "sdk/python.whl"), ("go", "sdk/go.zip")):
            self.data["artifacts"].append({
                "language": language, "version": "0.3.0-dev.0", "path": name,
                "sha256": hashlib.sha256((self.root / name).read_bytes()).hexdigest(),
            })
        self.write()

    def write(self) -> None:
        """Persist the current contract without caching checksums."""
        (self.root / "rqgtest-bundle.json").write_text(json.dumps(self.data))

    def test_subset_with_unchanged_bytes(self) -> None:
        self.assertEqual(verify(self.root, ("python",))["sdk_version"], "0.3.0-dev.0")

    def test_multi_language_subset(self) -> None:
        self.assertEqual(len(verify(self.root, ("go", "python"))["artifacts"]), 2)

    def test_missing_language(self) -> None:
        with self.assertRaisesRegex(ValueError, "missing selected language"):
            verify(self.root, ("rust",))

    def test_tamper_fails(self) -> None:
        with (self.root / "sdk/python.whl").open("ab") as f:
            f.write(b"tamp")
        with self.assertRaisesRegex(ValueError, "SHA256 mismatch"):
            verify(self.root, ("python",))

    def test_duplicate_path_fails(self) -> None:
        self.data["artifacts"].append(self.data["artifacts"][0].copy())
        self.write()
        with self.assertRaisesRegex(ValueError, "unrelated languages"):
            verify(self.root, ("python",))

    def test_traversal_fails(self) -> None:
        self.data["artifacts"][0]["path"] = "../../tmp/escape.whl"
        self.write()
        with self.assertRaisesRegex(ValueError, "unsafe artifact path"):
            verify(self.root, ("python",))

    def test_absolute_path_fails(self) -> None:
        self.data["artifacts"][0]["path"] = "/etc/passwd"
        self.write()
        with self.assertRaisesRegex(ValueError, "unsafe artifact path"):
            verify(self.root, ("python",))

    def test_symlink_fails(self) -> None:
        (self.root / "sdk/python.whl").unlink()
        (self.root / "sdk/python.whl").symlink_to(self.root / "sdk/go.zip")
        with self.assertRaisesRegex(ValueError, "symlink"):
            verify(self.root, ("python",))

    def test_version_mismatch_fails(self) -> None:
        self.data["artifacts"][1]["version"] = "0.3.1"
        self.write()
        with self.assertRaisesRegex(ValueError, "mixed SDK versions"):
            verify(self.root, ("go",))

    def test_protocol_mismatch_fails(self) -> None:
        self.data["protocol"] = "rqgtest/result/v2"
        self.write()
        with self.assertRaisesRegex(ValueError, "unsupported bundle schema or protocol"):
            verify(self.root, ("python",))

    def test_unknown_fields_fail(self) -> None:
        self.data["artifacts"][0]["url"] = "https://remote.invalid/"
        self.write()
        with self.assertRaisesRegex(ValueError, "invalid artifact keys"):
            verify(self.root, ("python",))

    def test_duplicate_json_member_fails(self) -> None:
        raw = (self.root / "rqgtest-bundle.json").read_text()
        (self.root / "rqgtest-bundle.json").write_text(raw.replace('"schema":', '"schema": "overwrite", "schema":', 1))
        with self.assertRaisesRegex(ValueError, "duplicate JSON member"):
            verify(self.root, ("python",))

    def test_duplicate_language_fails(self) -> None:
        self.data["artifacts"][1]["language"] = "python"
        self.write()
        with self.assertRaisesRegex(ValueError, "duplicate artifact language"):
            verify(self.root, ("python",))

    def test_symlink_parent_fails(self) -> None:
        (self.root / "link").symlink_to(self.root / "sdk", target_is_directory=True)
        self.data["artifacts"][0]["path"] = "link/python.whl"
        self.write()
        with self.assertRaisesRegex(ValueError, "symlink"):
            verify(self.root, ("python",))

    def test_create_deterministic_and_refuse_rewrite(self) -> None:
        (self.root / "rqgtest-bundle.json").unlink()
        first = create(self.root, "0.3.0-dev.0", ("go=sdk/go.zip", "python=sdk/python.whl"))
        self.assertEqual([x["language"] for x in first["artifacts"]], ["python", "go"])
        self.assertEqual(verify(self.root, ("python", "go"))["schema"], SCHEMA)
        with self.assertRaisesRegex(ValueError, "already exists"):
            create(self.root, "0.3.0-dev.0", ("python=sdk/python.whl",))

    def test_js_ts_share_one_native_package(self) -> None:
        self.data["artifacts"] = [
            {**self.data["artifacts"][0], "language": language, "path": "sdk/python.whl"}
            for language in ("js", "ts")
        ]
        self.write()
        self.assertEqual(len(verify(self.root, ("js", "ts"))["artifacts"]), 2)

    def test_unrelated_languages_cannot_share_artifact(self) -> None:
        self.data["artifacts"][1]["path"] = "sdk/python.whl"
        self.data["artifacts"][1]["sha256"] = self.data["artifacts"][0]["sha256"]
        self.write()
        with self.assertRaisesRegex(ValueError, "unrelated languages"):
            verify(self.root, ("python", "go"))

    def test_create_missing_file_no_partial_manifest(self) -> None:
        (self.root / "rqgtest-bundle.json").unlink()
        with self.assertRaisesRegex(ValueError, "artifact missing"):
            create(self.root, "0.3.0-dev.0", ("python=no-file.whl",))
        self.assertFalse((self.root / "rqgtest-bundle.json").exists())


if __name__ == "__main__":
    unittest.main()
