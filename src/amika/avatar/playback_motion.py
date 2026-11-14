"""Fence authored cues with the existing consumed-PCM playback owner.

This adapter neither plays audio nor acknowledges it. Its voiced timeline only
advances with consumed PCM. Once the owner has externally acknowledged drain,
an explicit wall clock may advance the unvoiced gesture tail. GUI wiring and
physical playback remain separate from this deterministic controller boundary.
"""

from collections.abc import Mapping
from dataclasses import dataclass
import math
from threading import get_ident

from amika.audio.clock import PlaybackClock, PlaybackIdentity, PlaybackResult


class PlaybackMotionError(ValueError):
    """The playback/controller boundary cannot safely accept this operation."""


def _time(value):
    if type(value) not in (int, float):
        raise PlaybackMotionError("A finite nonnegative clock is required.")
    try:
        value = float(value)
    except OverflowError:
        raise PlaybackMotionError("The clock exceeds its limit.") from None
    if not math.isfinite(value) or not 0 <= value <= 1e9:
        raise PlaybackMotionError("The clock exceeds its limit.")
    return value


def _session(value):
    if type(value) is not int or not 1 <= value <= 0x7fffffff:
        raise PlaybackMotionError("A positive model session is required.")
    return value


def _identity(value):
    if type(value) is not PlaybackIdentity:
        raise PlaybackMotionError("A playback identity is required.")
    for name in ("turn_id", "speech_id", "segment_id"):
        item = getattr(value, name)
        if (type(item) is not str or not item or "\0" in item
                or len(item.encode("utf-8")) > 1024):
            raise PlaybackMotionError("Playback identity fields exceed their limits.")
    if (type(value.generation) is not int or not 1 <= value.generation <= 0x7fffffff
            or type(value.mute_revision) is not int or not 0 <= value.mute_revision <= 0x7fffffff):
        raise PlaybackMotionError("Playback identity counters exceed their limits.")
    return value


def _pcm(clock):
    if not isinstance(clock, PlaybackClock):
        raise PlaybackMotionError("The existing PCM playback clock is required.")
    if (type(clock.generation) is not int or not 1 <= clock.generation <= 0x7fffffff
            or type(clock.mute_revision) is not int or not 0 <= clock.mute_revision <= 0x7fffffff):
        raise PlaybackMotionError("The playback clock counters exceed their limits.")
    rate, frames = clock.sample_rate, clock.voice_frames
    if (type(rate) is not int or not 1 <= rate <= 384000
            or type(frames) is not int or not 1 <= frames <= rate * 30):
        raise PlaybackMotionError("The selected PCM segment exceeds its limits.")
    for count in (clock.before_frames, clock.after_frames):
        if type(count) is not int or not 0 <= count <= round(rate * .4):
            raise PlaybackMotionError("Sentence pauses exceed their limits.")
    if (type(clock.processed_frames) is not int
            or not 0 <= clock.processed_frames <= clock.total_frames):
        raise PlaybackMotionError("Consumed PCM frames exceed their limits.")
    return frames / rate


@dataclass(frozen=True)
class PlaybackMotionSample:
    time: float
    voice_position: float
    speaking: bool
    identity: PlaybackIdentity | None


@dataclass
class _Segment:
    identity: PlaybackIdentity
    cue: Mapping
    start: float
    duration: float
    before: int
    rate: int
    frames: int
    after: int
    processed: int = 0
    queued: bool = False


