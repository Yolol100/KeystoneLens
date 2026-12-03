#!/usr/bin/env python3
"""Retained historical regressions; original assertions, no real accounts.

Credential migration and watcher classes from 4f1be6405. Native Windows
DPAPI tests run only on Windows with synthetic strings and temporary files.
WCL cache locking uses real requests on Windows/package CI.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
APP = ROOT / "companion/source/app"
if "--package-root" in sys.argv:
    index = sys.argv.index("--package-root")
    if index + 1 >= len(sys.argv) or "--package-runtime" not in sys.argv:
        raise SystemExit("--package-root requires --package-runtime and an extracted complete package")
    package_root = Path(sys.argv[index + 1]).resolve() / "Windows-Companion"
    APP = package_root / "app"
    packages = package_root / "packages"
    if not APP.is_dir() or not packages.is_dir():
        raise SystemExit("Missing app/packages in extracted complete package")
    sys.path.insert(0, str(packages))
    del sys.argv[index:index + 2]
sys.path.insert(0, str(APP))

import keystonelens_companion.config as config
from keystonelens_companion.config import Config
from keystonelens_companion.watcher import ScreenshotWatcher

config_module = config


class FixturePatch:
    def __init__(self, case):
        self.case = case

    def setattr(self, target, attr, value):
        handle = patch.object(target, attr, value)
        handle.start()
        self.case.addCleanup(handle.stop)


class ConfigSecretMigrationScenarios(unittest.TestCase):
    def _path(self, root: str) -> Path:
        return Path(root) / "config.json"

    def _write(self, path: Path, data: dict[str, object]) -> None:
        path.write_text(json.dumps(data), encoding="utf-8")

    def _load_disk(self, path: Path) -> dict[str, object]:
        return json.loads(path.read_text(encoding="utf-8"))

    def _common_patches(self, path: Path, *, windows: bool):
        return (
            patch.object(config, "config_path", return_value=path),
            patch.object(config, "_is_windows", return_value=windows),
            patch.object(config, "autodetect_screenshots_path", return_value=""),
        )

    def test_plaintext_legacy_secret_is_migrated_to_dpapi_on_windows(self):
        with tempfile.TemporaryDirectory() as root:
            path = self._path(root)
            self._write(path, {
                "client_id": "client-id",
                "client_secret": "legacy-secret",
                "screenshots_path": r"C:\\WoW\\_retail_\\Screenshots",
            })
            path_patch, windows_patch, autodetect_patch = self._common_patches(path, windows=True)
            with (
                path_patch,
                windows_patch,
                autodetect_patch,
                patch.object(config, "_protect_secret", return_value="dpapi:v1:protected"),
            ):
                cfg = config.load_config()

            self.assertEqual(cfg.client_secret, "legacy-secret")
            disk = self._load_disk(path)
            self.assertNotIn("client_secret", disk)
            self.assertEqual(disk["client_secret_protected"], "dpapi:v1:protected")

    def test_dpapi_value_wins_and_duplicate_plaintext_is_removed(self):
        with tempfile.TemporaryDirectory() as root:
            path = self._path(root)
            self._write(path, {
                "client_id": "client-id",
                "client_secret": "stale-plaintext",
                "client_secret_protected": "dpapi:v1:old",
            })
            path_patch, windows_patch, autodetect_patch = self._common_patches(path, windows=True)
            with (
                path_patch,
                windows_patch,
                autodetect_patch,
                patch.object(config, "_unprotect_secret", return_value="trusted-secret"),
                patch.object(config, "_protect_secret", return_value="dpapi:v1:refreshed"),
            ):
                cfg = config.load_config()

            self.assertEqual(cfg.client_secret, "trusted-secret")
            disk = self._load_disk(path)
            self.assertNotIn("client_secret", disk)
            self.assertEqual(disk["client_secret_protected"], "dpapi:v1:refreshed")

    def test_corrupt_dpapi_never_falls_back_to_plaintext(self):
        with tempfile.TemporaryDirectory() as root:
            path = self._path(root)
            self._write(path, {
                "client_id": "client-id",
                "client_secret": "must-not-be-used",
                "client_secret_protected": "dpapi:v1:broken",
            })
            path_patch, windows_patch, autodetect_patch = self._common_patches(path, windows=True)
            with (
                path_patch,
                windows_patch,
                autodetect_patch,
                patch.object(config, "_unprotect_secret", side_effect=ValueError("bad blob")),
            ):
                cfg = config.load_config()

            self.assertEqual(cfg.client_secret, "")
            disk = self._load_disk(path)
            self.assertNotIn("client_secret", disk)
            self.assertNotIn("client_secret_protected", disk)

    def test_failed_dpapi_protection_scrubs_plaintext_and_disables_wcl(self):
        with tempfile.TemporaryDirectory() as root:
            path = self._path(root)
            self._write(path, {
                "client_id": "client-id",
                "client_secret": "legacy-secret",
            })
            path_patch, windows_patch, autodetect_patch = self._common_patches(path, windows=True)
            with (
                path_patch,
                windows_patch,
                autodetect_patch,
                patch.object(config, "_protect_secret", side_effect=OSError("DPAPI unavailable")),
            ):
                cfg = config.load_config()

            self.assertEqual(cfg.client_secret, "")
            self.assertFalse(cfg.wcl_configured)
            disk = self._load_disk(path)
            self.assertNotIn("client_secret", disk)
            self.assertNotIn("client_secret_protected", disk)

    def test_non_windows_plaintext_is_scrubbed_and_not_activated(self):
        with tempfile.TemporaryDirectory() as root:
            path = self._path(root)
            self._write(path, {
                "client_id": "client-id",
                "client_secret": "legacy-secret",
            })
            path_patch, windows_patch, autodetect_patch = self._common_patches(path, windows=False)
            with path_patch, windows_patch, autodetect_patch:
                cfg = config.load_config()

            self.assertEqual(cfg.client_secret, "")
            self.assertNotIn("client_secret", self._load_disk(path))

    def test_protected_only_config_is_read_without_rewrite(self):
        with tempfile.TemporaryDirectory() as root:
            path = self._path(root)
            original = {
                "client_id": "client-id",
                "client_secret_protected": "dpapi:v1:existing",
                "score_min": 84,
            }
            self._write(path, original)
            path_patch, windows_patch, autodetect_patch = self._common_patches(path, windows=True)
            with (
                path_patch,
                windows_patch,
                autodetect_patch,
                patch.object(config, "_unprotect_secret", return_value="secret") as unprotect,
                patch.object(config, "_protect_secret") as protect,
            ):
                cfg = config.load_config()

            self.assertEqual(cfg.client_secret, "secret")
            unprotect.assert_called_once_with("dpapi:v1:existing")
            protect.assert_not_called()
            self.assertEqual(self._load_disk(path), original)

    def test_read_only_migration_failure_never_activates_plaintext_secret(self):
        with tempfile.TemporaryDirectory() as root:
            path = self._path(root)
            self._write(path, {
                "client_id": "client-id",
                "client_secret": "legacy-secret",
            })
            calls = 0

            def fail_writes(target: Path, data: dict[str, object]) -> None:
                nonlocal calls
                calls += 1
                raise OSError("read-only config")

            path_patch, windows_patch, autodetect_patch = self._common_patches(path, windows=True)
            with (
                path_patch,
                windows_patch,
                autodetect_patch,
                patch.object(config, "_protect_secret", return_value="dpapi:v1:new"),
                patch.object(config, "_atomic_write_config", side_effect=fail_writes),
            ):
                cfg = config.load_config()

            self.assertGreaterEqual(calls, 2)
            self.assertEqual(cfg.client_secret, "")
            # A genuinely read-only file cannot be repaired in-process, but the
            # application must still refuse to use its plaintext credential.
            self.assertEqual(self._load_disk(path)["client_secret"], "legacy-secret")

class _RacingPath:
    def __init__(self, name: str, mtime: int, fail: bool = False):
        self.name = name
        self.suffix = '.png'
        self._mtime = mtime
        self._fail = fail
    def is_file(self): return True
    def stat(self):
        if self._fail:
            raise FileNotFoundError(self.name)
        return SimpleNamespace(st_mtime_ns=self._mtime)
    def __str__(self): return self.name

class _Folder:
    def __init__(self, paths): self.paths = paths
    def iterdir(self): return iter(self.paths)

class _Files:
    def __init__(self):
        self.seen = []
        self.committed = []
        self.deleted = []
        self.fragments = []
        self.decode_failures_cleared = []

    def clear_decode_failure(self, path):
        self.decode_failures_cleared.append(str(path))

    def mark_seen(self, path, sig):
        self.seen.append((str(path), sig))

    def commit_snapshot(self, path, sig):
        self.committed.append((str(path), sig))

    def delete_if_unchanged(self, path, sig):
        self.deleted.append((str(path), sig))
        return True

    def retain_fragment(self, path, sig):
        self.fragments.append((str(path), sig))

    def mark_decode_failure(self, _path, _sig):
        return False

class _Assembler:
    def __init__(self, pending: bool = False):
        self.pending = pending

    def has_pending_streams(self):
        return self.pending

class WatcherTests(unittest.TestCase):
    def test_candidate_scan_survives_file_disappearing_during_stat(self):
        folder = _Folder([
            _RacingPath('old.png', 1),
            _RacingPath('gone.png', 2, fail=True),
            _RacingPath('new.png', 3),
        ])
        watcher = ScreenshotWatcher(folder, lambda _snapshot: None)
        watcher._initial_backfill_pending = False
        files, backfill = watcher._list_candidates()
        self.assertFalse(backfill)
        self.assertEqual([str(path) for path in files], ['old.png', 'new.png'])

    def test_complete_snapshot_is_committed_after_successful_delivery(self):
        statuses = []
        snapshot = object()
        watcher = ScreenshotWatcher(Path('screenshots'), lambda value: value is snapshot, statuses.append)
        watcher.files = _Files()
        watcher.assembler = _Assembler(pending=False)
        sig = (123, 456)

        with patch(
            'keystonelens_companion.watcher.decode_image_result',
            return_value=(True, True, snapshot),
        ):
            should_stop_backfill = watcher._consume(Path('shot.png'), sig, backfill=False)

        self.assertFalse(should_stop_backfill)
        self.assertEqual(watcher.files.committed, [('shot.png', sig)])
        self.assertEqual(watcher.files.seen, [('shot.png', sig)])
        self.assertEqual(statuses[-1], 'Transport • complete snapshot received')

    def test_delivery_exception_keeps_frame_uncommitted_for_retry(self):
        statuses = []
        snapshot = object()

        def fail_delivery(_snapshot):
            raise RuntimeError('engine unavailable')

        watcher = ScreenshotWatcher(Path('screenshots'), fail_delivery, statuses.append)
        watcher.files = _Files()
        watcher.assembler = _Assembler(pending=False)
        sig = (123, 456)

        with patch(
            'keystonelens_companion.watcher.decode_image_result',
            return_value=(True, True, snapshot),
        ):
            should_stop_backfill = watcher._consume(Path('shot.png'), sig, backfill=False)

        self.assertFalse(should_stop_backfill)
        self.assertEqual(watcher.files.committed, [])
        self.assertEqual(watcher.files.seen, [])
        self.assertEqual(statuses[-1], 'Transport • snapshot processing: RuntimeError • retry')

def test_dpapi_secret_round_trip_is_not_plaintext() -> None:
    secret = "wcl-secret-native-windows-check"
    protected = config_module._protect_secret(secret)

    assert protected.startswith("dpapi:v1:")
    assert secret not in protected
    assert config_module._unprotect_secret(protected) == secret

def test_config_persists_wcl_secret_only_as_dpapi(tmp_path, monkeypatch) -> None:
    path = tmp_path / "config.json"
    monkeypatch.setattr(config_module, "config_path", lambda: path)

    original = Config(
        client_id="client-id",
        client_secret="super-secret-value",
        screenshots_path=r"C:\Games\World of Warcraft\_retail_\Screenshots",
    )
    config_module.save_config(original)

    raw_text = path.read_text(encoding="utf-8")
    raw = json.loads(raw_text)
    assert "client_secret" not in raw
    assert "super-secret-value" not in raw_text
    assert raw["client_secret_protected"].startswith("dpapi:v1:")

    loaded = config_module.load_config()
    assert loaded.client_id == original.client_id
    assert loaded.client_secret == original.client_secret
    assert loaded.screenshots_path == original.screenshots_path

def test_corrupt_dpapi_blob_fails_closed(tmp_path, monkeypatch) -> None:
    path = tmp_path / "config.json"
    monkeypatch.setattr(config_module, "config_path", lambda: path)
    path.write_text(
        json.dumps(
            {
                "client_id": "client-id",
                "client_secret_protected": "dpapi:v1:not-valid-base64!",
                "screenshots_path": r"C:\Screenshots",
            }
        ),
        encoding="utf-8",
    )

    loaded = config_module.load_config()
    assert loaded.client_id == "client-id"
    assert loaded.client_secret == ""
    assert loaded.screenshots_path == r"C:\Screenshots"

def test_wcl_cache_disk_write_does_not_hold_data_lock(tmp_path, monkeypatch):
    cache = WCLCache(tmp_path / "wcl-cache.json")
    started = threading.Event()
    release = threading.Event()
    original_write_text = Path.write_text

    def blocking_write(path, *args, **kwargs):
        if path.name == "wcl-cache.tmp":
            started.set()
            assert release.wait(2.0)
        return original_write_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", blocking_write)
    result = WCLResult(
        "Applicant", "Realm", "Dungeon", 250, None, time.time(),
        target_key=10, not_found=True,
    )
    worker = threading.Thread(target=lambda: cache.put("eu", result), daemon=True)
    worker.start()
    assert started.wait(2.0)
    acquired = cache._lock.acquire(timeout=0.5)
    try:
        assert acquired, "cache data lock remained held during filesystem I/O"
    finally:
        if acquired:
            cache._lock.release()
        release.set()
    worker.join(2.0)
    assert not worker.is_alive()

def test_wcl_backoff_uses_monotonic_clock():
    source = APP / "keystonelens_companion" / "wcl.py"
    text = source.read_text(encoding="utf-8")
    assert "time.time() < self._blocked_until" not in text
    assert "time.time() >= self._blocked_until" not in text
    assert "time.time() > self._blocked_until" not in text
    assert "time.time() <= self._blocked_until" not in text
    assert "self._blocked_until = time.time() +" not in text
    assert "time.monotonic() < self._blocked_until" in text

class RetainedSourceTests(unittest.TestCase):
    def test_monotonic_backoff(self):
        test_wcl_backoff_uses_monotonic_clock()


@unittest.skipUnless(os.name == "nt", "native Windows DPAPI contract")
class NativeWindowsTests(unittest.TestCase):
    def test_dpapi_round_trip(self):
        test_dpapi_secret_round_trip_is_not_plaintext()

    def test_dpapi_persistence(self):
        with tempfile.TemporaryDirectory() as root:
            test_config_persists_wcl_secret_only_as_dpapi(Path(root), FixturePatch(self))

    def test_dpapi_corrupt_blob(self):
        with tempfile.TemporaryDirectory() as root:
            test_corrupt_dpapi_blob_fails_closed(Path(root), FixturePatch(self))


class PackageRuntimeTests(unittest.TestCase):
    def test_wcl_cache_io_does_not_hold_data_lock(self):
        # Windows package verification supplies the pinned requests runtime.
        # Source-only CI must not claim this scenario ran.
        if "--package-runtime" not in RUN_MODES:
            self.skipTest("requires packaged runtime or explicit installed dependencies")
        from keystonelens_companion.models import WCLResult as result_type
        from keystonelens_companion.wcl import WCLCache as cache_type
        globals()["WCLResult"] = result_type
        globals()["WCLCache"] = cache_type
        with tempfile.TemporaryDirectory() as root:
            test_wcl_cache_disk_write_does_not_hold_data_lock(Path(root), FixturePatch(self))


RUN_MODES = set(sys.argv[1:])
if __name__ == "__main__":
    if "--package-runtime" in sys.argv:
        sys.argv.remove("--package-runtime")
    unittest.main(verbosity=2)
