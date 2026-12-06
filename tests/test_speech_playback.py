"""Actual Qt playback handshakes with a deterministic consumed-PCM worker."""

import asyncio
from dataclasses import replace
import os

import pytest
from PySide6.QtWidgets import QApplication

from amika.audio.clock import PlaybackResult
from amika.audio.progressive_pcm import ProgressivePcmFeed
from amika.audio.wasapi import ProgressiveRenderSnapshot, RenderSnapshot
from amika.audio.wasapi_player import WasapiPcmPlayer
from amika.audio.wasapi_worker import PlaybackOutcome
from amika.conversation.speech import SpeechPacket
from amika.conversation.text_chat import StreamMailbox, chat_command
from amika.ui.avatar_playback import AvatarPlaybackRelay
from amika.ui.speech_playback import SpeechPlayback
from test_avatar_playback_relay import Proxy, Worker


os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')


def packet(turn='turn', request=1, *, before=100, after=200):
    return SpeechPacket(turn, 1, request, turn + ':speech', 'part:segment',
        b'\x01\x02' * 2400, 24000, 1, before, after,
        {'emotion': 'senang', 'stage': 'deep', 'partId': 'part', 'register': 'casual',
            'rhythm': {'step': .02, 'envelope': [.5] * 5, 'events': []}})


def stream_packet():
    feed = ProgressivePcmFeed(sample_rate=44100, channels=1)
    feed.append(b'\x00\x20' * 4410)
    finite = packet()
    cue = {key: value for key, value in finite.cue.items() if key != 'rhythm'}
    return replace(finite, pcm=b'', sample_rate=feed.sample_rate, cue=cue, feed=feed)


class StreamWorker:
    def __init__(self, feed, before_frames, after_frames):
        self.feed = feed
        self.before_frames, self.after_frames = before_frames, after_frames
        self.latest = self.result = None
        self.cancelled = self.stopped = False

    def consumed(self, frames, *, drained=False):
        voice_frames, sealed, _ = self.feed.state()
        total = self.before_frames + voice_frames + (self.after_frames if sealed else 0)
        self.latest = ProgressiveRenderSnapshot(
            frames, total, 0, frames * 2, self.feed.sample_rate * 2, total - frames, drained)

    def cancel(self):
        self.cancelled = True

    def close(self, timeout=2):
        self.cancelled = self.stopped = True
        return True


def admitted(value):
    async def prepare():
        command = chat_command(value.turn_id, value.generation,
            [{'role': 'user', 'content': 'Question'}], voice=True)
        mailbox = StreamMailbox(command)
        mailbox.bind()
        assert mailbox.publish_audio(value)
        assert mailbox.drain().audio == (value,)
        return mailbox
    return asyncio.run(prepare())


@pytest.fixture
def context():
    app = QApplication.instance() or QApplication(['speech-playback-tests'])
    player = WasapiPcmPlayer(worker_factory=Worker, stream_worker_factory=StreamWorker)
    proxy = Proxy()
    relay = AvatarPlaybackRelay(player, proxy)
    owner = SpeechPlayback(player=player, relay=relay)
    yield owner, player, proxy
    owner.shutdown()
    relay.close()
    player.close()
    owner.deleteLater()
    relay.deleteLater()
    player.deleteLater()
    app.processEvents()


def test_stream_starts_before_eof_and_receipt_waits_for_the_full_device_drain(context):
    owner, player, _ = context
    value = stream_packet()
    mailbox = admitted(value)
    assert owner.submit(value, mailbox)
    worker, token = player.worker, owner.token
    assert worker.feed is value.feed
    assert (worker.before_frames, worker.after_frames) == (4410, 8820)

    worker.consumed(worker.before_frames + 441)
    player._poll()
    assert player.clock.voice_position_seconds == pytest.approx(.01)
    assert value.feed.state() == (4410, False, False)
    assert mailbox._audio_result is None

    value.feed.append(b'\x00\x10' * 2205)
    value.feed.seal()
    voice_frames = 6615
    worker.consumed(worker.before_frames + voice_frames)
    player._poll()
    assert mailbox._audio_result is None
    total = worker.before_frames + voice_frames + worker.after_frames
    worker.consumed(total, drained=True)
    player._poll()
    assert mailbox._audio_result is None
    worker.result = PlaybackOutcome(True, 'played', worker.latest)
    worker.stopped = True
    player._poll()

    assert owner.settled and mailbox._audio_result == (True, 'played')
    receipt = mailbox.playback_receipt(value)
    assert receipt['playbackIdentity'] == token
    assert receipt['evidence']['voice_frames'] == voice_frames
    assert receipt['evidence']['processed_frames'] == total
    assert receipt['evidence']['drained'] is True


