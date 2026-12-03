"""Bounded consumed-PCM events between the audio owner and avatar child.

The renderer clock is a mirror of explicit device-owner snapshots. It cannot
acknowledge playback or infer consumed frames from a deadline or wall clock.
"""

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
import json
import math
import re
from threading import current_thread
from types import MappingProxyType

from amika.audio.clock import PlaybackClock, PlaybackIdentity, PlaybackResult
from .playback_motion import PlaybackMotionBridge, PlaybackMotionError, progressive_cue
from .speech_motion import SpeechMotionError, energy_at, validate_speech_cue


MAX_PLAYBACK_EVENT_BYTES = 256 * 1024
MAX_RHYTHM_BINS = 4096
MAX_RHYTHM_EVENTS = 2048
MAX_COUNTER = 0x7fffffff


class PlaybackEventError(ValueError):
    """An event cannot preserve the selected playback owner."""


def _integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise PlaybackEventError("Playback counters exceed their limits.")
    return value


def _time(value):
    if type(value) not in (int, float):
        raise PlaybackEventError("A finite animation wall clock is required.")
    try:
        value = float(value)
    except OverflowError:
        raise PlaybackEventError("Animation time exceeds its limits.") from None
    if not math.isfinite(value) or not 0 <= value <= 1e9:
        raise PlaybackEventError("Animation time exceeds its limits.")
    return value


def _identity(value):
    if type(value) is PlaybackIdentity:
        value = asdict(value)
    keys = {"turn_id", "speech_id", "segment_id", "mute_revision", "generation"}
    if not isinstance(value, Mapping) or set(value) != keys:
        raise PlaybackEventError("A complete playback identity is required.")
    for field in ("turn_id", "speech_id", "segment_id"):
        item = value[field]
        if type(item) is not str or not item or len(item) > 256 or "\0" in item:
            raise PlaybackEventError("Playback identity fields exceed their limits.")
        try:
            if len(item.encode("utf-8")) > 1024:
                raise PlaybackEventError("Playback identity fields exceed their limits.")
        except UnicodeError:
            raise PlaybackEventError("Playback identity encoding is invalid.") from None
    _integer(value["generation"], 1, MAX_COUNTER)
    _integer(value["mute_revision"], 0, MAX_COUNTER)
    return PlaybackIdentity(**value)


def _reason(value):
    if type(value) is not str or re.fullmatch(r"[A-Za-z0-9_.:-]{1,64}", value) is None:
        raise PlaybackEventError("Playback reasons require a bounded code.")
    return value


@dataclass(frozen=True)
class PlaybackClockSnapshot:
    generation: int
    mute_revision: int
    sample_rate: int
    voice_frames: int
    before_frames: int
    after_frames: int
    processed_frames: int
    generation_ended: bool
    drained: bool
    owned: bool

    @property
    def total_frames(self):
        return self.before_frames + self.voice_frames + self.after_frames

    @property
    def shape(self):
        return self.sample_rate, self.voice_frames, self.before_frames, self.after_frames


@dataclass(frozen=True)
class PlaybackEvent:
    operation: str
    model_session: int
    sequence: int
    identity: PlaybackIdentity
    clock: PlaybackClockSnapshot
    cue: Mapping | None = None
    played: bool | None = None
    reason: str | None = None
    progressive: bool = False
    mouth_level: float | None = None


def _snapshot(value, identity, *, progressive=False):
    if type(value) is PlaybackClockSnapshot:
        value = asdict(value)
    fields = set(PlaybackClockSnapshot.__dataclass_fields__)
    if not isinstance(value, Mapping) or set(value) != fields:
        raise PlaybackEventError("A complete PCM clock snapshot is required.")
    _integer(value["generation"], identity.generation, MAX_COUNTER)
    _integer(value["mute_revision"], identity.mute_revision, MAX_COUNTER)
    rate = _integer(value["sample_rate"], 1, 384000)
    for name in ("generation_ended", "drained", "owned"):
        if type(value[name]) is not bool:
            raise PlaybackEventError("PCM clock flags must be booleans.")
    open_stream = progressive and not value["generation_ended"]
    _integer(value["voice_frames"], 0 if open_stream else 1, rate * 30)
    _integer(value["before_frames"], 0, round(rate * .4))
    _integer(value["after_frames"], 0, round(rate * .4))
    total = value["voice_frames"] + value["before_frames"] + value["after_frames"]
    _integer(value["processed_frames"], 0, total - value["after_frames"] if open_stream else total)
    if value["drained"] and (open_stream or value["processed_frames"] != total):
        raise PlaybackEventError("Drain cannot precede the final PCM frame.")
    if value["owned"] and (value["generation"] != identity.generation
            or value["mute_revision"] != identity.mute_revision):
        raise PlaybackEventError("The clock owner differs from the event token.")
    return PlaybackClockSnapshot(**value)


