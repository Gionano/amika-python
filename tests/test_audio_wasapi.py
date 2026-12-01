"""Deterministic stream-clock and cleanup contracts; these never open devices."""

import ctypes
import multiprocessing as mp
from threading import Event, Thread

import pytest

from amika.audio.dmo import WAVEFORMATEX
from amika.audio.progressive_pcm import ProgressivePcmFeed
from amika.audio.wasapi import (
    DrainTracker, ProgressiveRenderSnapshot, RenderSnapshot, WasapiError, WasapiStream,
    render_progressive, render_segment, validate_pcm,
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


class RefillStream:
    frequency = 16000
    buffer_frames = 4000

    def __init__(self, readings, *, padding=0, on_close=lambda: None):
        self.readings = iter(readings)
        self.post_write_padding = padding
        self.on_close = on_close
        self.writes = []
        self.starts = self.resets = 0
        self.closed = False

    def create(self, pcm, rate, channels, *, buffer_frames):
        assert (rate, channels, buffer_frames) == (8000, 1, 4000)
        self.write(pcm)
        return self

    def start(self):
        self.starts += 1

    def observe(self):
        position, padding = next(self.readings)
        return position, padding, True

    def padding(self):
        return self.post_write_padding

    def write(self, pcm):
        self.writes.append(pcm)

    def reset_drained(self):
        self.resets += 1

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.closed = True
        self.on_close()


def test_progressive_starts_before_seal_and_reuses_device_after_proven_starvation():
    feed = ProgressivePcmFeed(8000)
    first, second, last = b"A\x00" * 960, b"B\x00" * 640, b"C\x00" * 320
    feed.append(first[:-2])
    stream = RefillStream([(0, 1120), (1280, 480), (3520, 0), (0, 480), (959, 0), (960, 0)],
                          padding=1120)
    snapshots = []

    def publish(snapshot):
        snapshots.append(snapshot)
        if len(snapshots) == 1:
            assert not feed.sealed and stream.starts == 1
            feed.append(second)

    def wait(_):
        if not stream.starts:
            assert not stream.writes
            feed.append(first[-2:])
        elif stream.resets and not feed.sealed:
            feed.append(last)
            feed.seal()

    result = render_progressive(feed, 160, 160, Event(), publish, stream_factory=stream.create, wait=wait)
    assert stream.closed and (stream.starts, stream.resets) == (2, 1)
    assert stream.writes == [bytes(320) + first, second, last + bytes(320)]
    assert [(snap.frames, snap.epoch_start) for snap in snapshots] == [
        (0, 0), (640, 0), (1760, 0), (1760, 1760), (2239, 1760), (2240, 1760),
    ]
    assert all(not snap.drained for snap in snapshots[:-1])
    assert result == ProgressiveRenderSnapshot(2240, 2240, 1760, 960, 16000, 0, True)


def test_progressive_rejects_refill_when_a_stall_hides_queue_continuity():
    feed = ProgressivePcmFeed(8000)
    feed.append(bytes(1920))
    stream = RefillStream([(0, 960)], padding=640)

    def open_device(*args, **kwargs):
        feed.append(bytes(1280))
        return stream.create(*args, **kwargs)

    with pytest.raises(WasapiError, match="device_clock_failed"):
        render_progressive(feed, 0, 0, Event(), lambda _: None, stream_factory=open_device)
    assert stream.closed and len(stream.writes) == 2


def test_progressive_mute_winning_during_stop_defeats_ack_even_for_short_feed():
    feed = ProgressivePcmFeed(8000)
    feed.append(bytes(20))
    feed.seal()
    stream = RefillStream([(20, 0)], on_close=feed.cancel)
    with pytest.raises(WasapiError, match="cancelled"):
        render_progressive(feed, 0, 0, Event(), lambda _: None, stream_factory=stream.create)
    assert stream.closed and (stream.starts, stream.resets) == (1, 0)


@pytest.mark.parametrize("chunks", [(b"x",), (b"",), (bytes(8000 * 292 // 10 * 2 + 2),)])
def test_feed_rejects_unaligned_empty_or_over_budget_pcm(chunks):
    feed = ProgressivePcmFeed(8000)
    with pytest.raises(ValueError):
        for chunk in chunks:
            feed.append(chunk)
    assert feed.voice_frames == 0


def test_feed_levels_use_consumed_prefix_and_compaction_keeps_exact_pcm():
    feed = ProgressivePcmFeed(8000)
    quiet, voiced = bytes(320), b"\x00\x40" * 160
    feed.append(quiet)
    feed.append(voiced)
    assert feed.playback_level(160) == 0
    assert feed.playback_level(320) == 1
    with pytest.raises(ValueError):
        feed.complete_pcm()
    feed.seal()
    feed.compact()
    assert feed.complete_pcm() == quiet + voiced
    with pytest.raises(ValueError):
        feed.append(voiced)
    feed.cancel()
    feed.compact()
    assert feed.playback_level(320) == 0
    with pytest.raises(ValueError):
        feed.complete_pcm()


def _observe_spawned_feed(feed, sender, grown):
    with sender:
        sender.send((feed.state(), feed._read_frames(0, 1)))
        if grown.wait(4):
            sender.send((feed.state(), feed.complete_pcm()))


def test_spawned_child_sees_only_published_shared_pcm_and_later_seal():
    context = mp.get_context("spawn")
    grown = context.Event()
    feed = ProgressivePcmFeed(8000)
    feed.append(b"\x01\x02")
    receiver, sender = context.Pipe(duplex=False)
    child = context.Process(target=_observe_spawned_feed, args=(feed, sender, grown))
    child.start()
    sender.close()
    try:
        assert receiver.poll(6)
        assert receiver.recv() == ((1, False, False), b"\x01\x02")
        feed.append(b"\x03\x04")
        feed.seal()
        grown.set()
        assert receiver.poll(6)
        assert receiver.recv() == ((2, True, False), b"\x01\x02\x03\x04")
        child.join(timeout=2)
        assert child.exitcode == 0
    finally:
        assert _reap(child, grown)
        receiver.close()
        child.close()
