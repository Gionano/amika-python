"""Qt signal relay fixtures using an existing player with a deterministic sink."""

import os

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from amika.audio.clock import PlaybackClock, PlaybackIdentity, PlaybackResult
from amika.audio.progressive_pcm import ProgressivePcmFeed
from amika.audio.wasapi import RenderSnapshot
from amika.audio.wasapi_player import WasapiPcmPlayer
from amika.audio.wasapi_worker import PlaybackOutcome
from amika.avatar.playback_events import PlaybackEventError, PlaybackEventMirror, validate_playback_event
from amika.ui.avatar_playback import AvatarPlaybackRelay

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class Worker:
    def __init__(self, pcm, rate, channels):
        self.pcm, self.rate, self.channels = pcm, rate, channels
        self.latest = self.result = None
        self.cancelled = self.stopped = False

    def cancel(self):
        self.cancelled = True

    def close(self, timeout=2):
        self.cancelled = self.stopped = True
        return True

    def consumed(self, frames, *, final=False):
        total = len(self.pcm) // (self.channels * 2)
        self.latest = RenderSnapshot(frames, total, frames * 2, self.rate * 2,
            total - frames, final)
        if final:
            self.result = PlaybackOutcome(True, "played", self.latest)
            self.stopped = True


class Proxy(QObject):
    failed = Signal(str)
    closed = Signal()

    def __init__(self, *, accepted=True):
        super().__init__()
        self.packets, self.accepted = [], accepted

    def send_playback_event(self, event):
        validate_playback_event(event)
        self.packets.append(event)
        return self.accepted


class Controller:
    def __init__(self):
        self.queued, self.cancelled = [], []

    def queue(self, cue):
        self.queued.append(cue)
        return True

    def cancel(self, speech_id=None):
        self.cancelled.append(speech_id)


def cue():
    return {"emotion": "senang", "rhythm": {"step": .02, "envelope": [.7] * 50,
        "events": []}}


@pytest.fixture
def context():
    app = QApplication.instance() or QApplication([])
    player = WasapiPcmPlayer(worker_factory=Worker)
    proxy = Proxy()
    relay = AvatarPlaybackRelay(player, proxy)
    yield player, proxy, relay
    relay.close()
    player.close()
    assert app is not None


def play(player, *, speech="s", segment="a"):
    return player.play(bytes(32000), 16000, turn_id="t", speech_id=speech,
        segment_id=segment, pause_before_ms=200, pause_after_ms=200)


def test_attachment_and_begin_never_start_or_record_audio(context):
    player, proxy, relay = context
    assert player.worker is None and player.clock.identity is None
    assert proxy.packets == []
    token = play(player)
    worker = player.worker
    assert relay.begin(token, cue())
    assert proxy.packets[0]["operation"] == "begin"
    assert player.worker is worker and player.clock.processed_frames == 0
    assert proxy.packets[0]["clock"]["generation_ended"] is True


def test_native_sink_progress_and_final_result_form_ordered_renderer_events(context):
    player, proxy, relay = context
    token = play(player)
    assert relay.begin(token, cue())
    player.worker.consumed(1600)
    player._poll()
    player.worker.consumed(11200)
    player._poll()
    worker = player.worker
    worker.consumed(22400, final=True)
    player._poll()
    assert [packet["operation"] for packet in proxy.packets] == [
        "begin", "position", "position", "position", "finish"]
    assert [packet["sequence"] for packet in proxy.packets] == [1, 2, 3, 4, 5]
    assert proxy.packets[-1]["played"] is True and not proxy.packets[-1]["clock"]["owned"]
    assert relay.identity is None and worker.stopped
    assert player.clock.acknowledge(token) is None


def test_progressive_mouth_tracks_consumed_audio_and_silent_pauses(context):
    player, proxy, relay = context
    clock = player.clock
    feed = ProgressivePcmFeed(sample_rate=16000)
    feed.append(bytes(640))  # The first 320 voice frames are silent.
    token = clock.begin('t', 's', 'part', sample_rate=16000, voice_frames=320,
                        pause_before_ms=20, pause_after_ms=20, progressive=True)
    assert relay.begin(token, {'emotion': 'senang'}, feed=feed)
    assert proxy.packets[-1]['version'] == 2 and 'mouth_level' not in proxy.packets[-1]

    feed.append(b'\x00\x60' * 320)
    assert clock.grow(token, feed.voice_frames)
    for processed, level in [(320, 0.), (640, 0.), (960, 1.)]:
        assert clock.advance(token, processed)
        player.position_changed.emit(token, clock.voice_position_seconds)
        assert proxy.packets[-1]['operation'] == 'position'
        assert proxy.packets[-1]['mouth_level'] == level

    feed.seal()
    assert clock.generation_ended(token)
    player.position_changed.emit(token, clock.voice_position_seconds)
    assert proxy.packets[-1]['mouth_level'] == 0.
    assert clock.advance(token, clock.total_frames, drained=True)
    player.position_changed.emit(token, clock.voice_position_seconds)
    assert proxy.packets[-1]['mouth_level'] == 0.
    player.finished.emit(clock.acknowledge(token))
    assert proxy.packets[-1]['operation'] == 'finish' and proxy.packets[-1]['played']
    assert 'mouth_level' not in proxy.packets[-1] and relay.identity is None


