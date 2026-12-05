"""Qt relay from the existing PCM player to the selected native avatar.

Attach an active proxy and call begin after play returns its token. Construction,
attachment and begin never open a device, record audio, or start playback.
"""

import math
from threading import current_thread

from PySide6.QtCore import QObject, Signal

from amika.audio.clock import PlaybackClock, PlaybackIdentity, PlaybackResult
from amika.audio.progressive_pcm import ProgressivePcmFeed
from amika.avatar.playback_events import (
    MAX_COUNTER, PlaybackEventError, clock_snapshot, event_to_wire, playback_event,
)


class AvatarPlaybackRelay(QObject):
    """Keep device callbacks fenced to one clock, token and model session."""

    failed = Signal(str)

    def __init__(self, player, proxy=None, *, model_session=1, parent=None):
        super().__init__(parent)
        if not isinstance(getattr(player, "clock", None), PlaybackClock):
            raise PlaybackEventError("The existing PCM player clock is required.")
        for name in ("position_changed", "finished"):
            if not hasattr(getattr(player, name, None), "connect"):
                raise PlaybackEventError("The PCM player position/result signals are required.")
        if type(model_session) is not int or not 1 <= model_session <= MAX_COUNTER:
            raise PlaybackEventError("A positive model session is required.")
        self.player, self._clock = player, player.clock
        self._proxy = None
        self._session_proxy = None
        self._model_session = model_session
        self._thread = current_thread()
        self._identity = None
        self._feed = None
        self._last_snapshot = None
        self._sequence = self._highest_generation = 0
        self._avatar_connections = []
        self._closed = False
        self._position_callback, self._finished_callback = self._position, self._finished
        player.position_changed.connect(self._position_callback)
        player.finished.connect(self._finished_callback)
        if proxy is not None:
            self.attach_avatar(proxy, model_session=model_session)

    @property
    def model_session(self):
        return self._model_session

    @property
    def identity(self):
        return self._identity

    def _check(self):
        if self._closed or current_thread() is not self._thread:
            raise PlaybackEventError("The relay is closed or owned by another thread.")
        if self.player.clock is not self._clock:
            raise PlaybackEventError("The PCM owner clock was replaced.")

    def _disconnect_avatar(self):
        for signal, callback in self._avatar_connections:
            try:
                signal.disconnect(callback)
            except (RuntimeError, TypeError):
                pass
        self._avatar_connections.clear()

    def _avatar_lost(self, proxy):
        if proxy is self._proxy:
            self._clear_segment()
            self._disconnect_avatar()
            self._proxy = None

    def _clear_segment(self):
        self._identity = None
        self._feed = None
        self._last_snapshot = None

    def _send(self, operation, identity, *, cue=None, result=None, reason="avatar_detached",
              begin_feed=None, mouth_level=None):
        if self._proxy is None or self._sequence >= MAX_COUNTER:
            return False
        feed = begin_feed if operation == "begin" else self._feed
        event = playback_event(operation, self._clock, identity,
            model_session=self._model_session, sequence=self._sequence + 1,
            cue=cue, result=result, reason=reason, progressive=feed is not None,
            mouth_level=mouth_level)
        wire = event_to_wire(event)
        if self._proxy.send_playback_event(wire) is not True:
            return False
        self._sequence += 1
        self._last_snapshot = event.clock
        return True

    def attach_avatar(self, proxy, *, model_session):
        """Select a proxy without resuming an old segment on its replacement."""
        self._check()
        if type(model_session) is not int or not 1 <= model_session <= MAX_COUNTER:
            raise PlaybackEventError("A positive model session is required.")
        if proxy is not None and not callable(getattr(proxy, "send_playback_event", None)):
            raise PlaybackEventError("An active playback-aware avatar proxy is required.")
        if proxy is self._proxy and model_session == self._model_session:
            return True
        if model_session < self._model_session or (
                proxy is not None and self._session_proxy is not None
                and proxy is not self._session_proxy and model_session <= self._model_session):
            raise PlaybackEventError("Replacement model sessions must advance.")
        if self._identity is not None and self._proxy is not None:
            try:
                self._send("cancel", self._identity)
            except (PlaybackEventError, RuntimeError):
                pass
        self._clear_segment()
        self._disconnect_avatar()
        if model_session != self._model_session:
            self._sequence = 0
            self._session_proxy = None
        self._proxy, self._model_session = proxy, model_session
        if proxy is not None:
            self._session_proxy = proxy
            for name in ("failed", "closed"):
                signal = getattr(proxy, name, None)
                if hasattr(signal, "connect"):
                    def callback(*args, selected=proxy):
                        self._avatar_lost(selected)
                    signal.connect(callback)
                    self._avatar_connections.append((signal, callback))
        return True

    def begin(self, identity, cue_metadata, *, feed=None):
        """Relay a returned play token; the renderer still waits for consumed PCM."""
        self._check()
        if (type(identity) is not PlaybackIdentity or self._proxy is None
                or not self._clock.current(identity)
                or identity.generation <= self._highest_generation):
            return False
        if feed is not None and (not isinstance(feed, ProgressivePcmFeed)
                or feed.sample_rate != self._clock.sample_rate):
            raise PlaybackEventError("A matching progressive PCM feed is required.")
        # Packet admission precedes queueing or changing the bound owner.
        try:
            accepted = self._send("begin", identity, cue=cue_metadata, begin_feed=feed)
        except PlaybackEventError:
            raise
        except RuntimeError:
            accepted = False
        if not accepted:
            self._fail("playback_event_rejected")
            return False
        self._identity = identity
        self._feed = feed
        self._highest_generation = identity.generation
        return True

    def _fail(self, code):
        self._clear_segment()
        self.failed.emit(code)

    def _position(self, identity, voice_position):
        if self._closed or self._identity != identity or self._proxy is None:
            return
        try:
            self._check()
            if not self._clock.current(identity):
                return
            if (type(voice_position) not in (int, float) or not math.isfinite(voice_position)
                    or not math.isclose(voice_position, self._clock.voice_position_seconds,
                        rel_tol=1e-7, abs_tol=1e-7)):
                raise PlaybackEventError("The position signal differs from consumed PCM.")
            snapshot = clock_snapshot(self._clock, identity)
            if snapshot == self._last_snapshot:
                return
            level = None
            if self._feed is not None:
                voice_frame = snapshot.processed_frames - snapshot.before_frames
                speaking = 0 < voice_frame <= snapshot.voice_frames and not (
                    snapshot.generation_ended and voice_frame == snapshot.voice_frames)
                level = self._feed.playback_level(voice_frame) if speaking else 0.
            if not self._send("position", identity, mouth_level=level):
                self._fail("playback_event_rejected")
        except (ValueError, RuntimeError):
            self._fail("playback_clock_changed")

    def _finished(self, result):
        if (self._closed or type(result) is not PlaybackResult or self._proxy is None
                or self._identity != result.identity):
            return
        try:
            self._check()
            if not self._send("finish", result.identity, result=result):
                self._fail("playback_event_rejected")
                return
        except (PlaybackEventError, RuntimeError):
            self._fail("playback_clock_changed")
            return
        self._highest_generation = max(self._highest_generation, self._clock.generation)
        self._clear_segment()

    def close(self):
        """Disconnect animation ownership without cancelling the audio device."""
        if self._closed:
            return
        if current_thread() is not self._thread:
            raise PlaybackEventError("The relay belongs to another thread.")
        if self._identity is not None:
            try:
                self._send("cancel", self._identity, reason="relay_closed")
            except (PlaybackEventError, RuntimeError):
                pass
        self._clear_segment()
        self._disconnect_avatar()
        self._proxy = None
        self._session_proxy = None
        for signal, callback in ((self.player.position_changed, self._position_callback),
                (self.player.finished, self._finished_callback)):
            try:
                signal.disconnect(callback)
            except (RuntimeError, TypeError):
                pass
        self._closed = True
