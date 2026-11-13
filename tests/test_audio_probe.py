"""Probe results require native completion and owned-worker cleanup."""

from types import SimpleNamespace

import pytest
from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication

from amika.audio.probe import silent_playback_probe


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


class FakePlayer(QObject):
    finished = Signal(object)

    def __init__(self, *, completes=True, cleanup=True):
        super().__init__()
        self.completes = completes
        self.cleanup = cleanup
        self.closed = False
        self.last_evidence = {"fixture": True}

    def play(self, pcm, sample_rate, **kwargs):
        assert pcm == bytes(3200)
        assert sample_rate == 16000 and kwargs["pause_after_ms"] == 200
        if self.completes:
            QTimer.singleShot(0, lambda: self.finished.emit(
                SimpleNamespace(played=True, reason="played")))

    def cancel(self, reason):
        self.finished.emit(SimpleNamespace(played=False, reason=reason))

    def close(self, timeout):
        self.closed = True
        return self.cleanup


def test_silent_probe_success_does_not_claim_microphone_or_aec_acceptance(app):
    player = FakePlayer()
    report = silent_playback_probe(player_factory=lambda: player)
    assert report["silent_playback"]["played"]
    assert player.closed and report["owned_worker_stopped"]
    assert not report["capture_started"]
    assert not report["physical_aec_passed"]
    assert not report["migration_complete"]


def test_completed_audio_with_failed_worker_cleanup_is_not_probe_success(app):
    report = silent_playback_probe(player_factory=lambda: FakePlayer(cleanup=False))
    assert not report["silent_playback"]["played"]
    assert report["silent_playback"]["reason"] == "worker_cleanup_failed"


def test_stalled_native_probe_cancels_and_reaps_its_worker(app):
    player = FakePlayer(completes=False)
    report = silent_playback_probe(player_factory=lambda: player, timeout_ms=100)
    assert not report["silent_playback"]["played"]
    assert report["silent_playback"]["reason"] == "output_timeout"
    assert player.closed and report["owned_worker_stopped"]