def test_replacing_avatar_detaches_progressive_feed_from_late_device_signals(context):
    player, old_proxy, relay = context
    feed = ProgressivePcmFeed(sample_rate=16000)
    feed.append(b'\xff\x3f' * 320)
    token = player.clock.begin('t', 's', 'part', sample_rate=16000,
                               voice_frames=feed.voice_frames, progressive=True)
    assert relay.begin(token, {'emotion': 'netral'}, feed=feed)
    replacement = Proxy()
    assert relay.attach_avatar(replacement, model_session=2)
    assert old_proxy.packets[-1]['operation'] == 'cancel' and old_proxy.packets[-1]['version'] == 2
    assert 'mouth_level' not in old_proxy.packets[-1]
    player.position_changed.emit(token, 0.)
    player.cancel('typing')
    assert not replacement.packets and len(old_proxy.packets) == 2

    finite = play(player)
    assert relay.begin(finite, cue())
    player.worker.consumed(4800)
    player._poll()
    assert replacement.packets[-1]['version'] == 1 and 'mouth_level' not in replacement.packets[-1]


def test_real_relay_packets_drive_child_pending_voice_pause_and_completion(context):
    player, proxy, relay = context
    speech = Controller()
    mirror = PlaybackEventMirror(speech)
    token = play(player)
    relay.begin(token, cue())
    mirror.handle(proxy.packets[-1], wall_time=0)
    player.worker.consumed(3200)
    player._poll()
    mirror.handle(proxy.packets[-1], wall_time=.1)
    assert not speech.queued and mirror.sample(wall_time=.1).mouth_level == 0
    player.worker.consumed(11200)
    player._poll()
    mirror.handle(proxy.packets[-1], wall_time=.2)
    assert len(speech.queued) == 1 and mirror.sample(wall_time=.2).mouth_level == .7
    player.worker.consumed(22400, final=True)
    player._poll()
    mirror.handle(proxy.packets[-2], wall_time=.3)
    assert mirror.identity == token
    mirror.handle(proxy.packets[-1], wall_time=.3)
    assert mirror.identity is None and speech.cancelled == []


def test_mute_carries_invalidated_generation_and_ignores_late_old_success(context):
    player, proxy, relay = context
    token = play(player)
    relay.begin(token, cue())
    old = player.worker
    player.cancel("mute", muted=True)
    packet = proxy.packets[-1]
    assert packet["operation"] == "finish" and packet["played"] is False
    assert packet["clock"]["generation"] > token.generation
    assert packet["clock"]["mute_revision"] > token.mute_revision
    count = len(proxy.packets)
    old.consumed(22400, final=True)
    player.position_changed.emit(token, 1.)
    player.finished.emit(PlaybackResult(token, True, "played"))
    assert len(proxy.packets) == count


def test_detach_cancels_animation_only_and_does_not_resume_old_token_on_new_model(context):
    player, first, relay = context
    token = play(player)
    relay.begin(token, cue())
    second = Proxy()
    assert relay.attach_avatar(second, model_session=2)
    assert first.packets[-1]["operation"] == "cancel"
    assert first.packets[-1]["model_session"] == 1
    assert player.clock.current(token) and not player.worker.cancelled
    assert not relay.begin(token, cue())
    player.position_changed.emit(token, 0.)
    assert second.packets == []


@pytest.mark.parametrize("signal", ["failed", "closed"])
def test_avatar_termination_disconnects_binding_without_touching_audio(context, signal):
    player, proxy, relay = context
    token = play(player)
    relay.begin(token, cue())
    if signal == "failed":
        proxy.failed.emit("native_render_failed")
    else:
        proxy.closed.emit()
    count = len(proxy.packets)
    player.position_changed.emit(token, 0.)
    assert relay.identity is None and len(proxy.packets) == count
    assert player.clock.current(token) and not player.worker.cancelled


def test_late_old_proxy_failure_cannot_detach_new_selected_proxy(context):
    player, first, relay = context
    second = Proxy()
    relay.attach_avatar(second, model_session=2)
    first.failed.emit("late_failure")
    token = play(player)
    assert relay.begin(token, cue())
    assert second.packets[-1]["model_session"] == 2