def _sequence(value, maximum):
    if (not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray))
            or len(value) > maximum):
        raise PlaybackEventError("Prepared rhythm exceeds its bounded packet limit.")
    return value


def _cue(value, identity, clock):
    allowed = {"emotion", "rhythm", "stage", "partId", "register",
        "turnId", "speechId", "segmentId"}
    if not isinstance(value, Mapping) or set(value) - allowed:
        raise PlaybackEventError("Cue metadata contains unsupported fields.")
    expected = {"turnId": identity.turn_id, "speechId": identity.speech_id,
        "segmentId": identity.segment_id}
    if any(key in value and value[key] != item for key, item in expected.items()):
        raise PlaybackEventError("Cue metadata differs from its playback owner.")
    rhythm = value.get("rhythm")
    if not isinstance(rhythm, Mapping):
        raise PlaybackEventError("Prepared rhythm metadata is required.")
    _sequence(rhythm.get("envelope"), MAX_RHYTHM_BINS)
    _sequence(rhythm.get("events", ()), MAX_RHYTHM_EVENTS)
    try:
        admitted = validate_speech_cue({**value, **expected, "startAt": 0,
            "endAt": clock.voice_frames / clock.sample_rate})
    except (SpeechMotionError, TypeError, ValueError, OverflowError):
        raise PlaybackEventError("Prepared cue metadata cannot be admitted.") from None
    if len(admitted["rhythm"]["envelope"]) * admitted["rhythm"]["step"] > 31:
        raise PlaybackEventError("Prepared rhythm exceeds the PCM segment limit.")
    # The child bridge owns its continuous speech timeline; parent absolute
    # start/end values must not replace its consumed-PCM position.
    return MappingProxyType({key: item for key, item in admitted.items()
        if key not in {"startAt", "endAt", "turnId", "speechId", "segmentId"}})


def _plain(value):
    if isinstance(value, Mapping):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_plain(item) for item in value]
    return value


def _wire(event):
    value = {"version": 2 if event.progressive else 1, "operation": event.operation,
        "model_session": event.model_session,
        "sequence": event.sequence, "identity": asdict(event.identity), "clock": asdict(event.clock)}
    if event.operation == "begin":
        value["cue"] = _plain(event.cue)
    elif event.operation == "finish":
        value.update(played=event.played, reason=event.reason)
    elif event.operation == "cancel":
        value["reason"] = event.reason
    elif event.progressive and event.operation == "position":
        value["mouth_level"] = event.mouth_level
    return value


def validate_playback_event(value):
    """Return owned immutable event data before touching any clock/controller."""
    if type(value) is PlaybackEvent:
        try:
            if (type(value.progressive) is not bool or value.mouth_level is not None
                    and not (value.progressive and value.operation == "position")):
                raise PlaybackEventError("Unsupported progressive playback fields.")
            value = _wire(value)
        except (TypeError, ValueError, UnicodeError, RecursionError):
            raise PlaybackEventError("Playback DTO cannot be serialized safely.") from None
    if not isinstance(value, Mapping):
        raise PlaybackEventError("A playback event mapping is required.")
    version = value.get("version")
    if type(version) is not int or version not in (1, 2):
        raise PlaybackEventError("Unsupported playback event fields/version.")
    progressive = version == 2
    operation = value.get("operation")
    fields = {"version", "operation", "model_session", "sequence", "identity", "clock"}
    if operation == "begin":
        fields.add("cue")
    elif operation == "finish":
        fields.update(("played", "reason"))
    elif operation == "cancel":
        fields.add("reason")
    elif operation == "position":
        if progressive:
            fields.add("mouth_level")
    else:
        raise PlaybackEventError("Unsupported playback event operation.")
    if set(value) != fields:
        raise PlaybackEventError("Unsupported playback event fields/version.")
    session = _integer(value["model_session"], 1, MAX_COUNTER)
    sequence = _integer(value["sequence"], 1, MAX_COUNTER)
    identity = _identity(value["identity"])
    clock = _snapshot(value["clock"], identity, progressive=progressive)
    cue = mouth_level = None
    played = reason = None
    if operation in ("begin", "position"):
        if not clock.owned:
            raise PlaybackEventError("Playback progress requires the current PCM owner.")
        if operation == "begin":
            if progressive:
                try:
                    cue = progressive_cue(value["cue"], identity)
                except PlaybackMotionError as error:
                    raise PlaybackEventError(str(error)) from None
            else:
                cue = _cue(value["cue"], identity, clock)
        elif progressive:
            mouth_level = _time(value["mouth_level"])
            if mouth_level > 1:
                raise PlaybackEventError("Progressive mouth level must be normalized.")
    elif operation == "finish":
        played, reason = value["played"], _reason(value["reason"])
        if type(played) is not bool or clock.owned:
            raise PlaybackEventError("Playback finish requires a released PCM owner.")
        if played:
            if (reason != "played" or clock.generation != identity.generation
                    or clock.mute_revision != identity.mute_revision
                    or clock.processed_frames != clock.total_frames
                    or not clock.generation_ended or not clock.drained):
                raise PlaybackEventError("Successful finish requires the external final drain result.")
        elif clock.generation <= identity.generation:
            raise PlaybackEventError("Failed playback requires actual generation invalidation.")
    else:
        reason = _reason(value["reason"])
    event = PlaybackEvent(operation, session, sequence, identity, clock, cue, played, reason,
                          progressive, mouth_level)
    try:
        raw = json.dumps(_wire(event), allow_nan=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError, UnicodeError, RecursionError):
        raise PlaybackEventError("Playback event cannot be serialized safely.") from None
    if not 1 <= len(raw) <= MAX_PLAYBACK_EVENT_BYTES:
        raise PlaybackEventError("Playback event exceeds its packet budget.")
    return event


