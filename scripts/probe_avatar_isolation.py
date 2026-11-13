"""Explicit source probe: a bad native texture candidate must retain the active avatar."""

import argparse
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import struct
import sys
import time
import uuid
import zlib

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from amika.avatar.model import validate_model
from amika.avatar.physics import _pin_cache, _pin_directory
from amika.ui.avatar_loader import AvatarSession


REPOSITORY = Path(__file__).resolve().parents[1]


def _ignored_path(path):
    value = Path(path).resolve()
    if not value.is_relative_to(REPOSITORY / ".local"):
        raise ValueError("Probe writes require an ignored repository directory.")
    return value


def _bad_texture():
    def chunk(kind, data):
        return (struct.pack("!I", len(data)) + kind + data
                + struct.pack("!I", zlib.crc32(kind + data)))

    # The admitted 8x8 RGBA header and CRCs are valid. Texture decoding must
    # reject the synthetic IDAT body inside the owned renderer process.
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack("!IIBBBBB", 8, 8, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", b"synthetic-invalid-compressed-texture")
            + chunk(b"IEND", b""))


def _make_fixture(source, root):
    descriptor = validate_model(source)
    moc = descriptor.references[0]
    payload = moc.read_bytes()
    if not 4 <= len(payload) <= 128 * 1024 * 1024 or payload[:4] != b"MOC3":
        raise ValueError("The selected fixture requires a bounded valid MOC3 signature.")
    directory = root / ("bad-texture-" + uuid.uuid4().hex)
    directory.mkdir(parents=True, exist_ok=False)
    path = directory / "fixture.model3.json"
    files = (directory / "fixture.moc3", directory / "invalid.png", path)
    try:
        with files[0].open("xb") as stream:
            stream.write(payload)
        with files[1].open("xb") as stream:
            stream.write(_bad_texture())
        with path.open("x", encoding="utf-8") as stream:
            json.dump({"Version": 3, "FileReferences": {
                "Moc": files[0].name, "Textures": [files[1].name]}}, stream)
    except BaseException:
        _remove_fixture(directory, files)
        raise
    return path, files, moc, hashlib.sha256(payload).hexdigest()


