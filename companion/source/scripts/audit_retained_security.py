#!/usr/bin/env python3
"""Retained security invariants from the historical release gate.

This is the current architecture's source audit, not a recreation of the
removed release pipeline. Original invariant bodies are retained from
4f1be6405b08dfb4210d9816c90a1236bfbd3031 where still applicable.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import unicodedata
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[3]
SOURCE_ROOT = ROOT / "companion/source"
REPO_ROOT = ROOT
APP_ROOT = SOURCE_ROOT / "app/keystonelens_companion"
PORTABLE_LAUNCHER = SOURCE_ROOT / "portable/portable_launcher.py"
VERSION_FILE = SOURCE_ROOT / "VERSION"
BRIDGE_ROOT = "addon/KeystoneLensBridge"
BRIDGE_TOC = f"{BRIDGE_ROOT}/KeystoneLensBridge.toc"

MAX_TEXT_BYTES = 2 * 1024 * 1024

BINARY_SOURCE_SUFFIXES = {".ico", ".tga", ".png", ".jpg", ".jpeg", ".gif"}

FORBIDDEN_TRACKED_SUFFIXES = {".zip", ".exe", ".pfx", ".p12", ".pem", ".key", ".pyc", ".pyo", ".log", ".tmp", ".bak", ".orig", ".rej"}

FORBIDDEN_PATH_PARTS = {"__pycache__", ".pytest_cache", ".venv", "venv", ".idea", ".vscode", "build", "release"}

FORBIDDEN_LEGACY_PREFIXES = ("companion/source/installer/", "executable/")

GENERATED_REPOSITORY_PATHS = {"SHA256SUMS.txt"}

SECRET_PATTERNS = {
    "private key": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"),
    "GitHub token": re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{40,})\b"),
    "AWS access key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "Google API key": re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b"),
    "Slack token": re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{20,}\b"),
    "OpenAI key": re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{24,}\b"),
}

FORBIDDEN_BRIDGE_CALLS = re.compile(r"\b(?:CombatLogGetCurrentEventInfo|UnitAura|UnitHealth|UnitHealthMax|UnitPower|UnitPowerMax|UnitCastingInfo|UnitChannelInfo|UnitPosition|GetPlayerMapPosition|CastSpellByID|CastSpellByName|UseAction|TargetUnit|FocusUnit|SetRaidTarget|SetBinding|SetOverrideBinding|RegisterStateDriver|SendChatMessage|loadstring|RunScript)\s*\(")

FORBIDDEN_BRIDGE_TOKENS = ("COMBAT_LOG_EVENT_UNFILTERED", "SecureActionButtonTemplate", "SecureHandler", "C_UnitAuras.")

FORBIDDEN_BRIDGE_POLICY = re.compile(r"\b(?:patreon|paypal|donat(?:e|ion|ions)|premium|advertis(?:e|ement|ements|ing)|sponsor(?:ed|ship)?)\b", re.I)

COMPANION_OBSERVATION_PREFIXES = (
    "companion/source/app/keystonelens_companion/",
    "companion/source/portable/",
)

FORBIDDEN_COMPANION_AUTOMATION_PATTERNS = {
    "input injection": re.compile(r"\b(?:SendInput|keybd_event|mouse_event)\b"),
    "process memory access": re.compile(r"\b(?:ReadProcessMemory|WriteProcessMemory)\b"),
    "remote process injection": re.compile(r"\b(?:VirtualAllocEx|CreateRemoteThread)\b"),
    "global input hook": re.compile(r"\bSetWindowsHookEx(?:A|W)?\b"),
    "Python input automation dependency": re.compile(r"\b(?:pyautogui|pynput)\b"),
}

HIGH_RISK_WORKFLOW_TRIGGERS = ("pull_request_target:", "repository_dispatch:", "workflow_run:")

def fail(message: str) -> None:
    print(f"error - {message}", file=sys.stderr)
    raise SystemExit(1)

def git_files() -> list[str]:
    raw = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT)
    return [item.decode("utf-8") for item in raw.split(b"\0") if item]

def canonical_version() -> str:
    version = VERSION_FILE.read_text(encoding="utf-8").strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        fail(f"invalid canonical VERSION: {version!r}")
    return version

def bridge_runtime_entries() -> list[str]:
    entries = []
    for raw in read_text(BRIDGE_TOC).splitlines():
        line = raw.strip()
        if line and not line.startswith("#"):
            entries.append(f"{BRIDGE_ROOT}/{line.replace(chr(92), '/')}")
    return entries

def validate_bridge_runtime(file_set: set[str]) -> None:
    entries = bridge_runtime_entries()
    if not entries or len(entries) != len(set(entries)):
        fail("Bridge TOC runtime inventory is empty or duplicated")
    for rel in entries:
        if rel not in file_set:
            fail(f"Bridge TOC runtime file is missing: {rel}")
    runtime_lua = {rel for rel in file_set if rel.startswith(BRIDGE_ROOT + "/") and rel.endswith(".lua")}
    unlisted = sorted(runtime_lua - set(entries))
    if unlisted:
        fail("Bridge runtime Lua exists outside TOC inventory: " + ", ".join(unlisted))
    transport_path = f"{BRIDGE_ROOT}/Core/Transport.lua"
    for rel in entries:
        source = read_text(rel)
        match = FORBIDDEN_BRIDGE_CALLS.search(source)
        if match:
            fail(f"Bridge forbidden combat/protected call in {rel}: {match.group(0).strip()}")
        for token in FORBIDDEN_BRIDGE_TOKENS:
            if token in source:
                fail(f"Bridge forbidden runtime token in {rel}: {token}")
        policy = FORBIDDEN_BRIDGE_POLICY.search(source)
        if policy:
            fail(f"Bridge violates in-game policy in {rel}: {policy.group(0)}")
        if rel != transport_path and re.search(r"\bSendAddonMessage\s*\(", source):
            fail(f"addon messaging is approved only in {transport_path}")
    transport = read_text(transport_path)
    if len(re.findall(r"C_ChatInfo\.SendAddonMessage\s*\(", transport)) != 1:
        fail("guarded LibKeystone addon-message surface drifted")
    for marker in ("local function IsSecretValue(v)", "SafeStr = function(v, secretFallback)", "C_ChatInfo.InChatMessagingLockdown", "CaptureAutoPauseReason", "MaybeTriggerScreenshot", 'channel ~= "PARTY"', 'C_ChatInfo.RegisterAddonMessagePrefix', 'C_ChatInfo.SendAddonMessage("LibKS", payload, channel)'):
        if marker not in transport:
            fail(f"Bridge safety marker missing: {marker}")
    capture = read_text(f"{BRIDGE_ROOT}/Core/CapturePolicy.lua")
    for marker in ('return "dungeon-active"', 'return "party-full"', "return sessionActive and hasRoster"):
        if marker not in capture:
            fail(f"Bridge capture boundary drifted: {marker}")
    screenshot = read_text(f"{BRIDGE_ROOT}/Core/ScreenshotController.lua")
    for marker in ("PHASE_WAITING", "SCREENSHOT_SUCCEEDED", "SCREENSHOT_FAILED", "EnsureScreenshotCVars", "RestoreScreenshotCVars", 'SetCVar("screenshotFormat", "png")'):
        if marker not in screenshot:
            fail(f"Bridge screenshot contract drifted: {marker}")

def validate_companion_observation_boundary(files: list[str]) -> None:
    for rel in files:
        if not rel.startswith(COMPANION_OBSERVATION_PREFIXES):
            continue
        path = PurePosixPath(rel)
        if path.suffix.lower() in BINARY_SOURCE_SUFFIXES:
            continue
        source = read_text(rel)
        for label, pattern in FORBIDDEN_COMPANION_AUTOMATION_PATTERNS.items():
            match = pattern.search(source)
            if match:
                fail(
                    f"Companion must remain observation/recruitment-only; forbidden {label} "
                    f"surface in {rel}: {match.group(0)}"
                )

def audit_companion_runtime() -> None:
    forbidden = {
        "shell/process execution": re.compile(r"\b(?:subprocess\b|os\.system\s*\(|os\.popen\s*\(|Popen\s*\(|ShellExecute(?:Ex)?[AW]?\b|CreateProcess[AW]?\b)"),
        "inbound listener/server": re.compile(r"\b(?:HTTPServer|TCPServer|ThreadingTCPServer|socketserver|Flask\s*\(|FastAPI\s*\(|aiohttp\.web\b|socket\.(?:socket|create_server)\s*\()|\.listen\s*\("),
        "TLS verification bypass": re.compile(r"\bverify\s*=\s*False\b|disable_warnings\s*\(|CERT_NONE\b|_create_unverified_context\b"),
        "unsafe archive extraction": re.compile(r"\.extractall\s*\(|\.extract\s*\("),
        "unsafe deserialization/dynamic execution": re.compile(r"\b(?:pickle\.(?:load|loads)|marshal\.loads|yaml\.load\s*\(|eval\s*\(|exec\s*\()"),
    }
    runtime_sources = sorted(APP_ROOT.rglob("*.py"))
    if PORTABLE_LAUNCHER.is_file():
        runtime_sources.append(PORTABLE_LAUNCHER)
    for path in runtime_sources:
        source = path.read_text(encoding="utf-8")
        rel = path.relative_to(SOURCE_ROOT).as_posix()
        for label, pattern in forbidden.items():
            match = pattern.search(source)
            if match:
                fail(f"production Companion introduced {label}: {rel}: {match.group(0)}")
        if "http://" in source:
            fail(f"production Companion contains a plaintext HTTP endpoint: {rel}")

def audit_portable_distribution() -> None:
    launcher = source_text("portable/portable_launcher.py")
    builder = source_text("portable/build-portable.ps1")
    for marker in ('MUTEX_NAME = "KeystoneLens.Companion.Singleton"', 'CreateMutexW', 'RUNTIME_CONTRACT = ROOT / "RUNTIME.json"'):
        if marker not in launcher:
            fail(f"portable single-instance/runtime marker missing: {marker}")
    for marker in (
        "runtime\\windows-x64.json",
        "runtime\\requirements-runtime.lock",
        "scripts\\make_deterministic_zip.py",
        "docs\\THIRD-PARTY-NOTICES.md",
        "Remove-GeneratedPythonArtifacts -Root $Stage",
        "Remove-Item -LiteralPath (Join-Path $Packages 'bin')",
        "KeystoneLens-Setup.exe",
    ):
        if marker not in builder:
            fail(f"portable builder contract missing: {marker}")
    if "installer\\windows" in builder or "KeystoneLens.exe' -Destination" in builder:
        fail("portable builder depends on the obsolete installed-executable stack")

def audit_libkeystone_wire_contract() -> None:
    transport = repo_text("addon/KeystoneLensBridge/Core/Transport.lua")
    prefix_match = re.search(r'RegisterAddonMessagePrefix\("([^"]+)"\)', transport)
    if not prefix_match or len(prefix_match.group(1).encode("utf-8")) > 16:
        fail("LibKeystone compatibility prefix is invalid")
    for marker in ('channel ~= "PARTY"', "IsChatMessagingLockdown()", 'SendAddonMessage("LibKS", payload, channel)'):
        if marker not in transport:
            fail(f"LibKeystone wire safety marker missing: {marker}")

def read_text(rel: str) -> str:
    data = (ROOT / rel).read_bytes()
    if len(data) > MAX_TEXT_BYTES or b"\0" in data:
        fail(f"unexpected/non-text tracked content: {rel}")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        fail(f"tracked text must be UTF-8: {rel}")
    # Git blobs are LF; a Windows checkout may have CRLF. Reject lone CR.
    normalized = text.replace("\r\n", "\n")
    if "\r" in normalized or (data and not normalized.endswith("\n")):
        fail(f"tracked text must end with newline: {rel}")
    return normalized


def source_text(rel: str) -> str:
    return read_text("companion/source/" + rel)


def repo_text(rel: str) -> str:
    return read_text(rel)


def audit_tracked_paths(files: list[str]) -> None:
    seen: set[str] = set()
    if not files:
        fail("repository contains no tracked files")
    for rel in files:
        path = PurePosixPath(rel)
        if unicodedata.normalize("NFC", rel) != rel:
            fail(f"path is not NFC-normalized: {rel}")
        if path.is_absolute() or ".." in path.parts or any(part in FORBIDDEN_PATH_PARTS for part in path.parts):
            fail(f"unsafe/generated tracked path: {rel}")
        if path.suffix.lower() in FORBIDDEN_TRACKED_SUFFIXES or rel.endswith("~"):
            fail(f"generated/sensitive file must not be tracked: {rel}")
        if rel.startswith(FORBIDDEN_LEGACY_PREFIXES) or rel in GENERATED_REPOSITORY_PATHS:
            fail(f"obsolete/generated release output: {rel}")
        key = rel.casefold()
        if key in seen:
            fail(f"case-colliding path: {rel}")
        seen.add(key)
        if (ROOT / rel).is_symlink():
            fail(f"symlinks are not allowed: {rel}")
        if path.suffix.lower() not in BINARY_SOURCE_SUFFIXES:
            text = read_text(rel)
            for label, pattern in SECRET_PATTERNS.items():
                if pattern.search(text):
                    fail(f"possible {label} committed in {rel}")


def audit_workflow_text(rel: str, text: str) -> None:
    if "permissions:" not in text:
        fail(f"workflow must declare permissions: {rel}")
    for trigger in HIGH_RISK_WORKFLOW_TRIGGERS:
        if trigger in text:
            fail(f"high-risk workflow trigger {trigger[:-1]}: {rel}")
    if re.search(r"\$\{\{\s*github\.event\.pull_request\.", text):
        fail(f"untrusted pull-request metadata interpolation: {rel}")
    for uses in re.findall(r"^\s*-?\s*uses:\s*([^\s#]+)", text, re.M):
        if uses.startswith(("./", "docker://")):
            continue
        if "@" not in uses or not re.fullmatch(r"[0-9a-f]{40}", uses.rsplit("@", 1)[1]):
            fail(f"workflow action must be full-SHA pinned: {rel}: {uses}")
    if len(re.findall(r"persist-credentials:\s*false\b", text)) != len(re.findall(r"uses:\s*actions/checkout@[0-9a-f]{40}\b", text)):
        fail(f"every checkout must disable persisted credentials: {rel}")
    if re.search(r"(?:curl|wget)[^\n|]*\|\s*(?:ba)?sh\b", text):
        fail(f"download-to-shell pattern detected: {rel}")
    if re.search(r"runs-on:\s*(?:ubuntu|windows)-latest\b", text):
        fail(f"workflow runner must not use -latest: {rel}")


def audit_workflows(files: list[str]) -> None:
    workflows = [rel for rel in files if rel.startswith(".github/workflows/") and rel.endswith((".yml", ".yaml"))]
    if not workflows:
        fail("no workflow files")
    for rel in workflows:
        audit_workflow_text(rel, read_text(rel))


def audit_current_runtime_identity() -> None:
    version = canonical_version()
    runtime = json.loads(source_text("runtime/windows-x64.json"))
    if runtime.get("platform") != "windows-x64":
        fail("runtime platform must be windows-x64")
    python_version = str(runtime.get("python_version", ""))
    if not re.fullmatch(r"\d+\.\d+\.\d+", python_version):
        fail("invalid Python runtime version")
    if runtime.get("python_url") != f"https://www.python.org/ftp/python/{python_version}/python-{python_version}-amd64.exe":
        fail("runtime contract must use exact official Python installer URL")
    if not re.fullmatch(r"[0-9a-f]{64}", str(runtime.get("python_sha256", ""))):
        fail("runtime contract SHA-256 invalid")
    wcl = source_text("app/keystonelens_companion/wcl.py")
    if 'https://www.warcraftlogs.com/oauth/token' not in wcl or 'https://www.warcraftlogs.com/api/v2/client' not in wcl or '/api/v2/user' in wcl:
        fail("Warcraft Logs API boundary drifted")
    for rel, line in (
        ("companion/source/app/keystonelens_companion/__init__.py", f'__version__ = "{version}"'),
        (BRIDGE_TOC, f"## Version: {version}"),
        ("companion/source/data-addon/KeystoneLensCompanionData/KeystoneLensCompanionData.toc", f"## Version: {version}"),
    ):
        if line not in read_text(rel).splitlines():
            fail(f"release identity mismatch in {rel}")
    from test_runtime_lock_parity import parse_requirements
    direct = parse_requirements(source_text("runtime/requirements-runtime.txt"), hashed=False)
    locked = parse_requirements(source_text("runtime/requirements-runtime.lock"), hashed=True)
    if not direct or any(name not in locked or locked[name][0] != pin[0] for name, pin in direct.items()):
        fail("runtime pin and hash lock drift")


def main() -> int:
    files = git_files()
    audit_tracked_paths(files)
    validate_bridge_runtime(set(files))
    validate_companion_observation_boundary(files)
    audit_companion_runtime()
    audit_libkeystone_wire_contract()
    audit_portable_distribution()
    audit_workflows(files)
    audit_current_runtime_identity()
    print(f"Retained source security invariants passed ({len(files)} tracked files).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