def event_to_wire(event):
    """Produce a fresh JSON-compatible packet from admitted event data."""
    return _wire(validate_playback_event(event))


def clock_snapshot(clock, identity):
    """Capture the current audio-owner state; foreign owners cannot be relayed."""
    identity = _identity(identity)
    if not isinstance(clock, PlaybackClock) or clock.identity not in (None, identity):
        raise PlaybackEventError("The event does not belong to this playback clock.")
    return _snapshot({"generation": clock.generation, "mute_revision": clock.mute_revision,
        "sample_rate": clock.sample_rate, "voice_frames": clock.voice_frames,
        "before_frames": clock.before_frames, "after_frames": clock.after_frames,
        "processed_frames": clock.processed_frames, "generation_ended": clock._generation_ended,
        "drained": clock._drained, "owned": clock.current(identity)}, identity,
        progressive=clock.progressive)


def playback_event(operation, clock, identity, *, model_session, sequence,
                   cue=None, result=None, reason="avatar_detached", progressive=False,
                   mouth_level=None):
    """Build one event from the existing player clock without acknowledging it."""
    identity = _identity(identity)
    snapshot = clock_snapshot(clock, identity)
    if type(progressive) is not bool or progressive != clock.progressive:
        raise PlaybackEventError("Playback event mode differs from the device clock.")
    value = {"version": 2 if progressive else 1, "operation": operation,
             "model_session": model_session, "sequence": sequence, "identity": asdict(identity),
             "clock": asdict(snapshot)}
    if operation == "begin":
        value["cue"] = cue
    elif operation == "finish":
        if type(result) is not PlaybackResult or result.identity != identity:
            raise PlaybackEventError("The external playback result differs from its token.")
        value.update(played=result.played, reason=result.reason)
    elif operation == "cancel":
        value["reason"] = reason
    if mouth_level is not None or (progressive and operation == "position"):
        value["mouth_level"] = mouth_level
    return validate_playback_event(value)


@dataclass(frozen=True)
class PlaybackAvatarSample:
    time: float
    voice_position: float
    speaking: bool
    identity: PlaybackIdentity | None
    mouth_level: float
    emotion: str = "netral"


