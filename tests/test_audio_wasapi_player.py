"""Qt ownership fixtures: no native process or audio device is started."""

import os

import pytest
from PySide6.QtWidgets import QApplication

from amika.audio.wasapi import RenderSnapshot
from amika.audio.wasapi_player import WasapiPcmPlayer
from amika.audio.wasapi_worker import PlaybackOutcome

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class Worker:
    def __init__(self, pcm, rate, channels):
        self.pcm, self.rate, self.channels = pcm, rate, channels
        self.latest = None
        self.result = None
        self.cancelled = False
        self.stopped = False

    def cancel(self):
        self.cancelled = True

    def close(self, timeout=2):
        self.cancelled = True
        self.result = PlaybackOutcome(False, "cancelled")
        self.stopped = True
        return True

    def drain(self, *, cleanup_complete=True):
        frames = len(self.pcm) // (self.channels * 2)
        self.latest = RenderSnapshot(frames, frames, frames * 2, self.rate * 2, 0, True)
        if cleanup_complete:
            self.result = PlaybackOutcome(True, "played", self.latest)
            self.stopped = True


@pytest.fixture
def player():
    app = QApplication.instance() or QApplication([])
    result = WasapiPcmPlayer(worker_factory=Worker)
    yield result
    result.close()
    assert app is not None


def test_actual_pause_pcm_precedes_start_and_ack_waits_for_worker_cleanup(player):
    results = []
    player.finished.connect(results.append)
    token = player.play(b"\x01\x02" * 1600, 16000, pause_after_ms=200)
    worker = player.worker
    assert worker.pcm == b"\x01\x02" * 1600 + bytes(6400)
    worker.drain(cleanup_complete=False)
    player._poll()
    assert not results  # Position/drain alone cannot acknowledge before cleanup.
    worker.drain()
    player._poll()
    assert len(results) == 1 and results[0].played
    assert results[0].identity == token
    assert player.last_evidence["padding_frames"] == 0


def test_mute_fences_late_native_success_and_never_reuses_old_worker(player):
    results = []
    player.finished.connect(results.append)
    token = player.play(bytes(3200), 16000)
    old = player.worker
    player.cancel("muted", muted=True)
    old.drain()
    player._poll()
    assert old.cancelled
    assert len(results) == 1 and not results[0].played
    assert results[0].identity == token
    newer = player.play(bytes(3200), 16000)
    assert newer.mute_revision > token.mute_revision


def test_replacement_waits_for_old_native_process_to_stop(player):
    player.play(bytes(3200), 16000)
    player.cancel("typing")
    with pytest.raises(RuntimeError, match="still stopping"):
        player.play(bytes(3200), 16000)


def test_position_subscriber_cancellation_blocks_late_ack(player):
    results = []
    player.finished.connect(results.append)
    player.play(bytes(3200), 16000)
    old = player.worker
    old.drain()

    def takeover(*_):
        player.cancel("typing")
        player.play(bytes(6400), 16000, turn_id="new")

    player.position_changed.connect(takeover)
    player._poll()
    assert len(results) == 1 and not results[0].played
    assert player.clock.identity.turn_id == "new"
    assert player.worker is not old and not player.worker.cancelled


def test_failed_cleanup_cannot_acknowledge_even_after_device_drain(player):
    results = []
    player.finished.connect(results.append)
    player.play(bytes(3200), 16000)
    worker = player.worker
    worker.drain()
    worker.result = PlaybackOutcome(False, "playback_cleanup_failed")
    worker.stopped = False
    player._poll()
    assert len(results) == 1 and not results[0].played
    assert results[0].reason == "playback_cleanup_failed"
    with pytest.raises(RuntimeError, match="still stopping"):
        player.play(bytes(3200), 16000)
    assert worker in player.retired


def test_success_without_complete_clock_evidence_fails_closed(player):
    results = []
    player.finished.connect(results.append)
    player.play(bytes(3200), 16000)
    player.worker.result = PlaybackOutcome(True, "played")
    player._poll()
    assert not results[0].played
    assert results[0].reason == "device_drain_unverified"


def test_overlong_pause_inclusive_segment_is_rejected_before_worker_creation(player):
    with pytest.raises(ValueError, match="at most 30 seconds"):
        player.play(bytes(16000 * 30 * 2), 16000, pause_after_ms=200)
    assert player.worker is None and player.clock.identity is None
