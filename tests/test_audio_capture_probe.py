"""Explicit capture admission and cleanup fixtures; no real devices or speech."""

import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import threading
from types import SimpleNamespace
import wave

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from amika.audio import capture_probe


def wav(path, pcm=b"\x01\x00" * 160, *, rate=16000, channels=1, width=2):
    with wave.open(str(path), "wb") as stream:
        stream.setnchannels(channels)
        stream.setsampwidth(width)
        stream.setframerate(rate)
        stream.writeframes(pcm)


@pytest.fixture
def inputs(tmp_path):
    playback = tmp_path / "explicit-fixture.wav"
    wav(playback)
    root = tmp_path / "data"
    output = root / "capture.wav"
    return playback, output, root


@pytest.fixture(autouse=True)
def pending_cleanup():
    assert capture_probe.retry_capture_cleanup(timeout=0)
    yield
    worker = capture_probe._pending_worker
    if worker is not None:
        worker.cleanup = True
    assert capture_probe.retry_capture_cleanup(timeout=1)


class Player(QObject):
    finished = Signal(object)

    def __init__(self, *, start_failure=False, close_failure=False):
        super().__init__()
        self.start_failure, self.close_failure = start_failure, close_failure
        self.sink = self.buffer = None
        self.played = None
        self.cancelled = False

    def play(self, pcm, rate, channels):
        self.played = (pcm, rate, channels)
        if self.start_failure:
            self.finished.emit(SimpleNamespace(played=False, reason="device_failed"))

    def cancel(self, reason):
        self.cancelled = True
        if self.close_failure:
            self.sink = object()
        self.finished.emit(SimpleNamespace(played=False, reason=reason))


class Worker:
    def __init__(self, seconds, *, result=(True, b"\x02\x00" * 160), cleanup=True,
                 closes=None):
        self.seconds, self.result, self.cleanup = seconds, result, cleanup
        self.closed = self.cancelled = False
        self.stopped = result is not None
        self.closes = closes

    def poll(self):
        return self.result is not None

    def cancel(self):
        self.cancelled = True

    def close(self, timeout):
        self.closed = True
        self.stopped = self.cleanup
        if self.closes is not None:
            self.closes()
        return self.cleanup


def run(inputs, worker=None, player=None, **settings):
    app = QApplication.instance() or QApplication([])
    worker = worker or Worker(1)
    player = player or Player()
    report = capture_probe.physical_capture_probe(
        inputs[0], inputs[1], 1, data_root=inputs[2],
        worker_factory=lambda seconds: worker, player_factory=lambda: player, **settings)
    assert app is not None
    return report, worker, player


def test_preparation_reads_only_explicit_fixture_and_creates_no_storage(inputs, monkeypatch):
    monkeypatch.setattr(capture_probe, "CaptureWorker", lambda *_: pytest.fail("unexpected capture"))
    monkeypatch.setattr(capture_probe, "_publish_wav", lambda *_: pytest.fail("unexpected recording"))
    report = capture_probe.prepare_capture_probe(inputs[0], inputs[1], 10, data_root=inputs[2])
    assert report["prepared"] and report["reason"] == "prepared"
    assert not inputs[2].exists() and not inputs[1].exists()
    assert not report["capture_started"] and not report["playback_started"]
    assert not report["gate_passed"] and not report["physical_aec_passed"]
    assert report["plan"]["fixture_frames"] == 160
    assert report["plan"]["capture_seconds"] == 10
    assert not report["plan"]["speech_content_reviewed"]


@pytest.mark.parametrize("problem,reason", [
    ("missing", "fixture_missing"), ("silence", "invalid_fixture"),
    ("empty", "fixture_limit"), ("bad_width", "invalid_fixture"),
    ("truncated", "invalid_fixture"), ("duration", "invalid_duration"),
    ("parent", "unsafe_output"), ("suffix", "unsafe_output"),
    ("exists", "output_exists"),
])
def test_bad_admission_cannot_create_output_or_touch_devices(inputs, problem, reason):
    playback, output, root = inputs
    seconds = 10
    if problem == "missing":
        playback.unlink()
    elif problem == "silence":
        wav(playback, bytes(320))
    elif problem == "empty":
        wav(playback, b"")
    elif problem == "bad_width":
        wav(playback, b"\x01" * 160, width=1)
    elif problem == "truncated":
        playback.write_bytes(playback.read_bytes()[:-1])
    elif problem == "duration":
        seconds = float("nan")
    elif problem == "parent":
        output = root / ".." / "outside.wav"
    elif problem == "suffix":
        output = root / "capture.txt"
    else:
        root.mkdir()
        output.write_bytes(b"unrelated existing output")
    report = capture_probe.physical_capture_probe(
        playback, output, seconds, data_root=root,
        worker_factory=lambda *_: pytest.fail("unexpected capture"),
        player_factory=lambda: pytest.fail("unexpected playback"))
    assert not report["prepared"] and report["reason"] == reason
    assert not report["capture_started"] and not report["playback_started"]
    if problem == "exists":
        assert output.read_bytes() == b"unrelated existing output"
    else:
        assert not output.exists()