class PlaybackEventMirror:
    """One child-owned clock/bridge, advanced only by admitted owner snapshots."""

    def __init__(self, speech_controller, banks=None, *, model_session=1):
        self.model_session = _integer(model_session, 1, MAX_COUNTER)
        self.clock = PlaybackClock()
        self.bridge = PlaybackMotionBridge(speech_controller, banks, model_session=model_session)
        self._thread = current_thread()
        self._active = None
        self._shape = None
        self._cue = None
        self._mouth_level = 0.
        self._sequence = self._highest_generation = self._highest_mute = 0
        self._wall = None
        self._retired = False
        self._closed = False

    @property
    def retired(self):
        return self._retired or self.bridge.retired

    @property
    def identity(self):
        return self._active

    def _check(self, wall_time):
        if self.retired or current_thread() is not self._thread:
            raise PlaybackEventError("The playback mirror is retired or belongs to another thread.")
        wall = _time(wall_time)
        if self._wall is not None and wall < self._wall:
            raise PlaybackEventError("Animation wall time cannot move backwards.")
        return wall

    def _copy_clock(self, snapshot, identity, progressive):
        clock = self.clock
        for field in ("generation", "mute_revision", "sample_rate", "voice_frames",
                "before_frames", "after_frames", "processed_frames"):
            setattr(clock, field, getattr(snapshot, field))
        clock.identity = identity if snapshot.owned else None
        clock.progressive = progressive
        clock._generation_ended = snapshot.generation_ended
        clock._drained = snapshot.drained

    def _shape_matches(self, event):
        if event.progressive != self.clock.progressive:
            return False
        if not event.progressive:
            return event.clock.shape == self._shape
        current, incoming = self.clock, event.clock
        return ((incoming.sample_rate, incoming.before_frames, incoming.after_frames)
                == (current.sample_rate, current.before_frames, current.after_frames)
                and (incoming.voice_frames == current.voice_frames if current._generation_ended
                     else incoming.voice_frames >= current.voice_frames))

    def handle(self, value, *, wall_time):
        event = validate_playback_event(value)
        if event.model_session != self.model_session or event.sequence <= self._sequence:
            return False
        wall = self._check(wall_time)
        if event.operation == "begin":
            if (event.identity.generation <= self._highest_generation
                    or event.identity.mute_revision < self._highest_mute):
                return False
        elif self._active != event.identity:
            return False
        elif not self._shape_matches(event) or event.clock.processed_frames < self.clock.processed_frames:
            raise PlaybackEventError("The selected PCM shape or consumed position changed.")
        elif ((self.clock._generation_ended and not event.clock.generation_ended)
                or (self.clock._drained and not event.clock.drained)):
            raise PlaybackEventError("PCM completion flags cannot move backwards.")
        try:
            self._copy_clock(event.clock, event.identity, event.progressive)
            if event.operation == "begin":
                accepted = self.bridge.begin(self.clock, event.identity, event.cue,
                    model_session=self.model_session, wall_time=wall)
                if accepted:
                    self._active, self._shape, self._cue = event.identity, event.clock.shape, event.cue
            elif event.operation == "position":
                # Schedule progressive pose windows on render frames. Audio
                # IPC can keep advancing while the avatar surface is hidden.
                accepted = self.bridge.sample(self.clock, event.identity,
                    model_session=self.model_session, wall_time=wall, queue_cue=not event.progressive) is not None
            elif event.operation == "finish":
                accepted = self.bridge.finish(self.clock,
                    PlaybackResult(event.identity, event.played, event.reason),
                    model_session=self.model_session, wall_time=wall)
                if accepted:
                    self._active = self._shape = self._cue = None
            else:
                accepted = self.bridge.cancel(self.clock, event.identity,
                    model_session=self.model_session, wall_time=wall)
                if accepted:
                    self._active = self._shape = self._cue = None
        except Exception:
            self._retired = True
            raise
        if not accepted:
            self._retired = True
            raise PlaybackEventError("An admitted owner event could not be applied.")
        self._highest_generation = max(self._highest_generation, event.clock.generation)
        self._highest_mute = max(self._highest_mute, event.clock.mute_revision)
        self._sequence, self._wall = event.sequence, wall
        self._mouth_level = event.mouth_level if event.mouth_level is not None else 0.
        return True

    def sample(self, *, wall_time):
        wall = self._check(wall_time)
        try:
            result = self.bridge.sample(self.clock, model_session=self.model_session, wall_time=wall,
                voice_level=self._mouth_level)
        except Exception:
            self._retired = True
            raise
        cue = self._cue if result.speaking else None
        mouth = 0.
        if cue is not None:
            if not self.clock.progressive:
                mouth = energy_at(cue["rhythm"], result.voice_position)
            elif self.clock.processed_frames < self.clock.before_frames + self.clock.voice_frames:
                mouth = self._mouth_level
        emotion = cue["emotion"] if cue is not None else "netral"
        self._wall = wall
        return PlaybackAvatarSample(result.time, result.voice_position, result.speaking,
            result.identity, min(1., max(0., mouth)), emotion)

    def close(self, *, wall_time):
        if current_thread() is not self._thread:
            raise PlaybackEventError("The playback mirror belongs to another thread.")
        if self._closed:
            return
        wall = _time(wall_time)
        if self._wall is not None and wall < self._wall:
            raise PlaybackEventError("Animation wall time cannot move backwards.")
        try:
            if self._active is not None and not self.bridge.retired:
                self.bridge.cancel(self.clock, self._active,
                    model_session=self.model_session, wall_time=wall)
        finally:
            self._active = self._shape = self._cue = None
            self._wall, self._retired, self._closed = wall, True, True
