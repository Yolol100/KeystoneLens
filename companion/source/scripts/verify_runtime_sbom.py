#!/usr/bin/env python3
"""Verify bundled runtime identities and emit a scoped CycloneDX SBOM.

Input digests identify the CPython installer and locked wheel inputs, not
hashes of individual installed components. The BOM is limited to the
verified Python runtime and PyPI packages; it is not a full product BOM.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata as metadata
import json
import re
from pathlib import Path
import subprocess

from test_runtime_lock_parity import parse_requirements

ROOT = Path(__file__).resolve().parents[3]
SOURCE = ROOT / "companion/source"


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def read_installed(packages: Path) -> dict[str, str]:
    if not packages.is_dir():
        raise ValueError("No packaged dependency directory")
    found = {}
    for dist in metadata.distributions(path=[str(packages)]):
        name = canonical(dist.metadata["Name"])
        if name in found or not dist.version:
            raise ValueError(f"Duplicate or invalid package metadata: {name}")
        found[name] = dist.version
    return found


def verify_installed(installed: dict[str, str], pins: dict) -> None:
    expected = {name: version for name, (version, _) in pins.items()}
    if installed != expected:
        raise ValueError(f"Installed/locked package mismatch: expected={expected}; installed={installed}")


def sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def build_bom(package_root: Path, zip_path: Path) -> dict:
    companion = package_root / "Windows-Companion"
    runtime_file = SOURCE / "runtime/windows-x64.json"
    runtime = json.loads(runtime_file.read_bytes())
    if (companion / "RUNTIME.json").read_bytes() != runtime_file.read_bytes():
        raise ValueError("Packaged runtime identity differs from source")
    version = (SOURCE / "VERSION").read_text(encoding="utf-8").strip()
    if (companion / "VERSION").read_text(encoding="utf-8").strip() != version:
        raise ValueError("Packaged release version differs from source")
    pins = parse_requirements((SOURCE / "runtime/requirements-runtime.lock").read_text(encoding="utf-8"), hashed=True)
    verify_installed(read_installed(companion / "packages"), pins)
    commit = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
    components = [{
        "type": "framework", "name": "CPython", "version": runtime["python_version"],
        "bom-ref": "cpython:" + runtime["python_version"],
        "properties": [{"name": "keystonelens:installer-sha256", "value": runtime["python_sha256"]}],
        "externalReferences": [{"type": "distribution", "url": runtime["python_url"]}],
    }]
    for name, (ver, digest) in sorted(pins.items()):
        if not digest:
            raise ValueError(f"Missing lock digest: {name}")
        purl = f"pkg:pypi/{canonical(name)}@{ver}"
        components.append({
            "type": "library", "name": name, "version": ver, "purl": purl, "bom-ref": purl,
            "properties": [{"name": "keystonelens:wheel-input-sha256", "value": digest}],
        })
    return {
        "bomFormat": "CycloneDX", "specVersion": "1.6", "version": 1,
        "metadata": {
            "component": {"type": "application", "name": "KeystoneLens", "version": version, "bom-ref": "keystonelens:" + version},
            "properties": [
                {"name": "keystonelens:source-commit", "value": commit},
                {"name": "keystonelens:complete-zip-sha256", "value": sha256(zip_path)},
                {"name": "keystonelens:scope", "value": "CPython and exact installed PyPI runtime components only"},
            ],
        },
        "components": components,
    }


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("package_root", type=Path)
    p.add_argument("zip_path", type=Path)
    p.add_argument("output", type=Path)
    args = p.parse_args()
    bom = build_bom(args.package_root, args.zip_path)
    data = (json.dumps(bom, sort_keys=True, indent=2) + "\n").encode("utf-8")
    args.output.write_bytes(data)
    print(f"Verified runtime component BOM: {len(bom['components'])} components; SHA-256 {hashlib.sha256(data).hexdigest()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