@pytest.mark.parametrize('feed_status', ['open', 'cancelled', 'longer_than_clock'])
def test_stream_rejects_apparent_device_success_without_matching_completed_feed(context, feed_status):
    owner, player, _ = context
    value = stream_packet()
    mailbox = admitted(value)
    assert owner.submit(value, mailbox)
    worker, token = player.worker, owner.token
    # Supply every device-side success flag while withholding the matching producer evidence.
    if feed_status == 'cancelled':
        value.feed.cancel()
    elif feed_status == 'longer_than_clock':
        value.feed.append(bytes(882))
        value.feed.seal()
    assert player.clock.generation_ended(token)
    total = player.clock.total_frames
    player.clock.advance(token, total, drained=True)
    claimed = player.clock.acknowledge(token)
    assert claimed is not None and claimed.played
    evidence = ProgressiveRenderSnapshot(total, total, 0, total * 2, value.sample_rate * 2, 0, True)
    worker.result = PlaybackOutcome(True, 'played', evidence)
    worker.stopped = True
    player.worker = None
    player.finished.emit(claimed)

    assert owner.settled and mailbox._audio_result == (False, 'device_drain_unverified')
    assert mailbox.playback_receipt(value) is None


def test_mute_fences_a_live_feed_and_late_worker_success(context):
    owner, player, _ = context
    value = stream_packet()
    mailbox = admitted(value)
    assert owner.submit(value, mailbox)
    worker, token = player.worker, owner.token
    worker.consumed(worker.before_frames + 441)
    player._poll()
    mailbox.mute_voice()
    owner.cancel('muted', muted=True)
    assert worker.cancelled and not owner.settled
    assert mailbox._audio_result == (False, 'muted')
    worker.close()
    player.finished.emit(PlaybackResult(token, True, 'played'))
    owner.poll()
    assert owner.settled and mailbox.playback_receipt(value) is None


def test_voice_and_final_pause_require_consumed_pcm_drain_and_stopped_worker(context):
    owner, player, proxy = context
    value = packet()
    mailbox = admitted(value)
    assert owner.submit(value, mailbox)
    worker = player.worker
    assert worker.pcm == bytes(4800) + value.pcm + bytes(9600)
    assert [event['operation'] for event in proxy.packets] == ['begin']
    worker.consumed(4800)
    player._poll()
    assert mailbox._audio_result is None and owner.owns_turn(value.turn_id)
    # All voice frames have played, but the final pause has not.
    worker.consumed(4800 + 2400)
    player._poll()
    assert mailbox._audio_result is None
    total = len(worker.pcm) // 2
    worker.consumed(total)
    worker.latest = replace(worker.latest, drained=True)
    player._poll()
    assert mailbox._audio_result is None  # No final device drain/cleanup outcome.
    worker.consumed(total, final=True)
    player._poll()
    assert mailbox._audio_result == (True, 'played')
    assert owner.settled and player.worker is None
    assert [event['operation'] for event in proxy.packets][-1] == 'finish'
    assert proxy.packets[-1]['played'] is True