def test_declared_large_pcm_is_rejected_before_reading_its_payload(inputs):
    contents = bytearray(inputs[0].read_bytes())
    contents[40:44] = struct.pack("<I", capture_probe.MAX_FIXTURE_BYTES + 2)
    inputs[0].write_bytes(contents)
    report = capture_probe.prepare_capture_probe(*inputs[:2], data_root=inputs[2])
    assert report["reason"] == "fixture_limit" and not report["prepared"]


@pytest.mark.skipif(os.name != "nt", reason="Identity-pinned Windows output publication")
def test_fixture_recording_requires_worker_cleanup_and_never_claims_aec(inputs):
    report, worker, player = run(inputs)
    assert report["output_saved"] and report["reason"] == "recorded"
    assert report["capture_started"] and report["owned_worker_stopped"]
    assert worker.closed and player.cancelled
    assert not report["gate_passed"] and not report["physical_aec_passed"]
    assert report["recording"]["frames"] == 160
    with wave.open(str(inputs[1]), "rb") as recording:
        assert recording.getframerate() == 16000 and recording.getnchannels() == 1
        assert recording.readframes(160) == worker.result[1]
    assert list(inputs[2].iterdir()) == [inputs[1]]


def test_failed_startup_output_does_not_launch_capture(inputs):
    player = Player(start_failure=True)
    report, worker, _ = run(inputs, player=player)
    assert report["reason"] == "playback_failed" and not worker.closed
    assert not report["capture_started"] and not inputs[1].exists()


def test_stalled_capture_times_out_then_reaps_without_writing_output(inputs):
    worker = Worker(1, result=None)
    report, _, player = run(inputs, worker, timeout_ms=100)
    assert report["reason"] == "capture_timeout" and not inputs[1].exists()
    assert worker.cancelled and worker.closed and report["owned_worker_stopped"]
    assert player.cancelled


def test_failed_capture_close_retains_owned_worker_and_blocks_replacement(inputs):
    worker = Worker(1, cleanup=False)
    report, _, _ = run(inputs, worker)
    assert report["reason"] == "capture_cleanup_failed" and not report["owned_worker_stopped"]
    assert not inputs[1].exists() and capture_probe._pending_worker is worker
    blocked = capture_probe.physical_capture_probe(
        *inputs[:2], data_root=inputs[2], worker_factory=lambda *_: pytest.fail("replacement"))
    assert blocked["reason"] == "capture_cleanup_failed"
    worker.cleanup = True
    assert capture_probe.retry_capture_cleanup(timeout=1)
    assert capture_probe._pending_worker is None


def test_playback_cleanup_failure_cannot_publish_recorded_data(inputs):
    report, worker, _ = run(inputs, player=Player(close_failure=True))
    assert report["reason"] == "playback_cleanup_failed" and worker.closed
    assert not inputs[1].exists()


@pytest.mark.parametrize("result", [
    (False, "capture_failed"), (False, "capture_private secret"), (True, b""),
    (True, b"x"), (True, bytes(32002)), [True, bytes(320)], None,
])
def test_failed_or_invalid_result_cannot_write_or_leak_worker_diagnostics(inputs, result):
    if result is None:
        worker = Worker(1, result=(False, "capture_failed"))
        worker.result = [True, bytes(320)]
    else:
        worker = Worker(1, result=result)
    report, _, _ = run(inputs, worker)
    assert not inputs[1].exists() and not report["output_saved"]
    assert "private" not in json.dumps(report)


def test_cancellation_after_capture_cleanup_fences_final_publication(inputs):
    cancelled = threading.Event()
    worker = Worker(1, closes=cancelled.set)
    report, _, _ = run(inputs, worker, cancelled=cancelled)
    assert report["reason"] == "capture_cancelled" and not inputs[1].exists()


def test_preexisting_cancellation_never_opens_devices(inputs):
    cancelled = threading.Event()
    cancelled.set()
    report = capture_probe.physical_capture_probe(
        *inputs[:2], data_root=inputs[2], cancelled=cancelled,
        worker_factory=lambda *_: pytest.fail("unexpected worker"),
        player_factory=lambda: pytest.fail("unexpected playback"))
    assert report["reason"] == "capture_cancelled" and not inputs[1].exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows exclusive output publication")
