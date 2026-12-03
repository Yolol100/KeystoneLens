#!/usr/bin/env python3
"""Prepare an immutable, non-publishing release bundle from one validated run.

This tool does not authenticate, create a tag, attest, stage a remote draft, or
publish. The manifest describes exact subjects for a separately approved
attestation/draft operation. Only verified, explicitly named assets are copied.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

import build_source_release as core
import compare_independent_builds as independent


def regular_files(directory: Path) -> dict[str, Path]:
    if not directory.is_dir() or directory.is_symlink():
        raise ValueError("Invalid artifact directory")
    files = {}
    for p in directory.iterdir():
        core.safe_path(p.name)
        if not p.is_file() or p.is_symlink():
            raise ValueError("Unexpected artifact member")
        files[p.name] = p
    return files


def verify_core(directory: Path, files: dict[str, bytes], version: str) -> dict[str, Path]:
    expected = {
        f"KeystoneLens-Source-{version}.zip",
        f"KeystoneLensBridge-{version}-CurseForge.zip",
        f"RELEASE-NOTES-{version}.md",
        f"AUDIT-REPORT-{version}.md",
        "SBOM.cdx.json",
        "SHA256SUMS.txt",
    }
    actual = regular_files(directory)
    if set(actual) != expected:
        raise ValueError("Core asset inventory mismatch")
    source = actual[f"KeystoneLens-Source-{version}.zip"]
    bridge = actual[f"KeystoneLensBridge-{version}-CurseForge.zip"]
    core.verify_archive(source, files)
    core.verify_archive(bridge, {
        n.removeprefix("addon/"): b for n, b in files.items()
        if n.startswith(core.BRIDGE)
    })
    for n in (f"RELEASE-NOTES-{version}.md", f"AUDIT-REPORT-{version}.md", "SBOM.cdx.json"):
        if actual[n].read_bytes() != files[core.SOURCE+"docs/"+n]:
            raise ValueError("Core document differs from tracked source")
    if actual["SBOM.cdx.json"].read_bytes() != core.bom_bytes(files):
        raise ValueError("Product BOM differs from locked component inventory")
    sums = "".join(f"{independent.file_hash(actual[n])}  {n}\n" for n in sorted(expected-{"SHA256SUMS.txt"}))
    if actual["SHA256SUMS.txt"].read_bytes() != sums.encode():
        raise ValueError("Core checksum manifest mismatch")
    return {n: p for n, p in actual.items() if n != "SHA256SUMS.txt"}


def prepare(core_dir: Path, builds: Path, receipt_path: Path, out: Path,
            files: dict[str, bytes], head: str, version: str, run_id: str) -> dict:
    if not re.fullmatch(r"[0-9a-f]{40}", head) or not re.fullmatch(r"[1-9][0-9]*", run_id):
        raise ValueError("Invalid exact source/run identity")
    if core.version_of(files, "v"+version) != version:
        raise ValueError("Release version mismatch")
    if out.exists():
        raise ValueError("Refuse to replace any existing bundle")
    if receipt_path.is_symlink() or not receipt_path.is_file():
        raise ValueError("Invalid independent comparison receipt")
    receipt = independent.compare(builds, head, version)
    if json.loads(receipt_path.read_bytes()) != receipt:
        raise ValueError("Independent comparison receipt mismatch")
    source = verify_core(core_dir, files, version)
    for prefix in independent.PREFIXES:
        p = independent.one_file(builds/(prefix+"-round-a"))
        if p.name in source:
            raise ValueError("Conflicting release asset")
        source[p.name] = p
    source["independent-builds.json"] = receipt_path
    if len(source) != 9:
        raise ValueError("Unexpected release asset count")
    digests = {n: independent.file_hash(p) for n, p in sorted(source.items())}
    manifest = {
        "schema": 1, "repository": "Yolol100/KeystoneLens",
        "source_commit": head, "candidate_tag": "v"+version, "workflow_run_id": run_id,
        "status": "PREPARED_ONLY_NOT_SIGNED_NOT_PUBLISHED",
        "subjects": [{"name": n, "sha256": h} for n, h in sorted(digests.items())],
        "required_before_remote_draft": [
            "exact approved protected-main commit and tag identity",
            "successful required main CI and artifact verification",
            "verified signed GitHub build provenance for the exact subjects",
            "license scope approval, no conflicting tag or existing release",
            "separate explicit authorization for remote draft creation",
        ],
    }
    # A failed verification never leaves a partial named bundle.
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="keystonelens-stage-",dir=out.parent) as d:
        tmp=Path(d)/"verified"
        tmp.mkdir()
        for name,p in source.items():
            (tmp/name).write_bytes(p.read_bytes())
            if independent.file_hash(tmp/name)!=digests[name]:
                raise ValueError("Asset changed while staging")
        (tmp/"RELEASE-PREPARATION.json").write_bytes(
            (json.dumps(manifest,sort_keys=True,indent=2)+"\n").encode())
        names = sorted([*source, "RELEASE-PREPARATION.json"])
        (tmp/"SHA256SUMS.txt").write_bytes("".join(
            f"{independent.file_hash(tmp/n)}  {n}\n" for n in names).encode())
        if out.exists():
            raise ValueError("Destination appeared during verification")
        tmp.rename(out)
    return manifest


def main() -> None:
    p=argparse.ArgumentParser()
    p.add_argument("--core",type=Path,required=True)
    p.add_argument("--builds",type=Path,required=True)
    p.add_argument("--receipt",type=Path,required=True)
    p.add_argument("--out",type=Path,required=True)
    p.add_argument("--head",required=True)
    p.add_argument("--version",required=True)
    p.add_argument("--run-id",required=True)
    a=p.parse_args()
    actual=subprocess.check_output(["git","-C",str(core.ROOT),"rev-parse","HEAD"],text=True).strip()
    if actual!=a.head:
        raise SystemExit("Exact checked out source does not match expected commit")
    if subprocess.check_output(["git","-C",str(core.ROOT),"diff","--cached","--name-only","-z"]):
        raise SystemExit("Staged changes are not committed")
    files=core.load_index()
    result=prepare(a.core,a.builds,a.receipt,a.out,files,a.head,a.version,a.run_id)
    print(json.dumps(result,sort_keys=True))


if __name__=="__main__":
    main()
