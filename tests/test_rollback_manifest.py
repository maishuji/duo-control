import importlib.util
from pathlib import Path
import tempfile
import unittest


MODULE = Path(__file__).parents[1] / "packaging" / "rollback_manifest.py"
SPEC = importlib.util.spec_from_file_location("rollback_manifest", MODULE)
BUILDER = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(BUILDER)


class RollbackManifestTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        (self.root / "etc").mkdir()
        (self.root / "etc/driver.conf").write_text("driver=original\n", encoding="utf-8")
        (self.root / "etc/driver.conf").chmod(0o640)

    def tearDown(self):
        self.directory.cleanup()

    def manifest(self):
        return BUILDER.create_manifest(
            ["etc/driver.conf"], root=self.root,
            source_revision="abc123", package_version="0.1.0",
        )

    def test_snapshot_is_exact_and_verifies_without_writing(self):
        manifest = self.manifest()
        before = (self.root / "etc/driver.conf").read_bytes()
        BUILDER.verify_manifest(
            manifest, root=self.root, source_revision="abc123", package_version="0.1.0",
        )
        self.assertEqual((self.root / "etc/driver.conf").read_bytes(), before)
        self.assertFalse(manifest["rollback"]["automatic_restore"])
        self.assertTrue(manifest["rollback"]["requires_owner_authorization"])

    def test_refuses_source_version_and_content_drift(self):
        manifest = self.manifest()
        cases = (
            ("def456", "0.1.0", "candidate identity"),
            ("abc123", "0.2.0", "candidate identity"),
        )
        for revision, version, message in cases:
            with self.subTest(revision=revision, version=version):
                with self.assertRaisesRegex(BUILDER.RollbackManifestError, message):
                    BUILDER.verify_manifest(
                        manifest, root=self.root, source_revision=revision,
                        package_version=version,
                    )
        (self.root / "etc/driver.conf").write_text("driver=changed\n", encoding="utf-8")
        with self.assertRaisesRegex(BUILDER.RollbackManifestError, "drifted"):
            BUILDER.verify_manifest(
                manifest, root=self.root, source_revision="abc123", package_version="0.1.0",
            )

    def test_refuses_escape_symlink_and_empty_inputs(self):
        outside = self.root.parent / "outside-rollback-test"
        outside.write_text("outside\n", encoding="utf-8")
        self.addCleanup(outside.unlink)
        with self.assertRaisesRegex(BUILDER.RollbackManifestError, "confined"):
            BUILDER.create_manifest(
                ["../outside-rollback-test"], root=self.root,
                source_revision="abc123", package_version="0.1.0",
            )
        (self.root / "etc/link").symlink_to(outside)
        with self.assertRaisesRegex(BUILDER.RollbackManifestError, "escapes root"):
            BUILDER.create_manifest(
                ["etc/link"], root=self.root,
                source_revision="abc123", package_version="0.1.0",
            )
        with self.assertRaisesRegex(BUILDER.RollbackManifestError, "at least one"):
            BUILDER.create_manifest(
                [], root=self.root, source_revision="abc123", package_version="0.1.0",
            )


if __name__ == "__main__":
    unittest.main()