class PlaybackMotionBridge:
    """One thread, one playback clock, and one explicitly selected model session.

    ``begin`` stores an immutable, validated cue; ``sample`` queues it only once
    a voice frame has been consumed. Clock progress never releases ownership.
    ``finish`` consumes the player's already-produced result and retains tails
    across successful same-speech segments. Foreign clocks or old model sessions
    cannot cancel or sample the current owner.
    """

    def __init__(self, speech_controller, banks=None, *, model_session=1):
        self.speech = speech_controller
        self.banks = banks
        self.model_session = _session(model_session)
        self._thread = get_ident()
        self._clock = None
        self._highest_generation = 0
        self._segment = None
        self._timeline = 0.
        self._wall = None
        self._idle_anchor = None
        self._retired = False

    @property
    def retired(self):
        return self._retired

    @property
    def identity(self):
        return None if self._segment is None else self._segment.identity

    def _check(self, wall_time):
        if self._retired or get_ident() != self._thread:
            raise PlaybackMotionError("The bridge is retired or owned by another thread.")
        wall = _time(wall_time)
        if self._wall is not None and wall < self._wall:
            raise PlaybackMotionError("The animation wall clock moved backwards.")
        return wall

    def _accepts(self, clock, model_session):
        return (isinstance(clock, PlaybackClock) and _session(model_session) == self.model_session
                and (self._clock is None or clock is self._clock))

    def _idle_time(self, wall):
        if self._idle_anchor is None:
            return self._timeline
        previous_wall, previous_time = self._idle_anchor
        return _time(previous_time + wall - previous_wall)

    def _cancel_owned(self):
        if self._segment is None:
            return
        failed = False
        for controller in (self.speech, self.banks):
            if controller is None:
                continue
            try:
                controller.cancel(self._segment.identity.speech_id)
            except Exception:
                failed = True
        if failed:
            self._retired = True
            raise PlaybackMotionError("A controller failed to cancel its owned speech.")

    def _clear(self, wall):
        self._segment = None
        self._idle_anchor = (wall, self._timeline)
        self._wall = wall

    def begin(self, clock, identity, cue_metadata, *, model_session, wall_time):
        """Admit a current segment without starting gestures before playback."""
        if not self._accepts(clock, model_session):
            return False
        wall = self._check(wall_time)
        identity = _identity(identity)
        if (not isinstance(clock, PlaybackClock) or not clock.current(identity)
                or clock.generation != identity.generation
                or identity.generation <= self._highest_generation):
            return False
        duration = _pcm(clock)
        if not isinstance(cue_metadata, Mapping):
            raise PlaybackMotionError("Cue metadata must be a mapping.")
        allowed = {"turnId", "speechId", "segmentId", "stage", "partId", "register",
            "emotion", "rhythm", "startAt", "endAt"}
        if any(type(key) is not str or key not in allowed for key in cue_metadata):
            raise PlaybackMotionError("Cue metadata contains unsupported fields.")
        start = self._idle_time(wall) if self._segment is None else self._timeline
        end = _time(start + duration)
        expected = {"turnId": identity.turn_id, "speechId": identity.speech_id,
            "segmentId": identity.segment_id, "startAt": start, "endAt": end}
        for key in ("startAt", "endAt"):
            if key in cue_metadata:
                _time(cue_metadata[key])
        if any(key in cue_metadata and cue_metadata[key] != value
                for key, value in expected.items()):
            raise PlaybackMotionError("Cue metadata disagrees with its playback owner.")
        from .speech_motion import SpeechMotionError, validate_speech_cue
        try:
            cue = validate_speech_cue({**cue_metadata, **expected})
        except (SpeechMotionError, TypeError, ValueError):
            raise PlaybackMotionError("Cue metadata cannot be admitted.") from None
        # All admission is complete before replacing or touching any controller.
        self._cancel_owned()
        self._clock = clock
        self._highest_generation = identity.generation
        self._timeline = start
        self._segment = _Segment(identity, cue, start, duration,
            clock.before_frames, clock.sample_rate, clock.voice_frames, clock.after_frames)
        self._idle_anchor = None
        self._wall = wall
        return True

    def _queue(self):
        segment = self._segment
        try:
            if self.speech.queue(segment.cue) is not True:
                raise PlaybackMotionError("The speech controller rejected its admitted cue.")
            if self.banks is not None and self.banks.queue(segment.cue) is not True:
                raise PlaybackMotionError("The bank controller rejected its admitted cue.")
        except Exception:
            self._retired = True
            self._cancel_owned()
            raise PlaybackMotionError("The admitted cue could not be queued atomically.") from None
        segment.queued = True

    def sample(self, clock, identity=None, *, model_session, wall_time):
        """Return consumed progress; callbacks should supply their full token.

        A GUI frame may omit ``identity`` to read the current bound owner. A
        device callback supplies its token so a stale callback cannot queue a
        replacement's cue. Stale-session/token samples return None.
        """
        if not self._accepts(clock, model_session):
            return None
        segment = self._segment
        if identity is not None and (segment is None or identity != segment.identity):
            return None
        wall = self._check(wall_time)
        if segment is None:
            self._timeline = self._idle_time(wall)
            self._idle_anchor = (wall, self._timeline)
            self._wall = wall
            return PlaybackMotionSample(self._timeline, 0., False, None)
        if (not clock.current(segment.identity)
                or clock.generation != segment.identity.generation):
            # An acknowledged clock awaits its external result. It must never
            # queue a previously unseen cue merely because audio has finished.
            if self._acknowledged(clock, segment):
                self._timeline = segment.start + segment.duration
                self._wall = wall
                return PlaybackMotionSample(self._timeline, segment.duration, False,
                    segment.identity)
            self._cancel_owned()
            self._clear(wall)
            return PlaybackMotionSample(self._timeline, 0., False, None)
        _pcm(clock)
        if ((clock.before_frames, clock.sample_rate, clock.voice_frames, clock.after_frames)
                != (segment.before, segment.rate, segment.frames, segment.after)
                or clock.processed_frames < segment.processed):
            raise PlaybackMotionError("The owned PCM shape or consumed clock changed.")
        processed = clock.processed_frames
        voice_frames = min(segment.frames, max(0, processed - segment.before))
        position = voice_frames / segment.rate
        if voice_frames > 0 and not segment.queued:
            self._queue()
        self._timeline = segment.start + position
        segment.processed = processed
        self._wall = wall
        return PlaybackMotionSample(self._timeline, position,
            0 < voice_frames < segment.frames, segment.identity)

    @staticmethod
    def _acknowledged(clock, segment):
        token = segment.identity
        try:
            _pcm(clock)
        except PlaybackMotionError:
            return False
        return (clock.identity is None and clock.generation == token.generation
            and clock.mute_revision == token.mute_revision
            and (clock.before_frames, clock.sample_rate, clock.voice_frames, clock.after_frames)
                == (segment.before, segment.rate, segment.frames, segment.after)
            and clock.processed_frames == clock.total_frames
            and clock._generation_ended is True and clock._drained is True)

    def finish(self, clock, result, *, model_session, wall_time):
        """Consume a result from the player; never call clock.acknowledge()."""
        if not self._accepts(clock, model_session):
            return False
        segment = self._segment
        if (type(result) is not PlaybackResult or segment is None
                or result.identity != segment.identity or type(result.played) is not bool):
            return False
        wall = self._check(wall_time)
        if result.played:
            if result.reason != "played" or not self._acknowledged(clock, segment):
                return False
            self._timeline = segment.start + segment.duration
        else:
            if (clock.current(segment.identity) or type(clock.generation) is not int
                    or clock.generation <= segment.identity.generation):
                return False
            self._cancel_owned()
        self._clear(wall)
        return True

    def cancel(self, clock, identity, *, model_session, wall_time):
        """Cancel matching animation ownership without touching the audio owner."""
        if (not self._accepts(clock, model_session) or self._segment is None
                or identity != self._segment.identity):
            return False
        wall = self._check(wall_time)
        self._cancel_owned()
        self._clear(wall)
        return True

    def switch_model(self, new_session, *, wall_time):
        """Reset old controllers and retain the playback generation fence."""
        wall = self._check(wall_time)
        new_session = _session(new_session)
        if new_session <= self.model_session:
            raise PlaybackMotionError("Replacement model sessions must advance.")
        failed = False
        for controller in (self.speech, self.banks):
            if controller is None:
                continue
            try:
                controller.reset()
            except Exception:
                failed = True
        if failed:
            self._retired = True
            raise PlaybackMotionError("A controller failed to reset for model replacement.")
        self.model_session = new_session
        self._clear(wall)