def _remove_fixture(directory, files):
    if directory.parent != REPOSITORY / ".local" / "native-audit" / "isolation-fixtures":
        return False
    try:
        if directory.resolve() != directory:
            return False
        with _pin_cache(directory.parent):
            with _pin_directory(directory):
                for path in files:
                    if path.parent != directory:
                        return False
                    path.unlink(missing_ok=True)
            directory.rmdir()
        return True
    except OSError:
        return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--report", type=Path,
        default=REPOSITORY / ".local/native-audit/isolation-source.json")
    parser.add_argument("--data-dir", type=Path,
        default=REPOSITORY / ".local/native-audit/isolation-data")
    args = parser.parse_args()
    report_path, data_dir = _ignored_path(args.report), _ignored_path(args.data_dir)
    fixture_root = _ignored_path(REPOSITORY / ".local/native-audit/isolation-fixtures")
    path, files, source_moc, source_hash = _make_fixture(args.model, fixture_root)
    app = QApplication(sys.argv[:1])
    app.setQuitOnLastWindowClosed(False)
    session = AvatarSession(data_dir / "cache/avatar-prepared", prototype_motion=True)
    result = {"scope": "source_native_candidate_failure", "parent_pid": os.getpid(),
        "synthetic_bad_texture": True, "texture_header_and_crcs_valid": True,
        "texture_compressed_body_valid": False, "candidate_renderer_started": False,
        "candidate_snapshot_prepared": False, "bad_candidate_activated": False,
        "parent_timer_ticks": 0, "full_animation_parity": False}
    state = {"finished": False, "old": None, "candidate": None, "testing": False,
             "failure_at": None, "generation": None}

    def finish(code=None):
        if state["finished"]:
            return
        state["finished"] = True
        if code:
            result["probe_error_code"] = code
        session.close()
        app.quit()

    def start_bad():
        if state["finished"] or state["old"] is None:
            return
        old = state["old"]
        result["old_frames_before"] = old.report()["frames"]
        result["old_renderer_visible_before"] = old.isVisible()
        state["testing"] = True
        state["generation"] = session.load(path)

    def ready(generation):
        if state["finished"]:
            return
        if state["testing"]:
            result["bad_candidate_activated"] = True
            finish("bad_texture_was_activated")
            return
        state["old"] = session.window
        result["old_renderer_isolated"] = state["old"].report().get("isolated_renderer", False)
        result["old_initial_frames"] = state["old"].report()["frames"]
        QTimer.singleShot(500, start_bad)

    def prepared(generation, lease):
        if state["testing"]:
            result["candidate_snapshot_prepared"] = bool(getattr(lease, "manifest_json", ""))
            if session._candidate is not None:
                state["candidate"] = session._candidate
                result["candidate_renderer_started"] = True

    def failed(generation, code):
        if state["finished"]:
            return
        if not state["testing"]:
            finish(code)
            return
        if generation != state["generation"]:
            return
        result["candidate_failure_code"] = code
        result["old_renderer_retained_at_failure"] = session.window is state["old"]
        result["old_frames_at_failure"] = state["old"].report()["frames"]
        state["failure_at"] = time.monotonic()

    def tick():
        if state["finished"]:
            return
        result["parent_timer_ticks"] += 1
        if state["testing"] and session._candidate is not None:
            state["candidate"] = session._candidate
            result["candidate_renderer_started"] = True
        if state["failure_at"] is None or time.monotonic() - state["failure_at"] < 1.0:
            return
        old, candidate = state["old"], state["candidate"]
        result["old_renderer_retained_after_failure"] = session.window is old
        result["old_renderer_visible_after_failure"] = old.isVisible()
        result["old_renderer_stopped_after_failure"] = old.process.stopped
        result["old_frames_after"] = old.report()["frames"]
        result["candidate_renderer_stopped"] = candidate is not None and candidate.process.stopped
        if candidate is None or candidate.process.stopped:
            finish()
        elif time.monotonic() - state["failure_at"] > 5:
            finish("candidate_cleanup_timeout")

    session.ready.connect(ready)
    session.failed.connect(failed)
    session.loader.prepared.connect(prepared)
    timer = QTimer()
    timer.setInterval(50)
    timer.timeout.connect(tick)
    timer.start()
    QTimer.singleShot(90000, lambda: finish("probe_timeout"))
    try:
        session.load(args.model)
        app.exec()
    except Exception as error:
        result["probe_error_type"] = type(error).__name__
    finally:
        timer.stop()
        session.close()
        result["owned_avatar_workers_stopped"] = session.shutdown(timeout=5.0)
        old = state["old"]
        if old is not None:
            result["old_final_shutdown"] = dict(old.shutdown_flags)
            result["old_renderer_stopped_at_shutdown"] = old.process.stopped
        candidate = state["candidate"]
        if candidate is not None:
            result["candidate_final_shutdown"] = dict(candidate.shutdown_flags)
            result["candidate_renderer_stopped_at_shutdown"] = candidate.process.stopped
        result["source_moc_unchanged"] = hashlib.sha256(source_moc.read_bytes()).hexdigest() == source_hash
        result["fixture_cleanup_succeeded"] = _remove_fixture(path.parent, files)
        cache = data_dir / "cache/avatar-prepared"
        result["remaining_owned_snapshot_directories"] = (
            sum(child.is_dir() for child in cache.iterdir()) if cache.exists() else 0)
    result["parent_survived"] = True
    result["containment_verified"] = (result["candidate_renderer_started"]
        and result["candidate_snapshot_prepared"] and not result["bad_candidate_activated"]
        and bool(result.get("candidate_failure_code"))
        and result.get("old_renderer_retained_at_failure", False)
        and result.get("old_renderer_retained_after_failure", False)
        and result.get("old_renderer_visible_after_failure", False)
        and not result.get("old_renderer_stopped_after_failure", True)
        and result.get("old_frames_after", 0) > result.get("old_frames_before", 0)
        and result.get("candidate_renderer_stopped", False)
        and result["owned_avatar_workers_stopped"] and result["source_moc_unchanged"]
        and result["fixture_cleanup_succeeded"] and result["remaining_owned_snapshot_directories"] == 0
        and not result.get("probe_error_code") and not result.get("probe_error_type"))
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2))
    return 0 if result["containment_verified"] else 1


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
