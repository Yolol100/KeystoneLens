#!/usr/bin/env python3
"""Retained runtime regressions recovered from 4f1be6405b08dfb4210d9816c90a1236bfbd3031.

Historic assertions are preserved except obsolete rio=None constructor
arguments and the canonical addon source location. All network calls are
blocked, and configuration and generated files use temporary directories.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
from pathlib import Path
import re
import struct
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import zlib

REPO_ROOT = Path(__file__).resolve().parents[3]
ROOT = REPO_ROOT / "companion/source"
parser = argparse.ArgumentParser()
parser.add_argument("--package-root", type=Path)
args, remaining = parser.parse_known_args()
sys.argv[1:] = remaining
APP = ROOT / "app"
if args.package_root:
    companion = args.package_root.resolve() / "Windows-Companion"
    APP = companion / "app"
    packages = companion / "packages"
    if not APP.is_dir() or not packages.is_dir():
        raise SystemExit("Missing app or dependencies in extracted complete package")
    sys.path.insert(0, str(packages))
sys.path.insert(0, str(APP))

import requests
from PIL import Image
from keystonelens_companion import aps1, config, wcl
from keystonelens_companion.aps1 import MAGIC, parse_snapshot
from keystonelens_companion.addon_sync import TooltipCacheSync, render_data_addon_toc
from keystonelens_companion.config import Config, load_config, save_config
from keystonelens_companion.engine import ApplicantEngine, _generation_is_newer
from keystonelens_companion.models import Applicant, Listing, Snapshot
from keystonelens_companion.registries import (
    MIDNIGHT_SEASON_2, canonical_dungeon_name, season_for_dungeon, wcl_zone_for_dungeon,
)
from keystonelens_companion.watcher import ScreenshotWatcher
from keystonelens_companion.wcl import WCLCache, WCLClient, _reduce_ranks

config_mod = config
LOCALES = ("deDE", "esES", "esMX", "frFR", "itIT", "koKR", "ptBR", "ruRU", "zhCN", "zhTW")


class Fixture:
    def __init__(self, stack):
        self.stack = stack

    def setattr(self, obj, attr, value):
        self.stack.enter_context(patch.object(obj, attr, value))


@contextlib.contextmanager
def raises(kind, match=None):
    try:
        yield
    except kind as exc:
        if match and not re.search(match, str(exc)):
            raise AssertionError(f"exception message mismatch: {exc}")
    else:
        raise AssertionError(f"expected {kind.__name__}")


# Historical: companion/source/app/tests/test_backend_lifecycle.py
def _minimal_packet(version: int = 12, *, generation: int = 1, flags: int = 0) -> bytes:
    body = bytes([0, 0, 0]) + struct.pack(">H", 0) + struct.pack(">H", 0)
    total = 4 + 1 + 2 + 1 + 1 + len(body) + 4
    prefix = MAGIC + bytes([version]) + struct.pack(">H", total) + bytes([flags, generation]) + body
    return prefix + struct.pack(">I", zlib.crc32(prefix) & 0xFFFFFFFF)

def _current_packet_with_one_applicant(*, version: int = 12, generation: int = 9) -> bytes:
    assert version in (12, 13)
    body = bytearray()
    body += b"\x00"  # no listing
    body += b"\x00"  # no version block
    body += b"\x00"  # no leader-key block
    body += struct.pack(">H", 1)
    body += struct.pack(">I", 0x01020304)  # applicant id
    body += b"\x02"  # member index
    body += b"\x08"  # class id
    body += struct.pack(">H", 71)  # spec id
    body += struct.pack(">H", 639)  # item level
    body += struct.pack(">H", 2468)  # Raider.IO current score
    body += struct.pack(">H", 2501)  # Raider.IO main score
    body += b"\x01"  # RIO profile present
    body += bytes([14, 13, 4, 5, 6, 7, 8])
    body += b"\x02"  # role byte (DPS)
    name = b"Applicant-Realm"
    body += bytes([len(name)]) + name
    body += b"\x03"  # application has 3 members
    body += struct.pack(">H", 3123)  # Blizzard M+ score
    body += bytes([12, 15])  # Blizzard dungeon/best keys
    body += struct.pack(">H", 0)  # roster count
    total = 4 + 1 + 2 + 1 + 1 + len(body) + 4
    prefix = MAGIC + bytes([version]) + struct.pack(">H", total) + bytes([0, generation]) + bytes(body)
    return prefix + struct.pack(">I", zlib.crc32(prefix) & 0xFFFFFFFF)

def test_minimal_current_aps1_snapshot_round_trip():
    snapshot = parse_snapshot(_minimal_packet(12, generation=7))
    assert snapshot.listing is None
    assert snapshot.applicants == ()
    assert snapshot.party == ()
    assert snapshot.listing_generation == 7

def test_closed_wcl_client_forgets_secret_and_returns_without_network(tmp_path):
    client = WCLClient("id", "top-secret", WCLCache(tmp_path / "wcl.json"))
    called = []
    client._http.post = lambda *a, **k: called.append((a, k))  # type: ignore[method-assign]
    client.close()
    result = client.fetch_batch_current_dungeon([
        ("A", "realm", "Realm", "EU", 71, "Dungeon", 10),
    ])
    assert len(result) == 1 and result[0].error == "WCL client closed"
    assert client.client_secret == ""
    assert called == []

def test_wcl_rank_reduction_uses_only_matching_finite_percentiles():
    bracket = _reduce_ranks([
        {"spec": "Arms", "rankPercent": 80},
        {"spec": "Arms", "rankPercent": 60},
        {"spec": "Fury", "rankPercent": 100},
        {"spec": "Arms", "rankPercent": 150},
    ], "Arms")
    assert bracket is not None
    assert bracket.run_count == 2
    assert bracket.best_percentile == 80
    assert bracket.average_percentile == 70

def test_engine_rejects_stale_listing_generation_and_wraps_forward():
    updates = []
    engine = ApplicantEngine(None, updates.append)
    try:
        listing = Listing(activity_id=1, key_level=10, dungeon_name="Dungeon")
        a1 = Applicant(1, 1, 1, 71, 600, 0, 0, 2, "One-Realm")
        a2 = Applicant(2, 1, 1, 71, 600, 0, 0, 2, "Two-Realm")
        engine.handle_snapshot(Snapshot(listing, None, (a1,), listing_generation=255))
        assert [r.applicant.name for r in updates[-1].rows] == ["One-Realm"]

        # 1 is the next generation after 255 on the Bridge's 1..255 ring.
        assert _generation_is_newer(1, 255)
        engine.handle_snapshot(Snapshot(listing, None, (a2,), listing_generation=1))
        assert [r.applicant.name for r in updates[-1].rows] == ["Two-Realm"]

        count = len(updates)
        engine.handle_snapshot(Snapshot(listing, None, (a1,), listing_generation=255))
        assert len(updates) == count
        assert [r.applicant.name for r in updates[-1].rows] == ["Two-Realm"]
    finally:
        engine.stop()

def test_current_v12_applicant_layout_matches_lua_writer_exactly():
    snapshot = parse_snapshot(_current_packet_with_one_applicant(version=12))
    assert len(snapshot.applicants) == 1
    applicant = snapshot.applicants[0]
    assert applicant.applicant_id == 0x01020304
    assert applicant.member_idx == 2
    assert applicant.class_id == 8
    assert applicant.spec_id == 71
    assert applicant.ilvl == 639
    assert applicant.rio_score == 2468
    assert applicant.rio_main_score == 2501
    assert applicant.rio_profile is True
    assert applicant.rio_best_key == 14
    assert applicant.rio_best_dungeon_key == 13
    assert applicant.rio_timed_at_or_above == 4
    assert applicant.rio_timed_at_or_above_minus1 == 5
    assert applicant.rio_timed_at_or_above_minus2 == 6
    assert applicant.rio_completed_at_or_above_minus1 == 7
    assert applicant.rio_dungeon_count == 8
    assert applicant.role_byte == 2
    assert applicant.name == "Applicant-Realm"
    assert applicant.application_member_count == 3
    assert applicant.blizzard_score == 3123
    assert applicant.blizzard_best_dungeon_key == 12
    assert applicant.blizzard_best_key == 15

def test_current_v13_partial_layout_uses_same_applicant_record_shape():
    snapshot = parse_snapshot(_current_packet_with_one_applicant(version=13, generation=10))
    applicant = snapshot.applicants[0]
    assert applicant.application_member_count == 3
    assert applicant.blizzard_score == 3123
    assert applicant.name == "Applicant-Realm"

def test_partial_snapshot_with_missing_listing_keeps_last_listing_and_rows():
    updates = []
    engine = ApplicantEngine(None, updates.append)
    try:
        listing = Listing(activity_id=1, key_level=10, dungeon_name="Dungeon A")
        a = Applicant(1, 1, 1, 71, 600, 0, 0, 2, "One-Realm")
        engine.handle_snapshot(Snapshot(listing, None, (a,), listing_generation=4))
        engine.handle_snapshot(Snapshot(
            None, None, (), listing_generation=4, applicants_unavailable=True,
        ))
        state = updates[-1]
        assert state.listing == listing
        assert [row.applicant.name for row in state.rows] == ["One-Realm"]
        assert "keeping last valid list" in state.status
    finally:
        engine.stop()

def test_partial_snapshot_without_version_preserves_confirmed_region_and_realm():
    from keystonelens_companion.models import VersionInfo

    updates = []
    engine = ApplicantEngine(None, updates.append)
    try:
        listing = Listing(activity_id=1, key_level=10, dungeon_name="Dungeon A")
        a = Applicant(1, 1, 1, 71, 600, 0, 0, 2, "One")
        version = VersionInfo(addon_version="x", game_version="x", region_id=1, player_name="Leader-Illidan")
        engine.handle_snapshot(Snapshot(listing, version, (a,), listing_generation=5))
        assert engine._region == "US"
        assert engine._default_realm == "Illidan"

        engine.handle_snapshot(Snapshot(
            None, None, (), listing_generation=5, applicants_unavailable=True,
        ))
        assert engine._region == "US"
        assert engine._default_realm == "Illidan"
        assert updates[-1].rows[0].region == "US"
    finally:
        engine.stop()

def test_stale_snapshot_rejection_preserves_newer_pending_fragments(tmp_path, monkeypatch):
    from keystonelens_companion import watcher as watcher_module
    from keystonelens_companion.watcher import ScreenshotWatcher

    updates = []
    engine = ApplicantEngine(None, updates.append)
    try:
        listing = Listing(activity_id=1, key_level=10, dungeon_name="Dungeon")
        current = Applicant(2, 1, 1, 71, 600, 0, 0, 2, "Current-Realm")
        stale = Applicant(1, 1, 1, 71, 600, 0, 0, 2, "Stale-Realm")
        engine.handle_snapshot(Snapshot(listing, None, (current,), listing_generation=2))

        pending = tmp_path / "newer-fragment.png"
        pending.write_bytes(b"newer fragment")
        stale_file = tmp_path / "stale-complete.png"
        stale_file.write_bytes(b"stale complete")

        watcher = ScreenshotWatcher(tmp_path, engine.handle_snapshot)
        pending_sig = watcher.files.signature(pending)
        stale_sig = watcher.files.signature(stale_file)
        watcher.files.retain_fragment(pending, pending_sig)

        stale_snapshot = Snapshot(listing, None, (stale,), listing_generation=1)
        monkeypatch.setattr(
            watcher_module,
            "decode_image_result",
            lambda _path, _assembler: (True, True, stale_snapshot),
        )

        watcher._consume(stale_file, stale_sig, backfill=False)

        assert [row.applicant.name for row in updates[-1].rows] == ["Current-Realm"]
        assert pending.exists(), "rejecting a stale snapshot must not delete newer fragments"
        assert str(pending) in watcher.files.pending_fragment_files
    finally:
        engine.stop()

def test_completed_snapshot_does_not_delete_another_pending_fragment_stream(tmp_path, monkeypatch):
    """A complete stream must not consume recovery files owned by another stream."""
    from keystonelens_companion import watcher as watcher_module
    from keystonelens_companion.watcher import ScreenshotWatcher

    newer_fragment = tmp_path / "newer-stream-fragment.png"
    newer_fragment.write_bytes(b"newer fragment")
    completed_frame = tmp_path / "older-stream-complete.png"
    completed_frame.write_bytes(b"older complete")

    watcher = ScreenshotWatcher(tmp_path, lambda _snapshot: True)
    newer_sig = watcher.files.signature(newer_fragment)
    completed_sig = watcher.files.signature(completed_frame)
    watcher.files.retain_fragment(newer_fragment, newer_sig)
    # Model a second, still-incomplete FragmentAssembler stream. The complete
    # snapshot returned below belongs to another stream.
    watcher.assembler._streams[(99, 1)] = (time.time(), object(), {})  # type: ignore[assignment]

    snapshot = Snapshot(None, None, (), listing_generation=7)
    monkeypatch.setattr(
        watcher_module,
        "decode_image_result",
        lambda _path, _assembler: (True, True, snapshot),
    )

    watcher._consume(completed_frame, completed_sig, backfill=True)

    assert newer_fragment.exists(), "another incomplete stream must remain restart-recoverable"
    assert str(newer_fragment) in watcher.files.pending_fragment_files

# Historical: companion/source/app/tests/test_hardening.py
def test_decode_rejects_oversized_screenshot_before_opening():
    class HugePath:
        def stat(self):
            return SimpleNamespace(st_size=aps1.MAX_SCREENSHOT_BYTES + 1)

    fake_zxing = SimpleNamespace(BarcodeFormat=SimpleNamespace(QRCode="QR"), read_barcodes=lambda *_a, **_k: [])
    with patch.dict("sys.modules", {"zxingcpp": fake_zxing}):
        with raises(aps1.APS1Error, match="file size"):
            aps1.decode_image_result(HugePath(), aps1.FragmentAssembler())

def test_decode_rejects_excessive_image_dimension(tmp_path):
    path = tmp_path / "wide.png"
    Image.new("RGB", (aps1.MAX_IMAGE_DIMENSION + 1, 1), "white").save(path)
    fake_zxing = SimpleNamespace(BarcodeFormat=SimpleNamespace(QRCode="QR"), read_barcodes=lambda *_a, **_k: [])
    with patch.dict("sys.modules", {"zxingcpp": fake_zxing}):
        with raises(aps1.APS1Error, match="dimensions"):
            aps1.decode_image_result(path, aps1.FragmentAssembler())

def test_short_aps1_qr_is_rejected_without_index_error(tmp_path):
    import sys

    path = tmp_path / "short.png"
    Image.new("RGB", (64, 64), "white").save(path)
    fake_zxing = SimpleNamespace(
        BarcodeFormat=SimpleNamespace(QRCode="QR"),
        read_barcodes=lambda *_a, **_k: [SimpleNamespace(bytes=b"APS1")],
    )
    with patch.dict(sys.modules, {"zxingcpp": fake_zxing}):
        owned, consumed, snapshot = aps1.decode_image_result(path, aps1.FragmentAssembler())
    assert owned is True
    assert consumed is False
    assert snapshot is None

def test_incomplete_fragment_does_not_mask_complete_qr_in_same_image(tmp_path):
    import sys

    path = tmp_path / "mixed.png"
    Image.new("RGB", (64, 64), "white").save(path)
    fragment_raw = b"APS1" + bytes([aps1.FRAGMENT_VERSION]) + b"fragment"
    complete_raw = b"APS1\x0ccomplete"
    fake_zxing = SimpleNamespace(
        BarcodeFormat=SimpleNamespace(QRCode="QR"),
        read_barcodes=lambda *_a, **_k: [
            SimpleNamespace(bytes=fragment_raw),
            SimpleNamespace(bytes=complete_raw),
        ],
    )
    expected = object()
    assembler = aps1.FragmentAssembler()
    with patch.dict(sys.modules, {"zxingcpp": fake_zxing}), \
         patch.object(aps1, "parse_fragment", return_value=object()), \
         patch.object(assembler, "push", return_value=None) as push, \
         patch.object(aps1, "parse_snapshot", return_value=expected) as parse_snapshot:
        owned, consumed, snapshot = aps1.decode_image_result(path, assembler)

    assert owned is True
    assert consumed is True
    assert snapshot is expected
    push.assert_called_once()
    parse_snapshot.assert_called_once_with(complete_raw)

def test_incomplete_fragment_in_crop_does_not_mask_complete_qr_elsewhere(tmp_path):
    import sys

    path = tmp_path / "large.png"
    Image.new("RGB", (900, 900), "white").save(path)
    fragment_raw = b"APS1" + bytes([aps1.FRAGMENT_VERSION]) + b"fragment"
    complete_raw = b"APS1\x0ccomplete"
    batches = iter([
        [SimpleNamespace(bytes=fragment_raw)],  # raw crop
        [],                                      # enlarged crop
        [SimpleNamespace(bytes=complete_raw)],   # full image fallback
    ])
    fake_zxing = SimpleNamespace(
        BarcodeFormat=SimpleNamespace(QRCode="QR"),
        read_barcodes=lambda *_a, **_k: next(batches),
    )
    expected = object()
    assembler = aps1.FragmentAssembler()
    with patch.dict(sys.modules, {"zxingcpp": fake_zxing}), \
         patch.object(aps1, "parse_fragment", return_value=object()), \
         patch.object(assembler, "push", return_value=None), \
         patch.object(aps1, "parse_snapshot", return_value=expected):
        owned, consumed, snapshot = aps1.decode_image_result(path, assembler)

    assert owned is True
    assert consumed is True
    assert snapshot is expected

def test_crash_log_records_version_component_severity_and_bounds_growth(tmp_path):
    from unittest.mock import patch
    from keystonelens_companion import __version__
    from keystonelens_companion import __main__ as app_main

    target = tmp_path / "keystonelens.log"
    target.write_bytes(b"x" * (app_main.MAX_CRASH_LOG_BYTES + 128))
    try:
        raise RuntimeError("controlled crash marker")
    except RuntimeError as exc:
        with patch.object(app_main, "log_path", return_value=target):
            app_main._write_crash_log(type(exc), exc, exc.__traceback__)

    text = target.read_text(encoding="utf-8")
    assert "[FATAL]" in text
    assert f"KeystoneLens {__version__} Companion" in text
    assert "controlled crash marker" in text
    assert target.stat().st_size < app_main.CRASH_LOG_TAIL_BYTES + 16_384

def test_fragment_assembler_bounds_incomplete_streams():
    assembler = aps1.FragmentAssembler(max_streams=3)
    for stream_id in range(10):
        fragment = aps1.Fragment(
            stream_id=stream_id,
            generation=1,
            index=0,
            count=2,
            inner_len=640,
            inner_crc=0,
            chunk=b"x" * aps1.FRAGMENT_CHUNK_BYTES,
        )
        assert assembler.push(fragment) is None
    assert len(assembler._streams) == 3
    assert {key[0] for key in assembler._streams} == {7, 8, 9}

def test_watcher_does_not_deliver_after_stop_boundary(tmp_path):
    delivered = []
    watcher = ScreenshotWatcher(tmp_path, delivered.append)
    path = tmp_path / "frame.png"
    path.write_bytes(b"x")
    sig = (1, 1)
    snapshot = object()

    def decode_and_stop(*_args, **_kwargs):
        watcher.stop_event.set()
        return True, True, snapshot

    with patch("keystonelens_companion.watcher.decode_image_result", side_effect=decode_and_stop), \
         patch.object(watcher.files, "mark_seen") as mark_seen, \
         patch.object(watcher.files, "commit_snapshot") as commit:
        assert watcher._consume(path, sig, False) is False
    assert delivered == []
    mark_seen.assert_not_called()
    commit.assert_not_called()

def test_transport_bookkeeping_is_memory_bounded(tmp_path):
    from keystonelens_companion.transport_pipeline import (
        MAX_DECODE_FAILURES,
        MAX_PENDING_DELETES,
        TransportFileLifecycle,
    )

    lifecycle = TransportFileLifecycle()
    for i in range(MAX_DECODE_FAILURES + 100):
        lifecycle.mark_decode_failure(tmp_path / f"bad-{i}.png", (i, 1), retry_limit=99)
    assert len(lifecycle.decode_failures) == MAX_DECODE_FAILURES

    lifecycle.pending_deletes = {
        str(tmp_path / f"locked-{i}.png"): ((i, 1), 1, 0.0)
        for i in range(MAX_PENDING_DELETES + 100)
    }
    lifecycle.bound_memory()
    assert len(lifecycle.pending_deletes) == MAX_PENDING_DELETES

def test_oversized_wcl_cache_is_ignored(tmp_path):
    from keystonelens_companion import wcl
    target = tmp_path / "wcl.json"
    target.write_bytes(b"{" + b"x" * (wcl.MAX_CACHE_FILE_BYTES + 1))
    cache = wcl.WCLCache(target)
    assert cache.count() == 0

def test_wcl_cache_rejects_future_and_nonfinite_evidence(tmp_path):
    import time
    from keystonelens_companion import wcl

    target = tmp_path / "wcl.json"
    cache = wcl.WCLCache(target)
    key = cache._key("EU", "Realm", "Applicant", 71, "Altar of Fangs", 10)
    now = time.time()

    cache._data[key] = {
        "name": "Applicant",
        "realm": "Realm",
        "dungeon_name": "Altar of Fangs",
        "spec_id": 71,
        "fetched_at": now,
        "bracket": {
            "key_level": 0,
            "best_percentile": float("nan"),
            "median_percentile": 50.0,
            "average_percentile": 50.0,
            "run_count": 2,
        },
        "metric_brackets": {},
        "not_found": False,
        "error": "",
    }
    assert cache.get("EU", "Realm", "Applicant", 71, "Altar of Fangs", 10) is None
    assert key not in cache._data

    cache._data[key] = {
        "name": "Applicant",
        "realm": "Realm",
        "dungeon_name": "Altar of Fangs",
        "spec_id": 71,
        "fetched_at": now + wcl.MAX_CACHE_FUTURE_SKEW_SECONDS + 1,
        "bracket": None,
        "metric_brackets": {},
        "not_found": True,
        "error": "",
    }
    assert cache.get("EU", "Realm", "Applicant", 71, "Altar of Fangs", 10) is None
    assert key not in cache._data

def test_wcl_cache_prunes_invalid_nonfinite_rows_on_load(tmp_path):
    import time
    from keystonelens_companion import wcl

    target = tmp_path / "wcl.json"
    target.write_text(json.dumps({
        "bad": {
            "name": "Applicant",
            "realm": "Realm",
            "dungeon_name": "Altar of Fangs",
            "spec_id": 71,
            "fetched_at": time.time(),
            "bracket": {
                "key_level": 10,
                "best_percentile": float("nan"),
                "median_percentile": 50.0,
                "average_percentile": 50.0,
                "run_count": 2,
            },
            "metric_brackets": {},
            "not_found": False,
            "error": "",
        }
    }), encoding="utf-8")
    cache = wcl.WCLCache(target)
    assert cache.count() == 0
    persisted = json.loads(target.read_text(encoding="utf-8"))
    assert persisted == {}

def test_transient_locked_screenshot_is_never_retired_as_permanent_decode_failure(tmp_path):
    watcher = ScreenshotWatcher(tmp_path, lambda _snapshot: None)
    path = tmp_path / "locked.png"
    path.write_bytes(b"still owned by WoW")
    sig = watcher.files.signature(path)

    locked = PermissionError("sharing violation")
    locked.winerror = 32
    with patch("keystonelens_companion.watcher.decode_image_result", side_effect=locked):
        for _ in range(5):
            assert watcher._consume(path, sig, False) is False

    assert not watcher.files.is_seen(path, sig)
    assert str(path) not in watcher.files.decode_failures

def test_permanent_access_denied_screenshot_is_eventually_retired(tmp_path):
    watcher = ScreenshotWatcher(tmp_path, lambda _snapshot: None)
    path = tmp_path / "denied.png"
    path.write_bytes(b"not readable by policy")
    sig = watcher.files.signature(path)
    denied = PermissionError("access denied")
    denied.winerror = 5

    with patch("keystonelens_companion.watcher.decode_image_result", side_effect=denied):
        for _ in range(3):
            watcher._consume(path, sig, False)

    assert watcher.files.is_seen(path, sig)

# Historical: companion/source/app/tests/test_filesystem_failures.py
def test_config_atomic_replace_failure_preserves_last_valid_file(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    path.write_text('{"screenshots_path":"C:/old"}', encoding="utf-8")
    monkeypatch.setattr(config_mod, "config_path", lambda: path)

    original_replace = Path.replace

    def fail_config_replace(self: Path, target: Path):
        if self == path.with_suffix(".tmp") and Path(target) == path:
            raise OSError("simulated locked config")
        return original_replace(self, target)

    monkeypatch.setattr(Path, "replace", fail_config_replace)
    with raises(OSError, match="simulated locked config"):
        config_mod.save_config(config_mod.Config(screenshots_path="C:/new"))

    assert path.read_text(encoding="utf-8") == '{"screenshots_path":"C:/old"}'

def test_generated_addon_atomic_replace_failure_preserves_last_valid_data(tmp_path, monkeypatch):
    screenshots = tmp_path / "World of Warcraft" / "_retail_" / "Screenshots"
    screenshots.mkdir(parents=True)

    initial = TooltipCacheSync(str(screenshots))
    assert initial.write([]) is True
    assert initial.path is not None
    old_data = initial.path.read_text(encoding="utf-8")

    retry = TooltipCacheSync(str(screenshots))
    assert retry.path is not None
    data_tmp = retry.path.with_suffix(".tmp")
    original_replace = Path.replace

    def fail_data_replace(self: Path, target: Path):
        if self == data_tmp and Path(target) == retry.path:
            raise OSError("simulated locked Data.lua")
        return original_replace(self, target)

    monkeypatch.setattr(Path, "replace", fail_data_replace)
    assert retry.write([]) is False
    assert "simulated locked Data.lua" in retry.last_error
    assert retry.path.read_text(encoding="utf-8") == old_data

def test_first_generated_addon_data_failure_does_not_publish_incomplete_toc(tmp_path, monkeypatch):
    screenshots = tmp_path / "World of Warcraft" / "_retail_" / "Screenshots"
    screenshots.mkdir(parents=True)

    sync = TooltipCacheSync(str(screenshots))
    assert sync.path is not None
    assert sync.toc_path is not None
    data_tmp = sync.path.with_suffix(".tmp")
    original_replace = Path.replace

    def fail_first_data_replace(self: Path, target: Path):
        if self == data_tmp and Path(target) == sync.path:
            raise OSError("simulated first Data.lua replace failure")
        return original_replace(self, target)

    monkeypatch.setattr(Path, "replace", fail_first_data_replace)
    assert sync.write([]) is False
    assert "simulated first Data.lua replace failure" in sync.last_error
    assert not sync.path.exists()
    assert not sync.toc_path.exists(), "Do not expose a generated addon that references missing Data.lua"

def test_generated_addon_noop_sync_repairs_missing_toc(tmp_path):
    screenshots = tmp_path / "World of Warcraft" / "_retail_" / "Screenshots"
    screenshots.mkdir(parents=True)

    sync = TooltipCacheSync(str(screenshots))
    assert sync.write([]) is True
    assert sync.path is not None and sync.toc_path is not None
    assert sync.path.exists() and sync.toc_path.exists()

    sync.toc_path.unlink()
    assert not sync.toc_path.exists()

    # A semantic no-op is only successful when the complete generated addon is
    # loadable. Missing metadata must be healed even when Data.lua is unchanged.
    assert sync.write([]) is True
    assert sync.toc_path.exists()

# Historical: companion/source/app/tests/test_qr_backend.py
def test_zxing_qr_backend_accepts_keystonelens_payload(tmp_path):
    raw = b"APS1\x01fixture"
    expected = object()
    calls = []

    fake_zxing = SimpleNamespace(
        BarcodeFormat=SimpleNamespace(QRCode="QR"),
        read_barcodes=lambda image, formats=None: (
            calls.append((image.size, formats)) or [SimpleNamespace(bytes=raw)]
        ),
    )
    image_path = tmp_path / "capture.png"
    Image.new("RGB", (64, 64), "white").save(image_path)

    with patch.dict(sys.modules, {"zxingcpp": fake_zxing}), patch.object(
        aps1, "parse_snapshot", return_value=expected
    ):
        owned, consumed, snapshot = aps1.decode_image_result(image_path, aps1.FragmentAssembler())

    assert owned is True
    assert consumed is True
    assert snapshot is expected
    assert calls and calls[0][1] == "QR"

def test_fragment_expiry_uses_monotonic_clock_only():
    fragment = aps1.Fragment(
        stream_id=1,
        generation=1,
        index=0,
        count=2,
        inner_len=640,
        inner_crc=0,
        chunk=b"x" * aps1.FRAGMENT_CHUNK_BYTES,
    )
    assembler = aps1.FragmentAssembler(ttl=5.0)

    with patch.object(
        aps1.time,
        "time",
        side_effect=AssertionError("fragment TTL must not use the wall clock"),
    ), patch.object(aps1.time, "monotonic", side_effect=[100.0, 104.0, 106.0]):
        assert assembler.push(fragment) is None
        assert assembler.has_pending_streams() is True
        assert assembler.has_pending_streams() is False

def test_missing_qr_runtime_error_is_english():
    with patch.dict(sys.modules, {"zxingcpp": None}):
        try:
            aps1.decode_image_result(Path("unused.png"), aps1.FragmentAssembler())
        except RuntimeError as exc:
            assert str(exc).startswith("QR decoder unavailable:")
        else:
            raise AssertionError("missing QR decoder must raise RuntimeError")

# Historical: companion/source/app/tests/test_network_failures.py
class Response:
    def __init__(self, status_code: int, payload=None, headers=None, json_error: Exception | None = None):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}
        self._json_error = json_error

    def json(self):
        if self._json_error is not None:
            raise self._json_error
        return self._payload

def test_wcl_oauth_failure_matrix_is_explicit(tmp_path, status):
    client = wcl.WCLClient("client", "secret", wcl.WCLCache(tmp_path / "wcl.json"))
    try:
        client._http.post = Mock(return_value=Response(status, {}))
        with raises(wcl.WCLError, match=str(status)):
            client.test()
    finally:
        client.close()

def test_wcl_oauth_invalid_json_is_explicit(tmp_path):
    client = wcl.WCLClient("client", "secret", wcl.WCLCache(tmp_path / "wcl.json"))
    try:
        client._http.post = Mock(return_value=Response(200, json_error=ValueError("bad")))
        with raises(wcl.WCLError, match="invalid JSON"):
            client.test()
    finally:
        client.close()

def test_wcl_graphql_failure_matrix_does_not_persist_error(tmp_path, status, expected):
    cache = wcl.WCLCache(tmp_path / "wcl.json")
    client = wcl.WCLClient("client", "secret", cache)
    try:
        client._resolve_encounter_id = Mock(return_value=123)
        client._post_graphql = Mock(return_value=Response(status, {}, {"Retry-After": "7"}))
        jobs = [("Applicant", "realm", "Realm", "EU", 71, "Altar of Fangs", 10)]
        result = client.fetch_batch_current_dungeon(jobs)[0]
        assert result.error == expected
        assert cache.count() == 0
    finally:
        client.close()

def test_wcl_graphql_invalid_200_json_is_explicit_and_not_cached(tmp_path):
    cache = wcl.WCLCache(tmp_path / "wcl.json")
    client = wcl.WCLClient("client", "secret", cache)
    try:
        client._resolve_encounter_id = Mock(return_value=123)
        client._post_graphql = Mock(return_value=Response(200, json_error=ValueError("bad")))
        jobs = [("Applicant", "realm", "Realm", "EU", 71, "Altar of Fangs", 10)]
        result = client.fetch_batch_current_dungeon(jobs)[0]
        assert "GraphQL error" in result.error
        assert cache.count() == 0
    finally:
        client.close()

# Historical: companion/source/app/tests/test_comparable_addon_contract.py
def _assert_grouped_dungeon_metadata(toc: str) -> None:
    assert toc.count("## Group: KeystoneLensBridge") == 1
    assert toc.count("## Category: Dungeons & Raids") == 1
    for locale in LOCALES:
        assert toc.count(f"## Category-{locale}:") == 1

def test_generated_addon_uses_shared_group_and_localized_category():
    _assert_grouped_dungeon_metadata(render_data_addon_toc())

def test_bridge_and_checked_in_data_addon_share_group_and_category():
    bridge_toc = (REPO_ROOT / "addon/KeystoneLensBridge/KeystoneLensBridge.toc").read_text(encoding="utf-8")
    data_toc = (ROOT / "data-addon/KeystoneLensCompanionData/KeystoneLensCompanionData.toc").read_text(encoding="utf-8")

    _assert_grouped_dungeon_metadata(bridge_toc)
    _assert_grouped_dungeon_metadata(data_toc)

# Historical: companion/source/app/tests/test_season2.py
def test_midnight_season2_wcl_cache_is_migrated_off_ptr_evidence():
    from keystonelens_companion.config import cache_path

    assert cache_path().name == "wcl-cache-prod55.json"

def test_season2_name_variants_are_canonicalized():
    aliases = {
        "Blinding Vale": "The Blinding Vale",
        "The Blinding Vale": "The Blinding Vale",
        "King's Rest": "Kings' Rest",
        "King’s Rest": "Kings' Rest",
        "King‘s Rest": "Kings' Rest",
        "Kingʼs Rest": "Kings' Rest",
        "Kings’ Rest": "Kings' Rest",
        "Kings' Rest": "Kings' Rest",
    }
    for raw, expected in aliases.items():
        assert canonical_dungeon_name(raw) == expected
        season = season_for_dungeon(raw)
        assert season is not None and season.key == "midnight-s2"
        assert wcl_zone_for_dungeon(raw) == 55


@contextlib.contextmanager
def isolated_fixture():
    with tempfile.TemporaryDirectory(prefix="keystone-contract-") as directory, contextlib.ExitStack() as stack:
        temp = Path(directory)
        stack.enter_context(patch.dict(os.environ, {
            "LOCALAPPDATA": str(temp / "localapp"), "HOME": str(temp),
            "USERPROFILE": str(temp), "KEYSTONELENS_DISABLE_FORCE_EXIT_WATCHDOG": "1",
        }))
        stack.enter_context(patch.object(requests.sessions.Session, "request",
            side_effect=AssertionError("unexpected real HTTP request")))
        yield temp, Fixture(stack)


class HistoricalRuntimeContracts(unittest.TestCase):
    def test_minimal_current_aps1_snapshot_round_trip(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_minimal_current_aps1_snapshot_round_trip()

    def test_closed_wcl_client_forgets_secret_and_returns_without_network(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_closed_wcl_client_forgets_secret_and_returns_without_network(tmp_path=tmp_path)

    def test_wcl_rank_reduction_uses_only_matching_finite_percentiles(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_wcl_rank_reduction_uses_only_matching_finite_percentiles()

    def test_engine_rejects_stale_listing_generation_and_wraps_forward(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_engine_rejects_stale_listing_generation_and_wraps_forward()

    def test_current_v12_applicant_layout_matches_lua_writer_exactly(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_current_v12_applicant_layout_matches_lua_writer_exactly()

    def test_current_v13_partial_layout_uses_same_applicant_record_shape(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_current_v13_partial_layout_uses_same_applicant_record_shape()

    def test_partial_snapshot_with_missing_listing_keeps_last_listing_and_rows(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_partial_snapshot_with_missing_listing_keeps_last_listing_and_rows()

    def test_partial_snapshot_without_version_preserves_confirmed_region_and_realm(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_partial_snapshot_without_version_preserves_confirmed_region_and_realm()

    def test_stale_snapshot_rejection_preserves_newer_pending_fragments(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_stale_snapshot_rejection_preserves_newer_pending_fragments(tmp_path=tmp_path, monkeypatch=monkeypatch)

    def test_completed_snapshot_does_not_delete_another_pending_fragment_stream(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_completed_snapshot_does_not_delete_another_pending_fragment_stream(tmp_path=tmp_path, monkeypatch=monkeypatch)

    def test_decode_rejects_oversized_screenshot_before_opening(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_decode_rejects_oversized_screenshot_before_opening()

    def test_decode_rejects_excessive_image_dimension(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_decode_rejects_excessive_image_dimension(tmp_path=tmp_path)

    def test_short_aps1_qr_is_rejected_without_index_error(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_short_aps1_qr_is_rejected_without_index_error(tmp_path=tmp_path)

    def test_incomplete_fragment_does_not_mask_complete_qr_in_same_image(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_incomplete_fragment_does_not_mask_complete_qr_in_same_image(tmp_path=tmp_path)

    def test_incomplete_fragment_in_crop_does_not_mask_complete_qr_elsewhere(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_incomplete_fragment_in_crop_does_not_mask_complete_qr_elsewhere(tmp_path=tmp_path)

    def test_crash_log_records_version_component_severity_and_bounds_growth(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_crash_log_records_version_component_severity_and_bounds_growth(tmp_path=tmp_path)

    def test_fragment_assembler_bounds_incomplete_streams(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_fragment_assembler_bounds_incomplete_streams()

    def test_watcher_does_not_deliver_after_stop_boundary(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_watcher_does_not_deliver_after_stop_boundary(tmp_path=tmp_path)

    def test_transport_bookkeeping_is_memory_bounded(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_transport_bookkeeping_is_memory_bounded(tmp_path=tmp_path)

    def test_oversized_wcl_cache_is_ignored(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_oversized_wcl_cache_is_ignored(tmp_path=tmp_path)

    def test_wcl_cache_rejects_future_and_nonfinite_evidence(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_wcl_cache_rejects_future_and_nonfinite_evidence(tmp_path=tmp_path)

    def test_wcl_cache_prunes_invalid_nonfinite_rows_on_load(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_wcl_cache_prunes_invalid_nonfinite_rows_on_load(tmp_path=tmp_path)

    def test_transient_locked_screenshot_is_never_retired_as_permanent_decode_failure(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_transient_locked_screenshot_is_never_retired_as_permanent_decode_failure(tmp_path=tmp_path)

    def test_permanent_access_denied_screenshot_is_eventually_retired(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_permanent_access_denied_screenshot_is_eventually_retired(tmp_path=tmp_path)

    def test_config_atomic_replace_failure_preserves_last_valid_file(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_config_atomic_replace_failure_preserves_last_valid_file(tmp_path=tmp_path, monkeypatch=monkeypatch)

    def test_generated_addon_atomic_replace_failure_preserves_last_valid_data(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_generated_addon_atomic_replace_failure_preserves_last_valid_data(tmp_path=tmp_path, monkeypatch=monkeypatch)

    def test_first_generated_addon_data_failure_does_not_publish_incomplete_toc(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_first_generated_addon_data_failure_does_not_publish_incomplete_toc(tmp_path=tmp_path, monkeypatch=monkeypatch)

    def test_generated_addon_noop_sync_repairs_missing_toc(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_generated_addon_noop_sync_repairs_missing_toc(tmp_path=tmp_path)

    def test_zxing_qr_backend_accepts_keystonelens_payload(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_zxing_qr_backend_accepts_keystonelens_payload(tmp_path=tmp_path)

    def test_fragment_expiry_uses_monotonic_clock_only(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_fragment_expiry_uses_monotonic_clock_only()

    def test_missing_qr_runtime_error_is_english(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_missing_qr_runtime_error_is_english()

    def test_wcl_oauth_failure_matrix_is_explicit_case_1(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_wcl_oauth_failure_matrix_is_explicit(tmp_path=tmp_path, status=400)

    def test_wcl_oauth_failure_matrix_is_explicit_case_2(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_wcl_oauth_failure_matrix_is_explicit(tmp_path=tmp_path, status=401)

    def test_wcl_oauth_failure_matrix_is_explicit_case_3(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_wcl_oauth_failure_matrix_is_explicit(tmp_path=tmp_path, status=403)

    def test_wcl_oauth_failure_matrix_is_explicit_case_4(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_wcl_oauth_failure_matrix_is_explicit(tmp_path=tmp_path, status=429)

    def test_wcl_oauth_failure_matrix_is_explicit_case_5(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_wcl_oauth_failure_matrix_is_explicit(tmp_path=tmp_path, status=500)

    def test_wcl_oauth_failure_matrix_is_explicit_case_6(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_wcl_oauth_failure_matrix_is_explicit(tmp_path=tmp_path, status=502)

    def test_wcl_oauth_failure_matrix_is_explicit_case_7(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_wcl_oauth_failure_matrix_is_explicit(tmp_path=tmp_path, status=503)

    def test_wcl_oauth_invalid_json_is_explicit(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_wcl_oauth_invalid_json_is_explicit(tmp_path=tmp_path)

    def test_wcl_graphql_failure_matrix_does_not_persist_error_case_1(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_wcl_graphql_failure_matrix_does_not_persist_error(tmp_path=tmp_path, status=400, expected='WCL HTTP 400')

    def test_wcl_graphql_failure_matrix_does_not_persist_error_case_2(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_wcl_graphql_failure_matrix_does_not_persist_error(tmp_path=tmp_path, status=401, expected='WCL login invalid')

    def test_wcl_graphql_failure_matrix_does_not_persist_error_case_3(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_wcl_graphql_failure_matrix_does_not_persist_error(tmp_path=tmp_path, status=403, expected='WCL login invalid')

    def test_wcl_graphql_failure_matrix_does_not_persist_error_case_4(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_wcl_graphql_failure_matrix_does_not_persist_error(tmp_path=tmp_path, status=404, expected='WCL HTTP 404')

    def test_wcl_graphql_failure_matrix_does_not_persist_error_case_5(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_wcl_graphql_failure_matrix_does_not_persist_error(tmp_path=tmp_path, status=409, expected='WCL HTTP 409')

    def test_wcl_graphql_failure_matrix_does_not_persist_error_case_6(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_wcl_graphql_failure_matrix_does_not_persist_error(tmp_path=tmp_path, status=429, expected='WCL rate limit')

    def test_wcl_graphql_failure_matrix_does_not_persist_error_case_7(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_wcl_graphql_failure_matrix_does_not_persist_error(tmp_path=tmp_path, status=500, expected='WCL HTTP 500')

    def test_wcl_graphql_failure_matrix_does_not_persist_error_case_8(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_wcl_graphql_failure_matrix_does_not_persist_error(tmp_path=tmp_path, status=502, expected='WCL HTTP 502')

    def test_wcl_graphql_failure_matrix_does_not_persist_error_case_9(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_wcl_graphql_failure_matrix_does_not_persist_error(tmp_path=tmp_path, status=503, expected='WCL HTTP 503')

    def test_wcl_graphql_invalid_200_json_is_explicit_and_not_cached(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_wcl_graphql_invalid_200_json_is_explicit_and_not_cached(tmp_path=tmp_path)

    def test_generated_addon_uses_shared_group_and_localized_category(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_generated_addon_uses_shared_group_and_localized_category()

    def test_bridge_and_checked_in_data_addon_share_group_and_category(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_bridge_and_checked_in_data_addon_share_group_and_category()

    def test_midnight_season2_wcl_cache_is_migrated_off_ptr_evidence(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_midnight_season2_wcl_cache_is_migrated_off_ptr_evidence()

    def test_season2_name_variants_are_canonicalized(self):
        with isolated_fixture() as (tmp_path, monkeypatch):
            test_season2_name_variants_are_canonicalized()


class CurrentArchitectureContracts(unittest.TestCase):
    def test_retail_path_accepts_custom_drives_spaces_unicode_and_offline_drive(self):
        for value in (
            r"D:\Games & Apps\World of Warcraft\_retail_\Screenshots",
            r"E:\Spellen\W" + chr(0xF6) + r"rld of Warcraft\_retail_\Screenshots",
            r"F:\Games\_RETAIL_\SCREENSHOTS",
        ):
            with self.subTest(value=value):
                self.assertTrue(config.valid_screenshots_path(value))
                self.assertTrue(Config(screenshots_path=value).ready)

    def test_invalid_screenshot_path_and_existing_file_are_rejected(self):
        with isolated_fixture() as (temp, _):
            retail = temp / "_retail_"
            retail.mkdir()
            file_path = retail / "Screenshots"
            file_path.write_text("fixture", encoding="utf-8")
            for value in ("", str(temp), str(temp / "_classic_" / "Screenshots"),
                          str(retail / ".." / "_retail_" / "Screenshots"), str(file_path),
                          "_retail_/Screenshots\0"):
                with self.subTest(value=value):
                    self.assertFalse(config.valid_screenshots_path(value))
                    self.assertFalse(Config(screenshots_path=value).ready)
            file_path.unlink()
            file_path.mkdir()
            self.assertTrue(config.valid_screenshots_path(str(file_path)))

    def test_invalid_path_cannot_save_or_start_runtime(self):
        from keystonelens_companion import __main__ as module
        with isolated_fixture() as (temp, _):
            invalid = str(temp / "_classic_" / "Screenshots")
            app = module.App.__new__(module.App)
            app.screenshots_var = Mock()
            app.screenshots_var.get.return_value = invalid
            app.root = Mock()
            app.cfg = Config(client_id="fixture-id", client_secret="fixture-secret", screenshots_path=invalid)
            with patch.object(module, "save_config") as save, patch.object(
                module.messagebox, "showerror"
            ) as error, patch.object(app, "start_runtime") as start:
                app._save_settings()
                error.assert_called_once()
                save.assert_not_called()
                start.assert_not_called()
            app._shutdown_started = False
            app.watcher = None
            app.wcl = None
            app.engine = Mock()
            app.status_var = Mock()
            with patch.object(module, "TooltipCacheSync") as sync, patch.object(
                module, "WCLClient"
            ) as wcl_client, patch.object(module, "ScreenshotWatcher") as watcher:
                app.start_runtime()
                sync.assert_not_called()
                wcl_client.assert_not_called()
                watcher.assert_not_called()
                app.engine.set_wcl.assert_called_once_with(None)
                app.status_var.set.assert_called_once()

    def test_partial_listing_change_preserves_rows_but_invalidates_old_evidence(self):
        from keystonelens_companion.models import WCLBracket, WCLResult
        updates = []
        engine = ApplicantEngine(None, updates.append)
        try:
            old = Listing(activity_id=1, key_level=10, dungeon_name="Altar of Fangs")
            new = Listing(activity_id=2, key_level=11, dungeon_name="Murder Row")
            a = Applicant(1, 1, 1, 71, 600, 0, 0, 2, "One-Realm")
            b = Applicant(2, 1, 1, 71, 600, 0, 0, 2, "Two-Realm")
            engine.handle_snapshot(Snapshot(old, None, (a, b), listing_generation=9))
            view = engine._views[b.identity]
            revision = view.revision
            view.wcl = WCLResult("Two", "Realm", "Altar of Fangs", 71, None, time.time(),
                                 target_key=10, metric_brackets={"dps": WCLBracket(10, 90, 90, 1, 90)},
                                 source_season="midnight-s2")
            view.wcl_status = "ready"
            engine.handle_snapshot(Snapshot(new, None, (a,), listing_generation=9, applicants_unavailable=True))
            self.assertEqual({row.applicant.name for row in updates[-1].rows}, {"One-Realm", "Two-Realm"})
            kept = engine._views[b.identity]
            self.assertEqual(kept.snapshot_listing, new)
            self.assertIsNone(kept.wcl)
            self.assertEqual(kept.wcl_status, "disabled")
            self.assertGreater(kept.revision, revision)
            engine.handle_snapshot(Snapshot(new, None, (a,), listing_generation=9))
            self.assertEqual([r.applicant.name for r in updates[-1].rows], ["One-Realm"])
        finally:
            engine.stop()

    def test_title_only_edit_preserves_same_dungeon_wcl_evidence(self):
        from keystonelens_companion.models import WCLBracket, WCLResult
        updates = []
        engine = ApplicantEngine(None, updates.append)
        try:
            old = Listing(activity_id=1, key_level=10, dungeon_name="Altar of Fangs", listing_name="Old")
            new = Listing(activity_id=1, key_level=10, dungeon_name="Altar of Fangs", listing_name="New")
            a = Applicant(1, 1, 1, 71, 600, 0, 0, 2, "One-Realm")
            engine.handle_snapshot(Snapshot(old, None, (a,), listing_generation=7))
            view = engine._views[a.identity]
            revision = view.revision
            evidence = WCLResult("One", "Realm", old.dungeon_name, 71, None, time.time(),
                                 target_key=10, metric_brackets={"dps": WCLBracket(10, 90, 90, 1, 90)},
                                 source_season="midnight-s2")
            view.wcl = evidence
            view.wcl_status = "ready"
            engine.handle_snapshot(Snapshot(new, None, (a,), listing_generation=7))
            kept = engine._views[a.identity]
            self.assertEqual(kept.snapshot_listing, new)
            self.assertIs(kept.wcl, evidence)
            self.assertEqual(kept.revision, revision)
        finally:
            engine.stop()

    def test_poll_surfaces_preload_write_failure(self):
        import queue
        from keystonelens_companion.__main__ import App
        from keystonelens_companion.models import EngineState
        app = App.__new__(App)
        app._shutdown_started = False
        app.q = queue.Queue()
        app.root = Mock()
        app.status_var = Mock()
        app._render_applicants = Mock()
        app.tooltip_sync = Mock()
        app.tooltip_sync.write.return_value = False
        app.tooltip_sync.last_error = "simulated locked Data.lua"
        state = EngineState(None, (), (), "Ready", revision=1)
        app.q.put(("state", state))
        app._poll()
        app._render_applicants.assert_called_once_with(state)
        status = app.status_var.set.call_args.args[0].casefold()
        self.assertIn("preload-fout", status)
        self.assertIn("simulated locked data.lua", status)
        app.root.after.assert_called_once()

    def test_current_config_defaults_and_normalization(self):
        cfg = config._normalize_config({})
        self.assertEqual(cfg.region, "EU")
        self.assertEqual(cfg.cache_ttl_seconds, config.DEFAULT_CACHE_TTL_SECONDS)
        self.assertFalse(cfg.ready)
        self.assertFalse(cfg.wcl_configured)
        for invalid in (True, -1, 1_000_000_000, "bad", float("inf")):
            cfg = config._normalize_config({"region": "not-a-region", "cache_ttl_seconds": invalid,
                                            "score_min": 1, "show_wcl": False})
            self.assertEqual(cfg.region, "EU")
            self.assertEqual(cfg.cache_ttl_seconds, config.DEFAULT_CACHE_TTL_SECONDS)
            self.assertNotIn("score_min", config._config_payload(cfg))
        cfg = config._normalize_config({"region": " us ", "cache_ttl_seconds": 600})
        self.assertEqual((cfg.region, cfg.cache_ttl_seconds), ("US", 600))

    def test_cleanup_signals_and_closes_before_joining_engine(self):
        from keystonelens_companion.__main__ import App
        app = App.__new__(App)
        calls = []
        app._shutdown_cleaned = False
        app._shutdown_started = True
        app._shutdown_step_timeout = 0.5
        app._shutdown_warnings = []
        app._arm_force_exit_watchdog = Mock()
        app.watcher = Mock()
        app.wcl = Mock()
        app.engine = Mock()
        app.watcher.request_stop.side_effect = lambda: calls.append("watcher-request")
        app.engine.request_stop.side_effect = lambda: calls.append("engine-request")
        app.watcher.stop.side_effect = lambda **kw: calls.append("watcher-stop")
        app.wcl.close.side_effect = lambda: calls.append("wcl-close")
        app.engine.stop.side_effect = lambda **kw: calls.append("engine-stop")
        app._cleanup_after_ui()
        self.assertLess(calls.index("engine-request"), calls.index("engine-stop"))
        self.assertLess(calls.index("wcl-close"), calls.index("engine-stop"))
        self.assertLess(calls.index("watcher-request"), calls.index("watcher-stop"))
        self.assertIsNone(app.wcl)
        self.assertIsNone(app.watcher)

    def test_season_provenance_cache_roundtrip_and_rejection(self):
        from dataclasses import replace, asdict
        from keystonelens_companion.models import WCLBracket, WCLResult
        with isolated_fixture() as (temp, _):
            path = temp / "wcl.json"
            good = WCLResult("Applicant", "Realm", "Altar of Fangs", 71, None, time.time(),
                             target_key=10, metric_brackets={"dps": WCLBracket(10, 90, 90, 1, 90)},
                             source_season="midnight-s2")
            bad = replace(good, source_season="midnight-s1")
            cache = WCLCache(path)
            cache.put("EU", bad)
            self.assertEqual(cache.count(), 0)
            cache.put("EU", good)
            cache = WCLCache(path)
            query = ("EU", "Realm", "Applicant", 71, "Altar of Fangs", 10)
            self.assertEqual(cache.get(*query).source_season, "midnight-s2")
            self.assertIsNone(cache.get("US", *query[1:]))
            self.assertIsNone(cache.get("EU", "OtherRealm", *query[2:]))
            self.assertIsNone(cache.get("EU", "Realm", "Applicant", 65, "Altar of Fangs", 10))
            self.assertIsNone(cache.get("EU", "Realm", "Applicant", 71, "Magisters' Terrace", 10))
            key = cache._key(*query)
            cache._data[key] = asdict(bad)
            self.assertIsNone(cache.get(*query))
            cache._data[key] = asdict(bad)
            self.assertEqual(cache.count(), 0)
            path.write_text(json.dumps({key: asdict(bad)}), encoding="utf-8")
            self.assertEqual(WCLCache(path).count(), 0)
            # Preserve existing context-version keyed rows with no explicit source,
            # rather than claiming their provenance was freshly confirmed.
            cache.put("EU", replace(good, source_season=""))
            self.assertEqual(cache.get(*query).source_season, "")

    def test_provider_binds_fresh_season_and_never_relabels_contradiction(self):
        from dataclasses import replace
        from keystonelens_companion.models import WCLBracket, WCLResult
        with isolated_fixture() as (temp, _):
            cache = WCLCache(temp / "wcl.json")
            client = WCLClient("fixture-id", "fixture-secret", cache)
            job = ("Applicant", "realm", "Realm", "EU", 71, "Altar of Fangs", 10)
            base = WCLResult("Applicant", "Realm", "Altar of Fangs", 71, None, time.time(),
                             target_key=10, metric_brackets={"dps": WCLBracket(10, 90, 90, 1, 90)})
            try:
                def inject(result):
                    def deliver(group, results):
                        results[group[0][0]] = result
                    return deliver
                with patch.object(client, "_fetch_group", side_effect=inject(replace(base, source_season="midnight-s1"))):
                    actual = client.fetch_batch_current_dungeon([job])[0]
                    self.assertIn("source season mismatch", actual.error)
                    self.assertEqual(cache.count(), 0)
                with patch.object(client, "_fetch_group", side_effect=inject(base)):
                    actual = client.fetch_batch_current_dungeon([job])[0]
                    self.assertEqual(actual.source_season, "midnight-s2")
                    self.assertEqual(actual.metric_brackets, base.metric_brackets)
                self.assertEqual(cache.get("EU", "Realm", "Applicant", 71, "Altar of Fangs", 10).source_season,
                                 "midnight-s2")
            finally:
                client.close()

    def test_preload_and_display_reject_contradictory_season(self):
        from dataclasses import replace
        from keystonelens_companion.models import ApplicantView, WCLBracket, WCLResult
        from keystonelens_companion.addon_sync import _rows_to_records
        from keystonelens_companion.preload_refresh import PreloadRefresher
        from keystonelens_companion.metrics import role_metric
        with isolated_fixture() as (temp, _):
            fetched = time.time() - 90
            good = WCLResult("Applicant", "Realm", "Altar of Fangs", 71, None, fetched,
                             target_key=10, metric_brackets={"dps": WCLBracket(10, 90, 90, 1, 90)},
                             source_season="midnight-s2")
            view = ApplicantView(Applicant(1,1,1,71,600,0,0,2,"Applicant-Realm"),
                                 Listing(key_level=10,dungeon_name="Altar of Fangs"),
                                 "EU", wcl=good, wcl_status="ready")
            self.assertEqual(role_metric(view), ("DPS",90.0))
            rec = _rows_to_records([view])[1][0]
            self.assertEqual((rec["season"],rec["fetched_at"]), ("midnight-s2",fetched))
            self.assertEqual(PreloadRefresher._record_from_result(good,71,"Altar of Fangs")["fetched_at"], fetched)
            for bad in (replace(good,source_season="midnight-s1"),replace(good,source_season="unknown")):
                view.wcl = bad
                self.assertIsNone(role_metric(view))
                self.assertEqual(_rows_to_records([view])[1], [])
                self.assertIsNone(PreloadRefresher._record_from_result(bad,71,"Altar of Fangs"))
            self.assertIsNone(PreloadRefresher._record_from_result(good,65,"Altar of Fangs"))
            self.assertIsNone(PreloadRefresher._record_from_result(good,71,"Murder Row"))
            for bad in (replace(good,dungeon_name="Murder Row"),replace(good,spec_id=65)):
                view.wcl = bad
                self.assertIsNone(role_metric(view))
                self.assertEqual(_rows_to_records([view])[1], [])
            season1 = replace(good,dungeon_name="Magisters' Terrace",source_season="midnight-s1")
            view.wcl = season1
            view.snapshot_listing = Listing(key_level=10,dungeon_name="Magisters' Terrace")
            self.assertEqual(_rows_to_records([view])[1], [])
            self.assertIsNone(PreloadRefresher._record_from_result(season1,71,"Magisters' Terrace"))

    def test_async_engine_rejects_explicit_wrong_season_result(self):
        import threading
        from dataclasses import replace
        from keystonelens_companion.models import WCLBracket, WCLResult
        ready = threading.Event()
        updates = []
        def update(state):
            updates.append(state)
            if any(row.wcl_status == "error" for row in state.rows):
                ready.set()
        class Client:
            def fetch_batch_current_dungeon(self,jobs,**kw):
                return [
                    WCLResult(name,realm,dungeon,spec,None,time.time(),target_key=target,
                              metric_brackets={"dps":WCLBracket(10,90,90,1,90)},
                              source_season="midnight-s1")
                    for name,slug,realm,region,spec,dungeon,target in jobs
                ]
        engine = ApplicantEngine(Client(), update)
        try:
            engine.handle_snapshot(Snapshot(Listing(key_level=10,dungeon_name="Altar of Fangs"),None,
                                            (Applicant(1,1,1,71,600,0,0,2,"Applicant-Realm"),),listing_generation=1))
            self.assertTrue(ready.wait(3), "mismatch never surfaced as a provider error")
            row = updates[-1].rows[0]
            self.assertEqual(row.wcl_status,"error")
            self.assertIn("source season mismatch",row.wcl.error)
            self.assertFalse(row.wcl.metric_brackets)
        finally:
            engine.stop()

    def test_registry_keeps_eight_current_dungeons_in_production_zone(self):
        from keystonelens_companion.registries import ACTIVE_SEASON_KEY
        self.assertEqual(ACTIVE_SEASON_KEY, "midnight-s2")
        self.assertEqual(MIDNIGHT_SEASON_2.dungeons, (
            "Altar of Fangs", "Murder Row", "Den of Nalorakk", "The Blinding Vale",
            "Voidscar Arena", "Kings' Rest", "Ruby Life Pools", "Temple of Sethraliss",
        ))
        self.assertTrue(all(wcl_zone_for_dungeon(name) == 55 for name in MIDNIGHT_SEASON_2.dungeons))

    def test_live_catalog_and_corrected_fallback(self):
        # Exact later source correction e7443538e2ffff7df4ea8edb39e84e2f1f46c1dc.
        expected = {
            "Altar of Fangs": 12993, "Murder Row": 12813, "Den of Nalorakk": 12825,
            "The Blinding Vale": 12859, "Voidscar Arena": 12923, "Kings' Rest": 61762,
            "Ruby Life Pools": 162521, "Temple of Sethraliss": 111877,
        }
        client = object.__new__(WCLClient)
        with patch.object(client, "_fetch_zone_encounters", return_value={}) as catalog:
            for name, identifier in expected.items():
                self.assertEqual(client._resolve_encounter_id(name), identifier)
            self.assertEqual(client._resolve_encounter_id("Blinding Vale"), expected["The Blinding Vale"])
            self.assertEqual(client._resolve_encounter_id("King's Rest"), expected["Kings' Rest"])
            self.assertIsNone(client._resolve_encounter_id("Unknown fixture dungeon"))
            self.assertTrue(all(call.args == (55,) for call in catalog.call_args_list))
        with patch.object(client, "_fetch_zone_encounters",
                          return_value={client._encounter_key("Den of Nalorakk"): 999999}):
            self.assertEqual(client._resolve_encounter_id("Den of Nalorakk"), 999999)

    def test_current_graphql_role_metric_and_valid_rows(self):
        from keystonelens_companion.constants import SPEC_NAMES
        with isolated_fixture() as (temp, _):
            for spec_id, metric in ((71, "dps"), (65, "hps")):
                with self.subTest(spec_id=spec_id):
                    client = WCLClient("fixture-id", "fixture-secret", WCLCache(temp / f"wcl-{spec_id}.json"))
                    try:
                        spec = SPEC_NAMES[spec_id].replace(" ", "")
                        payload = {"data": {
                            "rateLimitData": {"limitPerHour": 3600, "pointsSpentThisHour": 12, "pointsResetIn": 600},
                            "characterData": {"c0": {"name": "Applicant", "role": {"ranks": [
                                {"spec": spec, "rankPercent": 80.0}, {"spec": spec, "rankPercent": 90.0},
                                {"spec": spec, "rankPercent": 150.0}, {"spec": "WrongSpec", "rankPercent": 100.0},
                            ]}}},
                        }}
                        client._resolve_encounter_id = Mock(return_value=123)
                        client._post_graphql = Mock(return_value=Response(200, payload))
                        result = client.fetch_batch_current_dungeon([
                            ("Applicant", "realm", "Realm", "EU", spec_id, "Altar of Fangs", 10),
                        ])[0]
                        query = client._post_graphql.call_args.args[0]["query"]
                        self.assertIn(f"metric:{metric}, byBracket:true, compare:Parses", query)
                        self.assertNotIn("metric:playerscore", query)
                        self.assertNotIn("metric:playerspeed", query)
                        self.assertEqual(result.error, "")
                        self.assertEqual(set(result.metric_brackets), {metric})
                        self.assertEqual(result.metric_brackets[metric].run_count, 2)
                        self.assertEqual(result.metric_brackets[metric].average_percentile, 85.0)
                    finally:
                        client.close()

    def test_oversized_configuration_fail_closed(self):
        with isolated_fixture() as (temp, _):
            target = temp / "config.json"
            target.write_bytes(b"{" + b"x" * (config.MAX_CONFIG_FILE_BYTES + 1))
            with patch.object(config, "config_path", return_value=target), patch.object(
                config, "autodetect_screenshots_path", return_value="AUTO"
            ):
                cfg = load_config()
            self.assertEqual(cfg.screenshots_path, "AUTO")
            self.assertEqual(cfg.region, "EU")
            self.assertFalse(cfg.wcl_configured)

    def test_nonfinite_percentiles_fail_closed(self):
        from keystonelens_companion.metrics import safe_percentile
        for value in (float("nan"), float("inf"), float("-inf"), None, "invalid"):
            self.assertIsNone(safe_percentile(value))

    def test_crash_report_bounded_large_unicode_exception(self):
        from keystonelens_companion import __main__ as app
        with isolated_fixture() as (temp, _):
            log = temp / "crash.log"
            log.write_bytes(b"x" * (app.MAX_CRASH_LOG_BYTES + 128))
            try:
                raise RuntimeError(chr(0x20ac) * app.MAX_CRASH_LOG_BYTES + "controlled-tail")
            except RuntimeError as exc:
                with patch.object(app, "log_path", return_value=log):
                    app._write_crash_log(type(exc), exc, exc.__traceback__)
            self.assertIn("[FATAL]", log.read_text(encoding="utf-8"))
            self.assertIn("controlled-tail", log.read_text(encoding="utf-8"))
            self.assertLess(log.stat().st_size, app.CRASH_LOG_TAIL_BYTES + 1024)


class CurrentSourceContracts(unittest.TestCase):
    def test_portable_builder_retains_historical_hygiene(self):
        text = (ROOT / "portable/build-portable.ps1").read_text(encoding="utf-8")
        markers = (
            r"runtime\windows-x64.json", r"runtime\requirements-runtime.lock",
            r"scripts\make_deterministic_zip.py",
            "Remove-Item -LiteralPath (Join-Path $Runtime 'Scripts')",
            r"Lib\site-packages\pip", "Remove-Item -LiteralPath (Join-Path $Packages 'bin')",
            "-Filter 'RECORD'", "Remove-GeneratedPythonArtifacts -Root $Stage",
            "& $Python -B -I", r"& $Python -B (Join-Path $SourceRoot 'scripts\make_deterministic_zip.py')",
            "generated __pycache__ directories", "unused pip-generated console scripts",
            "pip-generated RECORD metadata", r"'Lib\ensurepip', 'Lib\venv', 'tcl\nmake'",
            "Portable runtime must contain exactly python.exe and pythonw.exe as executable files.",
            "KeystoneLens-Setup.exe", "KeystoneLens.exe", "KeystoneLens-Uninstall.exe", "KeystoneLens-WoW-Watcher.exe",
        )
        for marker in markers:
            self.assertIn(marker, text)
        self.assertNotIn(r"installer\windows", text)

    def test_current_version_and_no_legacy_qr_dependency(self):
        version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        self.assertRegex(version,r"^\d+\.\d+\.\d+$")
        for relative, marker in (
            ("app/keystonelens_companion/__init__.py", f'__version__ = "{version}"'),
            ("data-addon/KeystoneLensCompanionData/KeystoneLensCompanionData.toc", f"## Version: {version}"),
        ):
            self.assertIn(marker,(ROOT/relative).read_text(encoding="utf-8").splitlines())
        self.assertIn(f"## Version: {version}",(REPO_ROOT/"addon/KeystoneLensBridge/KeystoneLensBridge.toc").read_text(encoding="utf-8").splitlines())
        lock = (ROOT / "runtime/requirements-runtime.lock").read_text(encoding="utf-8")
        direct = (ROOT / "runtime/requirements-runtime.txt").read_text(encoding="utf-8")
        builder = (ROOT / "portable/build-portable.ps1").read_text(encoding="utf-8")
        self.assertNotIn("pyzbar",(lock+direct+builder).lower())
        self.assertIn("zxing-cpp==3.1.1",lock)
        self.assertIn("--require-hashes",builder)
        self.assertIn("--no-deps",builder)

    def test_required_validation_triggers_on_all_main_pull_requests(self):
        text = (REPO_ROOT/".github/workflows/verify-keystonelens.yml").read_text(encoding="utf-8")
        trigger = text.split("\n  pull_request:\n",1)[1].split("\n  workflow_dispatch:",1)[0]
        self.assertIn("branches: [main]",trigger)
        self.assertNotIn("paths:",trigger)
        self.assertNotIn("paths-ignore:",trigger)
        gate = text.split("\n  validate:\n",1)[1]
        self.assertIn("needs: [source, portable-windows]",gate)
        self.assertIn("if: $" + "{{ always() }}",gate)
        self.assertIn('test "$SOURCE_RESULT" = success',gate)
        self.assertIn('test "$PACKAGE_RESULT" = success',gate)

    def test_observation_boundary_audit_keeps_all_original_tokens(self):
        text = (ROOT/"scripts/audit_retained_security.py").read_text(encoding="utf-8")
        self.assertIn("validate_companion_observation_boundary(files)",text)
        for token in ("SendInput","keybd_event","mouse_event","ReadProcessMemory","WriteProcessMemory",
                      "VirtualAllocEx","CreateRemoteThread","SetWindowsHookEx","pyautogui","pynput"):
            self.assertIn(token,text)

    def test_preload_uses_exact_context_and_no_legacy_consumer(self):
        from keystonelens_companion.preload import render_lua_dataset,ACTIVE_SEASON_KEY
        now=time.time()
        record={"full_name":"Applicant-Realm","spec_id":71,"dungeon":"Altar of Fangs",
                "season":ACTIVE_SEASON_KEY,"metric":"DPS","percentile":85.0,"fetched_at":now}
        data=render_lua_dataset("EU",[record],now=now)
        self.assertIn('["Applicant-Realm|71|altaroffangs"]',data)
        self.assertIn("_G.KeystoneLensPreloadV4 = {",data)
        self.assertNotIn("_G.KeystoneLensTooltipCache = {",data)
        self.assertNotIn("_G.KeystoneLensTooltipCacheV2 = {",data)
        bad=dict(record,spec_id=0)
        self.assertNotIn("Applicant-Realm",render_lua_dataset("EU",[bad],now=now))
        tooltip=(REPO_ROOT/"addon/KeystoneLensBridge/Core/Tooltip.lua").read_text(encoding="utf-8")
        self.assertIn("KeystoneLensPreloadV4",tooltip)
        self.assertNotIn("KeystoneLensTooltipCacheV2",tooltip)

    def test_current_board_preserves_error_loading_and_same_spec_rows(self):
        from keystonelens_companion.models import ApplicantView,WCLBracket,WCLResult
        from keystonelens_companion.metrics import applicant_board_rows
        def view(n,pct=None,status="ready"):
            a=Applicant(1,1,1,71,600,0,0,2,n+"-Realm")
            w=None if pct is None else WCLResult(n,"Realm","Altar of Fangs",71,None,time.time(),
                    metric_brackets={"dps":WCLBracket(10,pct,pct,1,pct)},source_season="midnight-s2")
            return ApplicantView(a,Listing(key_level=10,dungeon_name="Altar of Fangs"),"EU",wcl=w,wcl_status=status)
        rows=applicant_board_rows([view("Zed",80),view("Alpha",80),view("Bad",None,"error"),view("Pending",None,"loading")])
        self.assertEqual([row[0] for row in rows],["Alpha-Realm","Zed-Realm","Bad-Realm","Pending-Realm"])
        self.assertEqual(rows[2][1],"WCL fout")
        self.assertTrue(rows[3][1].startswith("Laden"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