def test_publication_preserves_an_existing_destination_without_touching_it(inputs):
    root, output = inputs[2], inputs[1]
    root.mkdir()
    output.write_bytes(b"keep unrelated destination")
    with capture_probe._output_parent(root, output):
        with pytest.raises(capture_probe.ProbeError):
            capture_probe._publish_wav(output, b"\x01\x00" * 80)
    assert output.read_bytes() == b"keep unrelated destination"
    assert list(root.iterdir()) == [output]


@pytest.mark.skipif(os.name != "nt", reason="Windows exclusive output handles")
def test_output_bytes_cannot_be_read_before_complete_publication(inputs, monkeypatch):
    from amika.avatar import recovery
    native = recovery._api()
    observations = []

    class Api:
        def __getattr__(self, name):
            return getattr(native, name)

        def WriteFile(self, *args):
            with pytest.raises(PermissionError):
                inputs[1].read_bytes()
            observations.append("blocked")
            return native.WriteFile(*args)

    monkeypatch.setattr(recovery, "_api", lambda: Api())
    report, _, _ = run(inputs)
    assert observations == ["blocked"] and report["output_saved"]
    assert inputs[1].read_bytes().startswith(b"RIFF")


@pytest.mark.skipif(os.name != "nt", reason="Windows handle-based cleanup")
def test_partial_write_failure_removes_only_the_exclusive_owned_output(inputs, monkeypatch):
    from amika.avatar import recovery
    native = recovery._api()

    class Api:
        def __getattr__(self, name):
            return getattr(native, name)

        def WriteFile(self, handle, buffer, length, written, overlapped):
            assert native.WriteFile(handle, buffer, 20, written, overlapped)
            return False

    monkeypatch.setattr(recovery, "_api", lambda: Api())
    report, _, _ = run(inputs)
    assert not report["output_saved"] and report["reason"] == "output_storage"
    assert not inputs[1].exists() and list(inputs[2].iterdir()) == []


@pytest.mark.skipif(os.name != "nt", reason="Windows retained output handles")
def test_failed_output_handle_close_is_retained_for_explicit_cleanup_retry(inputs, monkeypatch):
    from amika.avatar import recovery
    native = recovery._api()

    class Api:
        def __init__(self):
            self.closes = 0

        def __getattr__(self, name):
            return getattr(native, name)

        def CloseHandle(self, handle):
            self.closes += 1
            return False if self.closes == 1 else native.CloseHandle(handle)

    api = Api()
    monkeypatch.setattr(recovery, "_api", lambda: api)
    report, _, _ = run(inputs)
    assert report["reason"] == "output_cleanup_failed" and not report["output_saved"]
    assert capture_probe._pending_output is not None
    with pytest.raises(PermissionError):
        inputs[1].read_bytes()
    assert capture_probe.retry_capture_cleanup(timeout=1)
    assert capture_probe._pending_output is None and not inputs[1].exists()


def test_source_cli_requires_explicit_speech_fixture_and_never_generates_a_tone(tmp_path):
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "scripts/probe_audio.py", "--capture-seconds", "1",
         "--output", str(tmp_path / "capture.wav"), "--data-dir", str(tmp_path / "data")],
        cwd=root, capture_output=True, text=True, timeout=10)
    assert result.returncode == 2 and "no fallback tone" in result.stderr
    assert not (tmp_path / "capture.wav").exists()


def test_source_preparation_cli_matches_shared_admission_without_device_work(inputs):
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "scripts/probe_audio.py", "--prepare-capture", "--capture-seconds", "1",
         "--playback", str(inputs[0]), "--output", str(inputs[1]), "--data-dir", str(inputs[2])],
        cwd=root, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0
    report = json.loads(result.stdout)
    assert report["prepared"] and not report["capture_started"] and not report["playback_started"]
    assert not inputs[2].exists()


def test_frozen_preparation_uses_verified_bundle_root_and_rejects_installed_layout(inputs, monkeypatch):
    repository = capture_probe.REPOSITORY
    executable = repository / "dist/Amika/Amika.exe"
    if not executable.exists():
        pytest.skip("Directory prototype has not been built")
    monkeypatch.setattr(capture_probe.sys, "frozen", True, raising=False)
    monkeypatch.setattr(capture_probe.sys, "executable", str(executable))
    report = capture_probe.prepare_capture_probe(*inputs[:2], data_root=inputs[2])
    assert report["prepared"]
    monkeypatch.setattr(capture_probe.sys, "executable", str(repository / "installed/Amika.exe"))
    rejected = capture_probe.prepare_capture_probe(*inputs[:2], data_root=inputs[2])
    assert rejected["reason"] == "unsupported_probe_layout" and not rejected["prepared"]
