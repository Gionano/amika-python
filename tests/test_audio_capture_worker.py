"""Owned capture transport fixtures; none constructs microphone/device objects."""

import base64
import json
import os
import socket
import struct
import threading
import time
from types import SimpleNamespace

import pytest

from amika.audio import capture_worker as implementation
from amika.core.process_lifetime import ProcessLifetimeError


def _success(channel, seconds):
    implementation._send_frame(channel, implementation._encode(True, b"\x01\x00" * 80),
                               deadline=time.monotonic() + 2)
    channel.close()


def _partial_reply(channel, seconds):
    channel.sendall(struct.pack("!I", 100) + b"partial")
    while True:
        time.sleep(0.1)


def _oversize_header(channel, seconds):
    channel.sendall(struct.pack("!I", implementation.MAX_FRAME_BYTES + 1))
    channel.close()


def _crash(channel, seconds):
    os._exit(17)


def _success_then_stall(channel, seconds):
    _success(channel, seconds)
    while True:
        time.sleep(0.1)


def _wait(predicate, seconds=3):
    deadline = time.monotonic() + seconds
    while not predicate():
        assert time.monotonic() < deadline
        time.sleep(0.01)


def test_real_success_requires_child_exit_and_closed_process_socket_handles():
    worker = implementation.CaptureWorker(1, worker_target=_success)
    try:
        assert worker.wait(3) and worker.stopped
        assert worker.result == (True, b"\x01\x00" * 80)
        assert worker._process is None and worker._channels == []
        assert worker.poll() and worker.poll()
        assert worker.close(timeout=1) and worker.result[0]
    finally:
        assert worker.close(timeout=2)


@pytest.mark.parametrize("target,code", [
    (_partial_reply, "capture_timeout"), (_success_then_stall, "capture_timeout"),
    (_crash, "capture_worker_crash"), (_oversize_header, "capture_protocol"),
])
def test_real_partial_crashed_or_unexited_child_never_publishes_pcm(target, code):
    # Crash/protocol assertions need room for Windows spawn and owned cleanup.
    # Only the deliberately stalled children require the short timeout.
    timeout = 1 if code == "capture_timeout" else 6
    worker = implementation.CaptureWorker(1, timeout=timeout, worker_target=target)
    try:
        assert worker.wait(timeout + 2) and worker.stopped
        assert worker.result == (False, code)
        assert worker._process is None and not worker._channels
    finally:
        assert worker.close(timeout=2)


def test_poll_is_nonblocking_and_cancellation_fences_partial_ipc():
    worker = implementation.CaptureWorker(1, worker_target=_partial_reply)
    try:
        _wait(lambda: worker._process is not None and worker._process.pid is not None)
        started = time.monotonic()
        for _ in range(1000):
            assert not worker.poll()
        assert time.monotonic() - started < 0.2
        worker.cancel()
        assert worker.wait(3) and worker.stopped
        assert worker.result == (False, "capture_cancelled")
    finally:
        assert worker.close(timeout=2)


def test_late_explicit_cancellation_invalidates_completed_pcm():
    worker = implementation.CaptureWorker(1, worker_target=_success)
    try:
        assert worker.wait(3) and worker.result[0]
        worker.cancel()
        assert worker.result == (False, "capture_cancelled")
    finally:
        assert worker.close(timeout=2)


def test_ownership_failure_prevents_socket_allocation_and_child_launch(monkeypatch):
    def fail():
        raise ProcessLifetimeError("job_assign")

    monkeypatch.setattr(implementation, "ensure_process_lifetime", fail)
    monkeypatch.setattr(implementation.socket, "socketpair", lambda: pytest.fail("unexpected sockets"))
    worker = implementation.CaptureWorker(1)
    assert worker.wait(1) and worker.result == (False, "ownership_failed") and worker.stopped
    assert worker.close(timeout=1)


def test_start_failure_closes_unstarted_process_and_both_socket_handles(monkeypatch):
    children = []

    class Process:
        pid = None

        def __init__(self, **kwargs):
            self.closed = False
            children.append(self)

        def start(self):
            raise OSError("private startup diagnostic")

        def close(self):
            self.closed = True

    monkeypatch.setattr(implementation.mp, "get_context", lambda _: SimpleNamespace(Process=Process))
    worker = implementation.CaptureWorker(1)
    assert worker.wait(1) and worker.result == (False, "capture_start_failed") and worker.stopped
    assert children[0].closed and worker._channels == [] and worker.close(timeout=1)


def test_surviving_owned_child_remains_available_for_explicit_cleanup_retry(monkeypatch):
    original = implementation._reap
    monkeypatch.setattr(implementation, "_reap", lambda process, timeout: (False, None))
    worker = implementation.CaptureWorker(1, timeout=1, worker_target=_success_then_stall)
    try:
        assert worker.wait(3) and not worker.stopped
        assert worker.result == (False, "capture_cleanup_failed")
        retained = worker._process
        assert retained is not None and retained.is_alive()
        monkeypatch.setattr(implementation, "_reap", original)
        assert worker.close(timeout=2) and worker.stopped
        assert worker._process is None and worker.result[0] is False
    finally:
        monkeypatch.setattr(implementation, "_reap", original)
        assert worker.close(timeout=2)


@pytest.mark.parametrize("seconds", [True, None, "1", 0, 31, float("nan"), float("inf")])
def test_invalid_duration_cannot_launch_capture(seconds):
    with pytest.raises(ValueError):
        implementation.CaptureWorker(seconds)


@pytest.mark.parametrize("data", [
    {"version": True, "ok": True, "pcm": "AQAA"},
    {"version": 1, "ok": 1, "pcm": "AQA="},
    {"version": 1, "ok": True, "pcm": ""},
    {"version": 1, "ok": True, "pcm": "not base64"},
    {"version": 1, "ok": True, "pcm": base64.b64encode(b"x").decode()},
    {"version": 1, "ok": True, "pcm": base64.b64encode(bytes(32002)).decode()},
    {"version": 1, "ok": False, "code": "capture_private diagnostic"},
    {"version": 1, "ok": False, "code": "capture_failed", "extra": 1},
])
def test_untrusted_payloads_cannot_escape_bounds_or_fixed_failure_codes(data):
    with pytest.raises(implementation.CaptureError):
        implementation._decode(json.dumps(data).encode(), 1)


def test_native_cleanup_failure_sends_only_a_fixed_code(monkeypatch):
    from amika.audio import dmo

    class Dmo:
        def __enter__(self):
            return self

        def capture_pcm(self, seconds):
            return b"\x01\x00" * 10

        def __exit__(self, *unused):
            raise RuntimeError("private device cleanup diagnostic")

    monkeypatch.setattr(dmo, "VoiceCaptureDmo", Dmo)
    receiver, sender = socket.socketpair()
    thread = threading.Thread(target=implementation._capture, args=(sender, 1))
    thread.start()
    try:
        raw = implementation._receive_frame(receiver, threading.Event(), time.monotonic() + 1)
        assert implementation._decode(raw, 1) == (False, "capture_failed")
        assert b"private" not in raw
    finally:
        receiver.close()
        thread.join(timeout=1)
        assert not thread.is_alive()
