"""Qt-owned speech playback; only consumed PCM and stopped owners acknowledge it."""

import time
from dataclasses import asdict

from PySide6.QtCore import QObject, QTimer

from amika.audio.clock import PlaybackIdentity, PlaybackResult, pause_frames
from amika.audio.wasapi_player import WasapiPcmPlayer
from amika.avatar.playback_events import clock_snapshot
from amika.conversation.speech import SpeechPacket, playback_reason
from .avatar_playback import AvatarPlaybackRelay


class SpeechPlayback(QObject):
    def __init__(self, parent=None, *, player=None, relay=None, cleanup_timeout=3.0):
        super().__init__(parent)
        self.player = player if player is not None else WasapiPcmPlayer(self)
        self.relay = relay if relay is not None else AvatarPlaybackRelay(self.player, parent=self)
        self._owns_player, self._owns_relay = player is None, relay is None
        self.cleanup_timeout = cleanup_timeout
        self.halted = False
        self.packet = self.mailbox = self.token = self._worker = None
        self._starting = False
        self._early = self._pending = None
        self._retired = []
        self._deadline = None
        self._reported = False
        self._closed = False
        self._evidence = None
        self.player.finished.connect(self._finished)
        self.timer = QTimer(self)
        self.timer.setInterval(10)
        self.timer.timeout.connect(self.poll)

    def owns_turn(self, turn_id):
        return self.packet is not None and self.packet.turn_id == turn_id

    @property
    def settled(self):
        return self.packet is None

    def submit(self, packet, mailbox):
        if (type(packet) is not SpeechPacket or (packet.turn_id, packet.generation)
                != (mailbox.turn_id, mailbox.generation)):
            return False
        if not mailbox.claim_audio(packet):
            return False
        if self._closed or self.halted or self.packet is not None:
            mailbox.audio_result(packet.request_id, False, 'playback_busy')
            return False
        if mailbox.voice_cancellation.is_set():
            mailbox.audio_result(packet.request_id, False, 'muted')
            return False
        if self.player.clock.identity is not None or any(not old.stopped for old in self.player.retired):
            mailbox.audio_result(packet.request_id, False, 'playback_busy')
            return False
        self.packet, self.mailbox = packet, mailbox
        self.token = PlaybackIdentity(packet.turn_id, packet.speech_id, packet.segment_id,
            self.player.clock.mute_revision, self.player.clock.generation + 1)
        self._starting = True
        self._early = None
        try:
            options = dict(turn_id=packet.turn_id, speech_id=packet.speech_id, segment_id=packet.segment_id,
                pause_before_ms=packet.pause_before_ms, pause_after_ms=packet.pause_after_ms)
            if packet.feed is None:
                token = self.player.play(packet.pcm, packet.sample_rate, packet.channels, **options)
            else:
                token = self.player.play_stream(packet.feed, **options)
            if token != self.token:
                raise ValueError('Playback identity changed')
            self._worker = self.player.worker
        except Exception:
            self._starting = False
            self.cancel('playback_start_failed')
            return False
        self._starting = False
        self.timer.start()
        if self._early is not None:
            result, self._early = self._early, None
            self._finished(result)
        elif self.player.clock.current(self.token):
            try:
                if packet.feed is None:
                    self.relay.begin(self.token, packet.cue)
                else:
                    self.relay.begin(self.token, packet.cue, feed=packet.feed)
            except (ValueError, RuntimeError):
                # Animation rejection cannot fabricate or invalidate device evidence.
                pass
        else:
            self.cancel('device_clock_failed')
        return True

    def _played(self, result):
        packet, token = self.packet, self.token
        try:
            snapshot = clock_snapshot(self.player.clock, token)
            if packet.feed is None:
                final_frames = packet.voice_frames
            else:
                final_frames, sealed, cancelled = packet.feed.state()
                if not sealed or cancelled:
                    return False
            shape = (packet.sample_rate, final_frames,
                pause_frames(packet.pause_before_ms, packet.sample_rate),
                pause_frames(packet.pause_after_ms, packet.sample_rate))
            return (result.reason == 'played' and snapshot.shape == shape and not snapshot.owned
                and snapshot.generation == token.generation and snapshot.mute_revision == token.mute_revision
                and snapshot.generation_ended and snapshot.drained
                and snapshot.processed_frames == snapshot.total_frames and self.player.worker is None
                and self._worker is not None and self._worker.stopped
                and self._worker.result is not None and self._worker.result.played
                and not self.mailbox.voice_cancellation.is_set())
        except (ValueError, RuntimeError, AttributeError):
            return False

    def _finished(self, result):
        if (self.packet is None or type(result) is not PlaybackResult or result.identity != self.token
                or self._pending is not None):
            return
        if self._starting:
            self._early = result
            return
        played = result.played is True and self._played(result)
        reason = 'played' if played else playback_reason(result.reason if not result.played else 'device_drain_unverified')
        self._pending = (played, reason)
        if played:
            snapshot = asdict(clock_snapshot(self.player.clock, self.token))
            self._evidence = {'turnId': self.packet.turn_id, 'speechId': self.packet.speech_id,
                'segmentId': self.packet.segment_id, 'requestId': self.packet.request_id,
                'partId': self.packet.cue['partId'], 'stage': self.packet.cue['stage'], **snapshot}
        if not played and self.player.clock.current(self.token):
            self.player.cancel(reason)
        self._retired = [old for old in self.player.retired if old is self._worker or self._worker is None]
        if self._worker is not None and not self._worker.stopped and self._worker not in self._retired:
            self._retired.append(self._worker)
        self._deadline = time.monotonic() + self.cleanup_timeout
        self.timer.start()
        self.poll()

    def cancel(self, reason='cancelled', *, muted=False):
        if self.packet is None:
            return
        if self.player.clock.current(self.token):
            self.player.cancel(reason, muted=muted)
        elif self._pending is None:
            self._finished(PlaybackResult(self.token, False, reason))

    def poll(self):
        if self.packet is None or self._pending is None:
            return
        if any(not old.stopped for old in self._retired):
            if not self._reported and time.monotonic() >= self._deadline:
                self.halted = self._reported = True
                self.mailbox.audio_result(self.packet.request_id, False, 'playback_cleanup_failed')
            return  # Retain all owners; a timeout does not establish cleanup.
        if not self._reported:
            self.mailbox.audio_result(self.packet.request_id, *self._pending,
                evidence=self._evidence, playback_identity=self.token)
        self.packet = self.mailbox = self.token = self._worker = None
        self._pending = None
        self._evidence = None
        self._retired.clear()
        self._deadline = None
        self._reported = False
        self.timer.stop()

    def close(self):
        self._closed = True
        self.cancel('shutdown')
        if self._owns_relay:
            self.relay.close()

    def shutdown(self, timeout=3.0):
        """Post-GUI join; shared players remain owned by setup."""
        self.close()
        clean = self.player.close(timeout=timeout) if self._owns_player else all(
            worker.close(timeout=timeout) for worker in self._retired)
        self.poll()
        return clean and self.settled and not self.halted
