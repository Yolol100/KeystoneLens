#!/usr/bin/env python3
"""Release gate positive/negative tests, without creating tags or releases."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
import zipfile
from unittest.mock import patch

import build_source_release as release
import compare_independent_builds as independent

ROOT=release.ROOT
SOURCE=release.SOURCE


class SourceReleasePolicy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files=release.load_index()
        cls.version=release.version_of(cls.files)

    def test_ownership_and_security_documents(self):
        self.assertIn("* @Yolol100",self.files[".github/CODEOWNERS"].decode())
        for name in ("SECURITY.md",SOURCE+"docs/RELEASE-POLICY.md",SOURCE+"docs/CHANGELOG.md",SOURCE+"docs/HISTORY.md"):
            self.assertTrue(self.files[name].strip())
        self.assertIn("HISTORY.md",self.files[SOURCE+"docs/CHANGELOG.md"].decode())

    def test_version_tag_and_required_documents(self):
        self.assertEqual(release.version_of(self.files,"v"+self.version),self.version)
        with self.assertRaises(ValueError):
            release.version_of(self.files,"v0.0.0")
        bad=dict(self.files)
        bad[SOURCE+"app/keystonelens_companion/__init__.py"]=b'__version__ = "0.0.0"\n'
        with self.assertRaises(ValueError):
            release.version_of(bad)
        del bad[SOURCE+"docs/AUDIT-REPORT-"+self.version+".md"]
        with self.assertRaises((ValueError,KeyError)):
            release.version_of(bad)

    def test_declared_bom_matches_pins_and_lua(self):
        self.assertEqual(release.bom_bytes(self.files),self.files[release.BOM])
        bom=release.product_bom(self.files)
        self.assertEqual(len(bom["components"]),12)
        names={c["name"] for c in bom["components"]}
        self.assertTrue({"KeystoneLens Companion","KeystoneLensBridge","KeystoneLensCompanionData","CPython","luaqrcode"}.issubset(names))
        bad=dict(self.files)
        bad[release.LOCK]=bad[release.LOCK].replace(b"requests==",b"unknown-package==")
        with self.assertRaises(ValueError):
            release.product_bom(bad)

    def test_deterministic_packages_and_source_parity(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            a=release.build(root/"a",files=self.files)
            b=release.build(root/"b",files=self.files)
            self.assertEqual(a,b)
            self.assertEqual(a["source_entries"],len(self.files))
            self.assertGreater(a["bridge_entries"],0)
            for name in a["hashes"]:
                self.assertEqual((root/"a"/name).read_bytes(),(root/"b"/name).read_bytes())
            with zipfile.ZipFile(root/"a"/f"KeystoneLensBridge-{self.version}-CurseForge.zip") as z:
                self.assertTrue(all(n.startswith("KeystoneLensBridge/") for n in z.namelist()))
            with zipfile.ZipFile(root/"a"/f"KeystoneLens-Source-{self.version}.zip") as z:
                self.assertIn(SOURCE+"portable/build-portable.ps1",z.namelist())
                self.assertIn(SOURCE+"scripts/BUILD-RELEASE.sh",z.namelist())
            bad=dict(self.files)
            bad[release.BOM]=b"{}"
            with self.assertRaises(ValueError):
                release.build(root/"bad",files=bad)

    def test_archive_rejects_unsafe_and_case_collision(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"bad.zip"
            for names in ({"../evil":b"x"},{"/absolute":b"x"},{"x\\y":b"x"},{"C:/evil":b"x"},{"A.txt":b"x","a.txt":b"y"},{".git/config":b"x"}):
                with self.subTest(names=names):
                    with self.assertRaises(ValueError):
                        release.make_archive(p,names)
                    self.assertFalse(p.exists())

    def test_archive_detects_extra_or_changed_bytes(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"x.zip"
            release.make_archive(p,{"a":b"one"})
            with self.assertRaises(ValueError):
                release.verify_archive(p,{"a":b"two"})
            with self.assertRaises(ValueError):
                release.verify_archive(p,{"a":b"one","b":b"extra"})

    def test_workflow_requires_independent_builds_and_dependency_review(self):
        yml=self.files[".github/workflows/verify-keystonelens.yml"].decode()
        self.assertIn("round: [a, b]",yml)
        self.assertEqual(yml.count("fail-on-severity: moderate"),2)
        self.assertNotIn("continue-on-error: true",yml)
        self.assertIn("needs: [source, portable-windows]",yml)
        self.assertIn("compare_independent_builds.py",yml)
        self.assertIn("BUILD-RELEASE.sh",yml)
        self.assertIn("branches: [main]",yml)
        self.assertNotIn("contents: write",yml)
        self.assertNotIn("gh release create",yml)
        self.assertNotIn("id-token: write",yml)


class IndependentBuildTests(unittest.TestCase):
    def fixture(self,root):
        version="0.15.9"
        head="a"*40
        for prefix in independent.PREFIXES:
            for r in ("a","b"):
                (root/(prefix+"-round-"+r)).mkdir()
        for r in ("a","b"):
            portable=root/(independent.PREFIXES[0]+"-round-"+r)/f"KeystoneLens-Portable-{version}-Windows-x64.zip"
            complete=root/(independent.PREFIXES[1]+"-round-"+r)/f"KeystoneLens-Complete-{version}-Windows-x64.zip"
            release.make_archive(portable,{"runtime/python.exe":b"fixture","runtime/pythonw.exe":b"fixture"})
            release.make_archive(complete,{"Windows-Companion/runtime/python.exe":b"fixture","Windows-Companion/runtime/pythonw.exe":b"fixture"})
            bom=root/(independent.PREFIXES[2]+"-round-"+r)/"KeystoneLens-runtime-SBOM.cdx.json"
            bom.write_text(json.dumps({"metadata":{"component":{"version":version},"properties":[{"name":"keystonelens:source-commit","value":head},{"name":"keystonelens:complete-zip-sha256","value":independent.file_hash(complete)}]}}))
        return head,version

    def test_equal_payloads(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            head,version=self.fixture(root)
            result=independent.compare(root,head,version)
            self.assertEqual(len(result["independent_payloads"]),3)

    def test_missing_payload_fails_closed(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            head,version=self.fixture(root)
            next((root/(independent.PREFIXES[0]+"-round-b")).iterdir()).unlink()
            with self.assertRaises(ValueError):
                independent.compare(root,head,version)

    def test_different_payload_fails_closed(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            head,version=self.fixture(root)
            p=next((root/(independent.PREFIXES[0]+"-round-b")).iterdir())
            p.write_bytes(p.read_bytes()+b"different")
            with self.assertRaises(ValueError):
                independent.compare(root,head,version)

    def test_wrong_bom_provenance_fails_closed(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            head,version=self.fixture(root)
            with self.assertRaises(ValueError):
                independent.compare(root,"b"*40,version)

    def test_unapproved_executable_fails_closed(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"bad.zip"
            release.make_archive(p,{"runtime/python.exe":b"x","custom.exe":b"x"})
            with self.assertRaises(ValueError):
                independent.zip_inventory(p,{"runtime/python.exe"})


if __name__=="__main__":
    unittest.main(verbosity=2)
