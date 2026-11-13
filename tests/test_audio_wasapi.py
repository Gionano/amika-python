"""Deterministic stream-clock and cleanup contracts; these never open devices."""

import ctypes
from threading import Event, Thread

import pytest

from amika.audio.dmo import WAVEFORMATEX
from amika.audio.wasapi import (
    DrainTracker, RenderSnapshot, WasapiError, WasapiStream, render_segment, validate_pcm,
)
from amika.audio.wasapi_worker import _read_message, _reap


def test_same_stream_clock_and_empty_padding_are_both_required_including_final_pause():
    tracker = DrainTracker(4800, 16000, 32000)
    assert not tracker.observe(3200, 0).drained  # Voice done; 200 ms pause remains.
    assert not tracker.observe(9599, 0).drained  # Floor native clock, never round early.
    assert tracker.observe(9600, 0).drained
    other = DrainTracker(4800, 16000, 32000)
    assert not other.observe(9600, 1).drained  # Clock alone cannot drain queued PCM.
    assert other.observe(9600, 0).drained


@pytest.mark.parametrize("position,padding,accurate", [
    (99, 2, True), (101, 5, True), (101, -1, True), (101, 2, False), (101.5, 2, True),
])
def test_clock_regression_inaccuracy_or_new_queued_frames_fail_closed(position, padding, accurate):
    tracker = DrainTracker(10, 16000, 32000)
    tracker.observe(100, 4)
    with pytest.raises(WasapiError, match="device_clock_failed"):
        tracker.observe(position, padding, accurate=accurate)


@pytest.mark.parametrize("pcm,rate,channels", [
    (b"", 16000, 1), (b"x", 16000, 1), (b"xx", 16000, 2),
    (b"xx", True, 1), (b"xx", 16000, True), (bytearray(2), 16000, 1),
    (bytes(16000 * 2 * 30 + 2), 16000, 1),
])
def test_invalid_or_unbounded_pcm_is_rejected_before_device_activation(pcm, rate, channels):
    with pytest.raises(ValueError):
        validate_pcm(pcm, rate, channels)


class FakeStream:
    def __init__(self, snapshots, *, on_close=lambda: None):
        self.snapshots = iter(snapshots)
        self.on_close = on_close
        self.started = False
        self.closed = False

    def start(self):
        self.started = True

    def snapshot(self):
        return next(self.snapshots)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.closed = True
        self.on_close()


def observation(frames=4800, *, padding=0, drained=True):
    return RenderSnapshot(frames, 4800, frames * 2, 32000, padding, drained)


def test_full_prebuffered_segment_is_closed_before_success_returns():
    stream = FakeStream([observation(0, padding=4800, drained=False), observation()])
    snapshots = []
    result = render_segment(bytes(9600), 16000, 1, Event(), snapshots.append,
                            stream_factory=lambda *_: stream, wait=lambda _: None)
    assert result.drained and stream.closed
    assert stream.started and len(snapshots) == 2


def test_cancel_winning_during_final_native_stop_cannot_acknowledge():
    cancelled = Event()
    stream = FakeStream([observation()], on_close=cancelled.set)
    with pytest.raises(WasapiError, match="cancelled"):
        render_segment(bytes(9600), 16000, 1, cancelled, lambda _: None,
                       stream_factory=lambda *_: stream)
    assert stream.closed


def test_native_stop_failure_overrides_drain_success():
    def failed():
        raise WasapiError("device_failed")

    stream = FakeStream([observation()], on_close=failed)
    with pytest.raises(WasapiError, match="device_failed"):
        render_segment(bytes(9600), 16000, 1, Event(), lambda _: None,
                       stream_factory=lambda *_: stream)
    assert stream.closed


def test_wall_clock_timeout_is_failure_even_when_endpoint_buffer_is_empty():
    stream = FakeStream([observation(100, drained=False)])
    times = iter([0.0, 0.01, 6.0])
    with pytest.raises(WasapiError, match="playback_timeout"):
        render_segment(bytes(9600), 16000, 1, Event(), lambda _: None,
                       stream_factory=lambda *_: stream, now=lambda: next(times),
                       wait=lambda _: None)
    assert stream.closed


def test_pre_cancelled_segment_never_constructs_native_stream():
    cancelled = Event()
    cancelled.set()
    with pytest.raises(WasapiError, match="cancelled"):
        render_segment(bytes(9600), 16000, 1, cancelled, lambda _: None,
                       stream_factory=lambda *_: pytest.fail("Device opened"))


def test_windows_pcm_header_and_com_thread_boundary():
    assert ctypes.sizeof(WAVEFORMATEX) == 18
    stream = object.__new__(WasapiStream)
    stream.thread_id = -1
    stream.closed = False
    with pytest.raises(WasapiError, match="wrong_com_thread"):
        stream._assert_owner()


def test_stalled_owned_process_is_terminated_then_killed_with_bounded_waits():
    class Process:
        alive = True
        waits = []
        terminated = False

        def join(self, timeout):
            self.waits.append(timeout)

        def is_alive(self):
            return self.alive

        def terminate(self):
            self.terminated = True

        def kill(self):
            self.alive = False

    child = Process()
    cancelled = Event()
    assert _reap(child, cancelled)
    assert cancelled.is_set() and child.terminated
    assert sum(child.waits) <= 1.1


def test_worker_close_only_joins_after_gui_loop_with_bounded_timeout():
    from amika.audio.wasapi_worker import WasapiWorker

    worker = object.__new__(WasapiWorker)
    worker.cancelled = Event()
    worker.stopped = True
    worker.thread = Thread(target=lambda: worker.cancelled.wait(1))
    worker.thread.start()
    assert worker.close(timeout=1)


def test_windows_pipe_shutdown_is_eof_even_when_poll_raises():
    class ClosedPipe:
        def poll(self, _):
            raise BrokenPipeError(32, "The pipe has been ended")

    assert _read_message(ClosedPipe()) == ("eof", None)


def test_unreaped_child_is_not_reported_stopped_just_because_controller_exited():
    from amika.audio.wasapi_worker import WasapiWorker

    class LiveChild:
        def join(self, timeout):
            pass

        def is_alive(self):
            return True

        def terminate(self):
            pass

        def kill(self):
            pass

    worker = object.__new__(WasapiWorker)
    worker.cancelled = Event()
    worker.stopped = False
    worker._process = LiveChild()
    worker._native_cancelled = Event()
    worker.thread = Thread(target=lambda: None)
    worker.thread.start()
    worker.thread.join()
    assert not worker.close(timeout=0.01)
    assert not worker.stopped
