#!/usr/bin/env python3
"""Non-publishing release preparation from the exact staged Git tree.

A source ZIP preserves canonical repository layout; the Bridge ZIP preserves
the single top-level addon directory. No credentials, untracked files, or
generated local runtime state are included. No remote write is performed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import zipfile

from audit_retained_security import audit_tracked_paths
from test_runtime_lock_parity import parse_requirements

ROOT = Path(__file__).resolve().parents[3]
SOURCE = "companion/source/"
BRIDGE = "addon/KeystoneLensBridge/"
LOCK = SOURCE + "runtime/requirements-runtime.lock"
RUNTIME = SOURCE + "runtime/windows-x64.json"
BOM = SOURCE + "docs/SBOM.cdx.json"

LICENSES = {
    "requests": "Apache-2.0", "pillow": "MIT-CMU", "zxing-cpp": "Apache-2.0",
    "charset-normalizer": "MIT", "idna": "BSD-3-Clause",
    "urllib3": "MIT", "certifi": "MPL-2.0",
}


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def safe_path(name: str) -> None:
    p = PurePosixPath(name)
    if (not name or "\\" in name or ":" in name or p.is_absolute()
            or any(x in {"", ".", ".."} for x in name.split("/"))
            or any(x.casefold() == ".git" or x.endswith((" ", ".")) for x in p.parts)):
        raise ValueError(f"Unsafe archive path: {name!r}")


def load_index(root: Path = ROOT) -> dict[str, bytes]:
    """Read only stage-zero ordinary tracked blobs; verify current checkout."""
    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args])
    if git("diff", "--name-only", "-z"):
        raise ValueError("Unstaged changes prevent exact release preparation")
    records = git("ls-files", "--stage", "-z").split(b"\0")
    result = {}
    folded = set()
    for raw in records:
        if not raw:
            continue
        meta, name = raw.split(b"\t", 1)
        mode, oid, stage = meta.decode("ascii").split()
        name = name.decode("utf-8")
        safe_path(name)
        if stage != "0" or mode not in {"100644", "100755"}:
            raise ValueError(f"Not a regular stage-zero source file: {name}")
        if name.casefold() in folded:
            raise ValueError(f"Case collision: {name}")
        if Path(name).suffix.lower() in {".exe", ".zip", ".log", ".pyc", ".pyo", ".pem", ".key", ".pfx"}:
            raise ValueError(f"Forbidden source file: {name}")
        folded.add(name.casefold())
        result[name] = git("cat-file", "blob", oid)
    if not result:
        raise ValueError("Empty tracked source")
    return result


def version_of(files: dict[str, bytes], tag: str | None = None) -> str:
    version = files[SOURCE+"VERSION"].decode().strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("Invalid version")
    checks = {
        SOURCE+"app/keystonelens_companion/__init__.py": f'__version__ = "{version}"',
        BRIDGE+"KeystoneLensBridge.toc": f"## Version: {version}",
        SOURCE+"data-addon/KeystoneLensCompanionData/KeystoneLensCompanionData.toc": f"## Version: {version}",
    }
    for name, marker in checks.items():
        if marker not in files[name].decode("utf-8").splitlines():
            raise ValueError(f"Version mismatch: {name}")
    if tag is not None and tag != "v"+version:
        raise ValueError("Tag/version mismatch")
    for name in ("RELEASE-NOTES-"+version+".md", "AUDIT-REPORT-"+version+".md", "CHANGELOG.md", "HISTORY.md", "RELEASE-POLICY.md"):
        if not files[SOURCE+"docs/"+name].strip():
            raise ValueError(f"Missing release document: {name}")
    return version


def product_bom(files: dict[str, bytes]) -> dict:
    version = version_of(files)
    pins = parse_requirements(files[LOCK].decode("utf-8"), hashed=True)
    if set(pins) != set(LICENSES):
        raise ValueError("Lock and reviewed license inventory differ")
    runtime = json.loads(files[RUNTIME])
    py = runtime["python_version"]
    components = [
        {"type": "application", "name": "KeystoneLens Companion", "version": version,
         "bom-ref": "companion:"+version,
         "properties": [{"name":"keystonelens:license-scope","value":"See LICENSE-SCOPE.md; no repository-wide grant"}]},
        {"type":"application","name":"KeystoneLensBridge","version":version,"bom-ref":"bridge:"+version,
         "licenses":[{"license":{"id":"MIT"}}]},
        {"type":"application","name":"KeystoneLensCompanionData","version":version,"bom-ref":"data-addon:"+version,
         "properties":[{"name":"keystonelens:license-scope","value":"See LICENSE-SCOPE.md"}]},
        {"type":"library","name":"luaqrcode","bom-ref":"luaqrcode:"+digest(files[BRIDGE+"Libs/qrencode.lua"]),
         "hashes":[{"alg":"SHA-256","content":digest(files[BRIDGE+"Libs/qrencode.lua"])}],
         "licenses":[{"license":{"id":"BSD-3-Clause"}}],
         "externalReferences":[{"type":"vcs","url":"https://github.com/speedata/luaqrcode"}]},
        {"type":"framework","name":"CPython","version":py,"bom-ref":"cpython:"+py,
         "licenses":[{"license":{"name":"Python Software Foundation License Version 2"}}],
         "properties":[{"name":"keystonelens:installer-sha256","value":runtime["python_sha256"]}],
         "externalReferences":[{"type":"distribution","url":runtime["python_url"]}]},
    ]
    for name,(ver,h) in sorted(pins.items()):
        if not h:
            raise ValueError("Unhashed input")
        ref=f"pkg:pypi/{name}@{ver}"
        components.append({"type":"library","name":name,"version":ver,"purl":ref,"bom-ref":ref,
                           "licenses":[{"license":{"id":LICENSES[name]}}],
                           "properties":[{"name":"keystonelens:wheel-input-sha256","value":h}]})
    return {"bomFormat":"CycloneDX","specVersion":"1.6","version":1,
            "metadata":{"component":{"type":"application","name":"KeystoneLens","version":version,"bom-ref":"product:"+version},
             "properties":[{"name":"keystonelens:scope","value":"Declared product component inventory; embedded native subcomponents not exhaustively identified"},
                           {"name":"keystonelens:runtime-lock-sha256","value":digest(files[LOCK])},
                           {"name":"keystonelens:license-scope-sha256","value":digest(files["LICENSE-SCOPE.md"])}]},
            "components":components}


def bom_bytes(files: dict[str, bytes]) -> bytes:
    return (json.dumps(product_bom(files),sort_keys=True,indent=2)+"\n").encode()


def make_archive(path: Path, files: dict[str, bytes]) -> None:
    folded=set()
    for name in files:
        safe_path(name)
        if name.casefold() in folded:
            raise ValueError("Duplicate case-insensitive path")
        folded.add(name.casefold())
    if not files:
        raise ValueError("Empty archive")
    with zipfile.ZipFile(path,"x",compression=zipfile.ZIP_DEFLATED,compresslevel=9) as z:
        for name,data in sorted(files.items()):
            info=zipfile.ZipInfo(name,(1980,1,1,0,0,0))
            info.create_system=3
            info.external_attr=(stat.S_IFREG|0o644)<<16
            info.compress_type=zipfile.ZIP_DEFLATED
            z.writestr(info,data,compress_type=zipfile.ZIP_DEFLATED,compresslevel=9)
    verify_archive(path,files)


def verify_archive(path: Path, files: dict[str,bytes]) -> None:
    with zipfile.ZipFile(path) as z:
        names=z.namelist()
        if len(names)!=len(set(n.casefold() for n in names)) or set(names)!=set(files) or z.testzip() is not None:
            raise ValueError("Archive inventory/CRC mismatch")
        for info in z.infolist():
            n=info.filename
            safe_path(n)
            if info.is_dir() or stat.S_IFMT(info.external_attr >> 16) != stat.S_IFREG:
                raise ValueError("Unexpected non-regular archive member: "+n)
            if z.read(info)!=files[n]:
                raise ValueError("Archive bytes mismatch: "+n)


def build(out: Path, tag: str | None = None, files: dict[str,bytes] | None = None) -> dict:
    if files is None:
        files=load_index()
        audit_tracked_paths(sorted(files))
    version=version_of(files,tag)
    if files.get(BOM)!=bom_bytes(files):
        raise ValueError("Product BOM differs from canonical input pins/license inventory")
    required=("SECURITY.md",".github/CODEOWNERS",".github/workflows/verify-keystonelens.yml",
              SOURCE+"portable/build-portable.ps1",SOURCE+"scripts/BUILD-RELEASE.sh",
              SOURCE+"scripts/build_source_release.py",SOURCE+"scripts/audit_retained_security.py",
              SOURCE+"scripts/test_release_policy.py",SOURCE+"scripts/compare_independent_builds.py",
              SOURCE+"scripts/prepare_release_bundle.py",SOURCE+"scripts/test_release_preparation.py",
              BRIDGE+"LICENSE",BRIDGE+"THIRD-PARTY-NOTICES.txt")
    if not all(n in files for n in required):
        raise ValueError("Missing mandatory release inputs")
    out.mkdir(parents=True,exist_ok=False)
    bridge={n.removeprefix("addon/"):b for n,b in files.items() if n.startswith(BRIDGE)}
    make_archive(out/f"KeystoneLens-Source-{version}.zip",files)
    make_archive(out/f"KeystoneLensBridge-{version}-CurseForge.zip",bridge)
    for name in ("SBOM.cdx.json","RELEASE-NOTES-"+version+".md","AUDIT-REPORT-"+version+".md"):
        (out/name).write_bytes(files[SOURCE+"docs/"+name])
    hashes={f.name:digest(f.read_bytes()) for f in sorted(out.iterdir())}
    (out/"SHA256SUMS.txt").write_bytes("".join(f"{h}  {name}\n" for name,h in hashes.items()).encode())
    return {"source_entries":len(files),"bridge_entries":len(bridge),"hashes":hashes}


def main() -> None:
    parser=argparse.ArgumentParser()
    parser.add_argument("--out",type=Path)
    parser.add_argument("--tag")
    parser.add_argument("--check-bom",action="store_true")
    parser.add_argument("--print-bom",action="store_true")
    args=parser.parse_args()
    files=load_index()
    if args.print_bom:
        print(bom_bytes(files).decode(),end="")
    elif args.check_bom:
        if files.get(BOM)!=bom_bytes(files):
            raise SystemExit("Product BOM mismatch")
        print("Product BOM verified")
    elif args.out:
        print(json.dumps(build(args.out,args.tag),sort_keys=True))
    else:
        parser.error("Specify --out or --check-bom or --print-bom")


if __name__=="__main__":
    main()