def test_drained_device_progress_does_not_acknowledge_before_native_cleanup(context):
    owner, player, _ = context
    value = packet()
    mailbox = admitted(value)
    assert owner.submit(value, mailbox)
    worker = player.worker
    worker.consumed(len(worker.pcm) // 2, final=True)
    worker.result = None
    worker.stopped = False
    player._poll()
    assert mailbox._audio_result is None and not owner.settled
    worker.stopped = True
    worker.result = PlaybackOutcome(True, 'played', worker.latest)
    player._poll()
    assert mailbox._audio_result == (True, 'played') and owner.settled


@pytest.mark.parametrize('field', ['turn_id', 'speech_id', 'segment_id', 'generation', 'mute_revision'])
def test_stale_callback_identity_cannot_release_current_speech(context, field):
    owner, player, _ = context
    value = packet()
    mailbox = admitted(value)
    assert owner.submit(value, mailbox)
    token = owner.token
    altered = replace(token, **{field: getattr(token, field) + (1 if type(getattr(token, field)) is int else '-old')})
    player.finished.emit(PlaybackResult(altered, True, 'played'))
    assert owner.token == token and mailbox._audio_result is None
    assert player.clock.current(token) and not player.worker.cancelled


def test_fabricated_success_signal_cancels_owned_segment_without_acknowledging(context):
    owner, player, _ = context
    value = packet()
    mailbox = admitted(value)
    assert owner.submit(value, mailbox)
    worker, token = player.worker, owner.token
    player.finished.emit(PlaybackResult(token, True, 'played'))
    assert worker.cancelled and worker in player.retired
    assert not owner.settled and mailbox._audio_result is None
    worker.close()
    owner.poll()
    assert mailbox._audio_result == (False, 'device_drain_unverified')
    assert owner.settled


def test_success_callback_with_changed_pcm_shape_is_rejected(context):
    owner, player, _ = context
    value = packet()
    mailbox = admitted(value)
    assert owner.submit(value, mailbox)
    worker, token = player.worker, owner.token
    worker.consumed(len(worker.pcm) // 2, final=True)
    player.clock.advance(token, player.clock.total_frames, drained=True)
    assert player.clock.acknowledge(token).played
    player.worker = None
    player.clock.after_frames += 1
    player.finished.emit(PlaybackResult(token, True, 'played'))
    assert mailbox._audio_result == (False, 'device_drain_unverified')


def test_mute_latches_and_waits_for_native_owner_before_releasing(context):
    owner, player, proxy = context
    value = packet()
    mailbox = admitted(value)
    assert owner.submit(value, mailbox)
    worker, token = player.worker, owner.token
    mailbox.mute_voice()
    owner.cancel('muted', muted=True)
    assert worker.cancelled and player.clock.mute_revision == token.mute_revision + 1
    assert mailbox.voice_muted and mailbox._audio_result == (False, 'muted')
    assert not owner.settled
    worker.consumed(len(worker.pcm) // 2, final=True)  # Late device success.
    player.finished.emit(PlaybackResult(token, True, 'played'))
    owner.poll()
    assert owner.settled and mailbox._audio_result == (False, 'muted')
    assert proxy.packets[-1]['played'] is False


def test_cancel_preserves_failed_acknowledgment_and_native_owner(context):
    owner, player, _ = context
    value = packet()
    mailbox = admitted(value)
    assert owner.submit(value, mailbox)
    worker = player.worker
    mailbox.cancel()
    owner.cancel()
    assert worker.cancelled and mailbox._audio_result == (False, 'cancelled')
    assert not owner.settled
    worker.close()
    owner.poll()
    assert owner.settled and mailbox._audio_result == (False, 'cancelled')


def test_native_cleanup_timeout_halts_and_retains_owners(context):
    owner, player, _ = context
    owner.cleanup_timeout = 0
    value = packet()
    mailbox = admitted(value)
    assert owner.submit(value, mailbox)
    worker = player.worker
    owner.cancel('device_failed')
    assert owner.halted and owner.packet is value and worker in owner._retired
    assert mailbox._audio_result == (False, 'playback_cleanup_failed')
    newer = packet('new-turn')
    new_mailbox = admitted(newer)
    assert not owner.submit(newer, new_mailbox)
    assert new_mailbox._audio_result == (False, 'playback_busy')
    worker.close()
    owner.poll()
    assert owner.settled and owner.halted
    assert mailbox._audio_result == (False, 'playback_cleanup_failed')


def test_synchronous_worker_creation_failure_reports_safe_failure(context):
    owner, player, proxy = context
    def fail(*args):
        raise RuntimeError('private-provider-key')
    player.worker_factory = fail
    value = packet()
    mailbox = admitted(value)
    assert owner.submit(value, mailbox)
    assert owner.settled and player.worker is None and not player.retired
    assert mailbox._audio_result == (False, 'playback_worker_failed')
    assert proxy.packets == []


def test_unowned_shared_player_is_never_cancelled_or_closed(context):
    owner, player, _ = context
    foreign = player.play(bytes(4800), 24000, turn_id='other-chat', speech_id='other', segment_id='one')
    worker = player.worker
    value = packet()
    mailbox = admitted(value)
    assert not owner.submit(value, mailbox)
    assert mailbox._audio_result == (False, 'playback_busy')
    owner.cancel('typing')
    owner.close()
    assert owner.shutdown() and player.clock.current(foreign)
    assert player.worker is worker and not worker.cancelled


def test_pending_retired_owner_prevents_another_shared_speech(context):
    owner, player, _ = context
    player.play(bytes(4800), 24000, turn_id='other-chat', speech_id='other', segment_id='one')
    worker = player.worker
    player.cancel('typing')
    value = packet()
    mailbox = admitted(value)
    assert not owner.submit(value, mailbox)
    assert mailbox._audio_result == (False, 'playback_busy')
    assert worker in player.retired and owner.settled


def test_closed_controller_rejects_new_packet_without_opening_device(context):
    owner, player, _ = context
    owner.close()
    value = packet()
    mailbox = admitted(value)
    assert not owner.submit(value, mailbox)
    assert mailbox._audio_result == (False, 'playback_busy')
    assert player.worker is None and player.clock.identity is None


def test_wrong_turn_packet_is_not_admitted_or_acknowledged(context):
    owner, player, _ = context
    value = packet()
    mailbox = admitted(packet('other'))
    assert not owner.submit(value, mailbox)
    assert mailbox._audio_result is None and player.worker is None


def test_repeated_segment_id_has_separate_request_and_playback_generations(context):
    owner, player, _ = context
    async def run():
        first = packet()
        command = chat_command(first.turn_id, first.generation,
            [{'role': 'user', 'content': 'Question'}], voice=True)
        mailbox = StreamMailbox(command)
        mailbox.bind()
        generations = []
        for request in (1, 2):
            value = packet(request=request)
            assert mailbox.publish_audio(value)
            assert mailbox.drain().audio == (value,)
            assert owner.submit(value, mailbox)
            generations.append(owner.token.generation)
            worker = player.worker
            worker.consumed(len(worker.pcm) // 2, final=True)
            player._poll()
            assert await mailbox.wait_audio(.2) == (True, 'played')
            assert owner.settled
        assert generations[1] > generations[0]
    asyncio.run(run())


def test_position_subscriber_replacement_cannot_be_cancelled_by_old_owner(context):
    owner, player, _ = context
    value = packet()
    mailbox = admitted(value)
    assert owner.submit(value, mailbox)
    old = player.worker
    replacement = []
    def takeover(*args):
        player.position_changed.disconnect(takeover)
        player.cancel('typing')
        replacement.append(player.play(bytes(4800), 24000,
            turn_id='other', speech_id='other', segment_id='one'))
    player.position_changed.connect(takeover)
    old.consumed(len(old.pcm) // 2, final=True)
    player._poll()
    assert owner.settled and mailbox._audio_result == (False, 'typing')
    current = player.worker
    owner.cancel('shutdown')
    assert player.clock.current(replacement[0]) and not current.cancelled


@pytest.mark.parametrize('change', [
    {'frames': 9601}, {'frames': 9599}, {'device_position': 0}, {'device_frequency': 96000},
    {'frames': True}, {'total_frames': True}, {'device_position': True},
    {'device_frequency': True}, {'padding_frames': False}, {'drained': 1},
    {'padding_frames': 1}, {'padding_frames': -1}, {'device_position': -1},
])
def test_malformed_native_snapshot_cannot_acknowledge_speech(context, change):
    owner, player, _ = context
    value = packet()
    mailbox = admitted(value)
    assert owner.submit(value, mailbox)
    worker = player.worker
    total = len(worker.pcm) // 2
    worker.latest = replace(RenderSnapshot(total, total, total * 2, 48000, 0, True), **change)
    worker.result = PlaybackOutcome(True, 'played', worker.latest)
    worker.stopped = True
    player._poll()
    owner.poll()
    assert mailbox._audio_result is not None and mailbox._audio_result[0] is False
    assert owner.settled and worker.cancelled


def test_native_clock_frequency_cannot_change_mid_segment(context):
    owner, player, _ = context
    value = packet()
    mailbox = admitted(value)
    assert owner.submit(value, mailbox)
    worker = player.worker
    worker.consumed(100)
    player._poll()
    total = len(worker.pcm) // 2
    worker.latest = RenderSnapshot(total, total, total * 3, 72000, 0, True)
    worker.result = PlaybackOutcome(True, 'played', worker.latest)
    worker.stopped = True
    player._poll()
    assert mailbox._audio_result is not None and mailbox._audio_result[0] is False
    assert owner.settled and worker.cancelled


def test_native_padding_cannot_increase_after_playback_started(context):
    owner, player, _ = context
    value = packet()
    mailbox = admitted(value)
    assert owner.submit(value, mailbox)
    worker = player.worker
    worker.consumed(100)
    player._poll()
    total = len(worker.pcm) // 2
    worker.latest = RenderSnapshot(200, total, 400, 48000, total - 50, False)
    player._poll()
    assert worker.cancelled and not owner.settled
    worker.close()
    owner.poll()
    assert mailbox._audio_result is not None and mailbox._audio_result[0] is False


def test_played_native_result_cannot_release_unstopped_worker(context):
    owner, player, _ = context
    value = packet()
    mailbox = admitted(value)
    assert owner.submit(value, mailbox)
    worker = player.worker
    worker.consumed(len(worker.pcm) // 2, final=True)
    worker.stopped = False
    player._poll()
    assert mailbox._audio_result is None and not owner.settled
    assert worker in owner._retired or player.worker is worker
    worker.close()
    owner.poll()
    assert mailbox._audio_result is not None and mailbox._audio_result[0] is False


@pytest.mark.parametrize('field', ['played', 'stopped'])
def test_native_result_boolean_flags_reject_integer_truthiness(context, field):
    owner, player, _ = context
    value = packet()
    mailbox = admitted(value)
    assert owner.submit(value, mailbox)
    worker = player.worker
    worker.consumed(len(worker.pcm) // 2, final=True)
    if field == 'played':
        worker.result = replace(worker.result, played=1)
    else:
        worker.stopped = 1
    player._poll()
    if mailbox._audio_result is None:
        worker.close()
        owner.poll()
    assert mailbox._audio_result is not None and mailbox._audio_result[0] is False