def test_same_proxy_attachment_is_idempotent_but_replacement_session_must_advance(context):
    player, proxy, relay = context
    assert relay.attach_avatar(proxy, model_session=1)
    with pytest.raises(PlaybackEventError):
        relay.attach_avatar(Proxy(), model_session=1)
    assert relay.attach_avatar(Proxy(), model_session=2)
    with pytest.raises(PlaybackEventError):
        relay.attach_avatar(None, model_session=1)


def test_reused_text_ids_require_new_clock_generation(context):
    player, proxy, relay = context
    old = play(player)
    relay.begin(old, cue())
    player.worker.consumed(22400, final=True)
    player._poll()
    new = play(player)
    assert new != old and relay.begin(new, cue())
    count = len(proxy.packets)
    player.position_changed.emit(old, 1.)
    player.finished.emit(PlaybackResult(old, True, "played"))
    assert len(proxy.packets) == count and relay.identity == new


def test_unmatched_or_unadmitted_begin_never_changes_current_binding(context):
    player, proxy, relay = context
    token = play(player)
    bad = PlaybackIdentity("foreign", token.speech_id, token.segment_id,
        token.mute_revision, token.generation)
    assert not relay.begin(bad, cue()) and not proxy.packets
    with pytest.raises(PlaybackEventError):
        relay.begin(token, {"emotion": "senang"})
    assert relay.identity is None and proxy.packets == []
    assert relay.begin(token, cue())


def test_false_position_signal_does_not_replace_consumed_device_frames(context):
    player, proxy, relay = context
    token = play(player)
    relay.begin(token, cue())
    errors = []
    relay.failed.connect(errors.append)
    player.position_changed.emit(token, .5)
    assert errors == ["playback_clock_changed"]
    assert [packet["operation"] for packet in proxy.packets] == ["begin"]
    assert player.clock.processed_frames == 0


def test_queue_rejection_is_visible_and_does_not_cancel_the_audio_owner(context):
    player, proxy, relay = context
    token = play(player)
    errors = []
    relay.failed.connect(errors.append)
    proxy.accepted = False
    assert not relay.begin(token, cue())
    assert errors == ["playback_event_rejected"] and relay.identity is None
    assert player.clock.current(token) and not player.worker.cancelled


def test_foreign_replaced_player_clock_is_rejected(context):
    player, proxy, relay = context
    original = player.clock
    player.clock = PlaybackClock()
    try:
        with pytest.raises(PlaybackEventError, match="replaced"):
            relay.begin(play(player), cue())
    finally:
        player.clock = original


def test_close_is_idempotent_and_only_disconnects_animation(context):
    player, proxy, relay = context
    token = play(player)
    relay.begin(token, cue())
    relay.close()
    relay.close()
    assert proxy.packets[-1]["operation"] == "cancel"
    count = len(proxy.packets)
    player.position_changed.emit(token, 0.)
    assert len(proxy.packets) == count
    assert player.clock.current(token) and not player.worker.cancelled


def test_duplicate_position_snapshots_are_suppressed_but_pause_progress_is_retained(context):
    player, proxy, relay = context
    token = play(player)
    relay.begin(token, cue())
    player.position_changed.emit(token, 0.)
    assert len(proxy.packets) == 1
    player.worker.consumed(1600)
    player._poll()
    assert len(proxy.packets) == 2 and proxy.packets[-1]["clock"]["processed_frames"] == 1600
    player._poll()
    assert len(proxy.packets) == 2
    player.worker.consumed(3200)
    player._poll()
    assert len(proxy.packets) == 3 and proxy.packets[-1]["clock"]["processed_frames"] == 3200


def test_close_disconnects_even_when_player_clock_was_replaced(context):
    player, proxy, relay = context
    token = play(player)
    relay.begin(token, cue())
    original = player.clock
    player.clock = PlaybackClock()
    try:
        relay.close()
        relay.close()
        count = len(proxy.packets)
        player.position_changed.emit(token, 0.)
        assert len(proxy.packets) == count and relay.identity is None
        assert not player.worker.cancelled
    finally:
        player.clock = original


def test_same_session_reattachment_preserves_sequence_and_fences_replacement(context):
    player, proxy, relay = context
    token = play(player)
    relay.begin(token, cue())
    assert relay.attach_avatar(None, model_session=1)
    assert proxy.packets[-1]["operation"] == "cancel"
    sequence = proxy.packets[-1]["sequence"]
    with pytest.raises(PlaybackEventError, match="advance"):
        relay.attach_avatar(Proxy(), model_session=1)
    assert relay.attach_avatar(proxy, model_session=1)
    player.worker.consumed(22400, final=True)
    player._poll()
    new = play(player)
    assert relay.begin(new, cue())
    assert proxy.packets[-1]["sequence"] == sequence + 1
