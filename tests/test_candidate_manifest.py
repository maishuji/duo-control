import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock


MODULE = Path(__file__).parents[1] / "packaging" / "candidate_manifest.py"
SPEC = importlib.util.spec_from_file_location("candidate_manifest", MODULE)
BUILDER = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(BUILDER)


class CandidateManifestTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        (self.root / "integrations/numberpad").mkdir(parents=True)
        (self.root / "Cargo.toml").write_text(
            '[package]\nname = "duo-control"\nversion = "0.1.0"\n',
            encoding="utf-8",
        )
        (self.root / "LICENSE").write_text("MIT fixture\n", encoding="utf-8")
        (self.root / "integrations/numberpad/COPYING").write_text(
            "GPL fixture\n", encoding="utf-8",
        )
        self.cli = self.root / "duo-control.deb"
        self.gui = self.root / "duo-control-gui.deb"
        self.cli.write_bytes(b"cli candidate")
        self.gui.write_bytes(b"gui candidate")

    def tearDown(self):
        self.directory.cleanup()

    def run_metadata(self, _root, *command):
        if list(command[:3]) == ["git", "rev-parse", "HEAD"]:
            return "abc123"
        if list(command[:3]) == ["git", "status", "--porcelain"]:
            return ""
        if command[-1] == "--version":
            return "rustc 1.89.0 (fixture)"
        raise AssertionError(command)

    def test_manifest_contains_sorted_artifact_hashes_and_safety_policy(self):
        with mock.patch.object(BUILDER, "_run", side_effect=self.run_metadata):
            first = BUILDER.build_manifest(
                [self.gui, self.cli], project_root=self.root,
            )
            second = BUILDER.build_manifest(
                [self.cli, self.gui], project_root=self.root,
            )
        self.assertEqual(first, second)
        self.assertEqual(
            [item["filename"] for item in first["artifacts"]],
            ["duo-control-gui.deb", "duo-control.deb"],
        )
        self.assertEqual(first["source"], {
            "git_revision": "abc123", "rustc": "rustc 1.89.0 (fixture)",
        })
        self.assertFalse(first["safety"]["numberpad_writer_package"])
        self.assertFalse(first["safety"]["replaces_existing_driver"])
        self.assertEqual(
            first["provenance"]["numberpad_upstream_commit"],
            BUILDER.UPSTREAM_NUMBERPAD_COMMIT,
        )

    def test_json_write_is_stable_and_atomic_destination_is_complete(self):
        with mock.patch.object(BUILDER, "_run", side_effect=self.run_metadata):
            manifest = BUILDER.build_manifest([self.cli], project_root=self.root)
        destination = self.root / "out" / "candidate.json"
        BUILDER.write_manifest(manifest, destination)
        contents = destination.read_text(encoding="utf-8")
        self.assertEqual(json.loads(contents), manifest)
        self.assertTrue(contents.endswith("\n"))
        self.assertFalse(destination.with_name("candidate.json.tmp").exists())

    def test_clean_source_is_required_by_default(self):
        with mock.patch.object(BUILDER, "_run", side_effect=(lambda root, *command: "dirty")):
            with self.assertRaisesRegex(BUILDER.ManifestError, "clean"):
                BUILDER.build_manifest([self.cli], project_root=self.root)

    def test_rejects_unknown_or_duplicate_artifact_names(self):
        unknown = self.root / "other.deb"
        unknown.write_bytes(b"other")
        with mock.patch.object(BUILDER, "_run", side_effect=self.run_metadata):
            with self.assertRaisesRegex(BUILDER.ManifestError, "unsupported"):
                BUILDER.build_manifest([unknown], project_root=self.root, require_clean=False)
            with self.assertRaisesRegex(BUILDER.ManifestError, "unique"):
                BUILDER.build_manifest([self.cli, self.cli], project_root=self.root, require_clean=False)


if __name__ == "__main__":
    unittest.main()
