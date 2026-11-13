"""Device-free regressions: Qt consumption is not verified hardware playback."""

import pytest
from PySide6.QtMultimedia import QtAudio

from amika.audio.qt_playback import PcmPlayer


class Sink:
    def __init__(self, frames=300):
        self.frames = frames
        self.reset_called = False

    def error(self):
        return QtAudio.Error.NoError

    def processedUSecs(self):
        return self.frames * 1000

    def state(self):
        return QtAudio.State.IdleState

    def reset(self):
        self.reset_called = True

    def deleteLater(self):
        pass


class Buffer:
    def atEnd(self):
        return True

    def close(self):
        pass

    def deleteLater(self):
        pass


def prepare(device_clock=None):
    player = PcmPlayer(device_clock=device_clock)
    token = player.clock.begin(
        "turn", "speech", "segment", sample_rate=1000, voice_frames=100, pause_after_ms=200
    )
    player.clock.generation_ended(token)
    player.sink = Sink()
    player.buffer = Buffer()
    return player, token


def test_qt_ringbuffer_idle_cannot_acknowledge_physical_speech():
    player, token = prepare()
    sink = player.sink
    results = []
    player.finished.connect(results.append)
    player._poll()
    assert player.qt_buffer_consumed
    assert sink.reset_called
    assert results[0].identity == token
    assert not results[0].played
    assert results[0].reason == "device_drain_unverified"


def test_device_clock_requires_final_pause_and_final_drain():
    observations = iter([(100, True), (300, False), (300, True)])
    player, _ = prepare(device_clock=lambda: next(observations))
    results = []
    player.finished.connect(results.append)
    player._poll()
    player._poll()
    assert not results
    player._poll()
    assert results[0].played


def test_position_callback_takeover_fences_current_poll_without_stopping_new_owner():
    player, old = prepare(device_clock=lambda: (300, True))
    owners = []

    def takeover(*_):
        player.cancel("typing")
        new = player.clock.begin("turn2", "speech2", "segment2", sample_rate=1000, voice_frames=100)
        player.sink = Sink(0)
        player.buffer = Buffer()
        owners.append(new)

    player.position_changed.connect(takeover)
    player._poll()
    assert owners
    assert player.clock.current(owners[0])
    assert player.sink is not None
    assert not player.clock.current(old)


@pytest.mark.parametrize("frames", [-1, 1.5])
def test_invalid_device_clock_cancels_instead_of_acknowledging(frames):
    player, _ = prepare(device_clock=lambda: (frames, True))
    results = []
    player.finished.connect(results.append)
    player._poll()
    assert not results[0].played
    assert results[0].reason == "device_clock_failed"
