import importlib.util
import gzip
import hashlib
import json
from pathlib import Path
import tarfile
import tempfile
import unittest


MODULE = Path(__file__).parents[1] / "packaging" / "build_candidate_bundle.py"
SPEC = importlib.util.spec_from_file_location("candidate_bundle", MODULE)
BUILDER = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(BUILDER)


class CandidateBundleTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.version = "0.1.0"
        self.revision = "abc123"
        for name in BUILDER.PACKAGE_NAMES:
            package = self.root / name
            package.write_bytes(name.encode())
            manifest = {
                "manifest_format": 1,
                "package": {"name": name.removesuffix(".deb"), "version": self.version},
                "source": {"git_revision": self.revision, "rustc": "rustc fixture"},
                "artifacts": [{"filename": name, "size_bytes": package.stat().st_size,
                               "sha256": hashlib.sha256(package.read_bytes()).hexdigest()}],
                "safety": {"numberpad_writer_package": False,
                           "replaces_existing_driver": False},
            }
            package.with_name(name.removesuffix(".deb") + ".manifest.json").write_text(
                json.dumps(manifest), encoding="utf-8",
            )

    def tearDown(self):
        self.directory.cleanup()

    def test_bundle_is_deterministic_and_contains_only_read_only_inputs(self):
        first = self.root / "first.tar.gz"
        second = self.root / "second.tar.gz"
        self.assertEqual(
            BUILDER.create_bundle(self.root, first),
            BUILDER.create_bundle(self.root, second),
        )
        self.assertEqual(first.read_bytes(), second.read_bytes())
        with first.open("rb") as stream:
            with gzip.GzipFile(fileobj=stream) as compressed:
                with tarfile.open(fileobj=compressed, mode="r:") as archive:
                    names = archive.getnames()
                    self.assertEqual(names, [
                        "candidate-manifest.json", "duo-control.deb", "duo-control-gui.deb",
                        "duo-control.manifest.json", "duo-control-gui.manifest.json",
                    ])
                    self.assertTrue(all(member.uid == 0 and member.gid == 0 and member.mtime == 0
                                        for member in archive.getmembers()))


    def test_refuses_missing_artifact_or_identity_drift(self):
        (self.root / "duo-control.deb").unlink()
        with self.assertRaisesRegex(BUILDER.BundleError, "missing"):
            BUILDER.create_bundle(self.root, self.root / "bundle.tar.gz")
        self.directory.cleanup()
        self.setUp()
        manifest = self.root / "duo-control-gui.manifest.json"
        data = json.loads(manifest.read_text())
        data["source"]["git_revision"] = "different"
        manifest.write_text(json.dumps(data))
        with self.assertRaisesRegex(BUILDER.BundleError, "divergent"):
            BUILDER.create_bundle(self.root, self.root / "bundle.tar.gz")


if __name__ == "__main__":
    unittest.main()
