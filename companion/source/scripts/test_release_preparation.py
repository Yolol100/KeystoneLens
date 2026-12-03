#!/usr/bin/env python3
"""Exercise release staging without any provider write or tag."""
from __future__ import annotations

import json
from pathlib import Path
import stat
import tempfile
import unittest
import zipfile

import build_source_release as core
import compare_independent_builds as independent
import prepare_release_bundle as prep
import test_release_policy


class ReleasePreparationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = core.load_index()
        cls.version = core.version_of(cls.files)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.core_dir = self.root / "core"
        self.builds = self.root / "builds"
        self.builds.mkdir()
        self.out = self.root / "prepared"
        self.receipt = self.root / "receipt.json"
        self.head, version = test_release_policy.IndependentBuildTests().fixture(self.builds)
        self.assertEqual(version, self.version)
        core.build(self.core_dir, files=self.files)
        self.receipt.write_text(json.dumps(independent.compare(self.builds,self.head,self.version)),encoding="utf-8")

    def prepare(self, **changes):
        args = dict(core_dir=self.core_dir, builds=self.builds,
                    receipt_path=self.receipt, out=self.out, files=self.files,
                    head=self.head, version=self.version, run_id="1234")
        args.update(changes)
        return prep.prepare(**args)

    def reject(self, **changes):
        with self.assertRaises((ValueError, KeyError, OSError)):
            self.prepare(**changes)
        self.assertFalse(self.out.exists())

    def test_exact_draft_preparation_and_checksums(self):
        manifest=self.prepare()
        self.assertEqual(manifest["status"],"PREPARED_ONLY_NOT_SIGNED_NOT_PUBLISHED")
        self.assertEqual(manifest["source_commit"],self.head)
        self.assertEqual(manifest["candidate_tag"],"v"+self.version)
        self.assertEqual(len(manifest["subjects"]),9)
        self.assertEqual(len(list(self.out.iterdir())),11)
        for line in (self.out/"SHA256SUMS.txt").read_text().splitlines():
            h,n=line.split("  ",1)
            self.assertEqual(h,independent.file_hash(self.out/n))
        self.assertEqual(json.loads((self.out/"RELEASE-PREPARATION.json").read_bytes()),manifest)
        prior=(self.out/"SHA256SUMS.txt").read_bytes()
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertEqual((self.out/"SHA256SUMS.txt").read_bytes(),prior)

    def test_wrong_head_fails_closed(self):
        self.reject(head="b"*40)

    def test_invalid_run_id_rejected(self):
        self.reject(run_id="../1234")

    def test_wrong_version_rejected(self):
        self.reject(version="0.0.0")

    def test_tampered_receipt_rejected(self):
        obj=json.loads(self.receipt.read_bytes())
        obj["source_commit"]="b"*40
        self.receipt.write_text(json.dumps(obj))
        self.reject()

    def test_missing_core_asset_rejected(self):
        (self.core_dir/"SBOM.cdx.json").unlink()
        self.reject()

    def test_unexpected_core_asset_rejected(self):
        (self.core_dir/"unexpected.exe").write_bytes(b"fixture")
        self.reject()

    def test_core_checksum_mismatch_rejected(self):
        (self.core_dir/"SHA256SUMS.txt").write_text("invalid")
        self.reject()

    def test_modified_source_payload_rejected(self):
        archive=self.core_dir/f"KeystoneLens-Source-{self.version}.zip"
        with zipfile.ZipFile(archive,"a") as z:
            z.writestr("unexpected.txt",b"fixture")
        self.reject()

    def test_same_bytes_with_symlink_metadata_rejected(self):
        archive=self.core_dir/f"KeystoneLens-Source-{self.version}.zip"
        with zipfile.ZipFile(archive,"r") as z:
            entries=[(i,z.read(i)) for i in z.infolist()]
        with zipfile.ZipFile(archive,"w") as z:
            for i,data in entries:
                if i.filename=="README.md":
                    i.external_attr=(stat.S_IFLNK|0o777)<<16
                z.writestr(i,data)
        self.reject()

    def test_inconsistent_windows_payload_rejected(self):
        path=independent.one_file(self.builds/(independent.PREFIXES[0]+"-round-b"))
        path.write_bytes(path.read_bytes()+b"difference")
        self.reject()

    def test_missing_independent_run_rejected(self):
        independent.one_file(self.builds/(independent.PREFIXES[0]+"-round-b")).unlink()
        self.reject()

    def test_missing_required_policy_test_rejected(self):
        files=dict(self.files)
        del files[core.SOURCE+"scripts/test_release_preparation.py"]
        with self.assertRaises(ValueError):
            core.build(self.root/"bad-core",files=files)
        self.assertFalse((self.root/"bad-core").exists())


if __name__=="__main__":
    unittest.main(verbosity=2)
