"""Speech acknowledgment follows consumed PCM frames, including silent pauses."""

from dataclasses import dataclass
from math import isfinite


def pause_frames(milliseconds: float, sample_rate: int) -> int:
    """Match the reference 0..400 ms pause limit without accepting NaN."""
    value = float(milliseconds)
    if not isfinite(value):
        value = 0.0
    return round(min(400.0, max(0.0, value)) * sample_rate / 1000)


@dataclass(frozen=True)
class PlaybackIdentity:
    turn_id: str
    speech_id: str
    segment_id: str
    mute_revision: int
    generation: int


@dataclass(frozen=True)
class PlaybackResult:
    identity: PlaybackIdentity
    played: bool
    reason: str


class PlaybackClock:
    """One owner and one playback device clock; generation completion is separate.

    The sink must supply processed frames and signal its final drain. Merely
    receiving all encoded audio, decoding it, or reaching a wall-clock deadline
    cannot acknowledge speech. A stopped/failed device must call invalidate().
    """

    def __init__(self) -> None:
        self.generation = 0
        self.mute_revision = 0
        self.identity: PlaybackIdentity | None = None
        self.sample_rate = 0
        self.voice_frames = 0
        self.before_frames = 0
        self.after_frames = 0
        self.processed_frames = 0
        self._generation_ended = False
        self._drained = False

    def begin(
        self,
        turn_id: str,
        speech_id: str,
        segment_id: str,
        *,
        sample_rate: int,
        voice_frames: int,
        pause_before_ms: float = 0,
        pause_after_ms: float = 0,
    ) -> PlaybackIdentity:
        if self.identity is not None:
            raise RuntimeError("playback is already owned")
        if not all((turn_id, speech_id, segment_id)):
            raise ValueError("playback identities are required")
        if (
            type(sample_rate) is not int
            or type(voice_frames) is not int
            or sample_rate <= 0
            or voice_frames <= 0
        ):
            raise ValueError("positive PCM length and sample rate are required")
        self.generation += 1
        self.identity = PlaybackIdentity(
            turn_id,
            speech_id,
            segment_id,
            self.mute_revision,
            self.generation,
        )
        self.sample_rate = sample_rate
        self.voice_frames = voice_frames
        self.before_frames = pause_frames(pause_before_ms, sample_rate)
        self.after_frames = pause_frames(pause_after_ms, sample_rate)
        self.processed_frames = 0
        self._generation_ended = False
        self._drained = False
        return self.identity

    @property
    def total_frames(self) -> int:
        return self.before_frames + self.voice_frames + self.after_frames

    @property
    def voice_position_seconds(self) -> float:
        if not self.sample_rate:
            return 0.0
        return (
            min(self.voice_frames, max(0, self.processed_frames - self.before_frames))
            / self.sample_rate
        )

    def current(self, identity: PlaybackIdentity) -> bool:
        return identity == self.identity and identity.mute_revision == self.mute_revision

    def advance(
        self, identity: PlaybackIdentity, processed_frames: int, *, drained: bool = False
    ) -> bool:
        if not self.current(identity):
            return False
        if type(processed_frames) is not int:
            raise ValueError("playback frames must be an integer")
        if processed_frames < self.processed_frames:
            raise ValueError("playback clock moved backwards")
        self.processed_frames = min(self.total_frames, processed_frames)
        self._drained = self._drained or (drained and self.processed_frames == self.total_frames)
        return True

    def generation_ended(self, identity: PlaybackIdentity) -> bool:
        if not self.current(identity):
            return False
        self._generation_ended = True
        return True

    def acknowledge(self, identity: PlaybackIdentity) -> PlaybackResult | None:
        if not self.current(identity):
            return None
        if not (
            self._generation_ended and self._drained and self.processed_frames == self.total_frames
        ):
            return None
        self.identity = None
        return PlaybackResult(identity, True, "played")

    def invalidate(self, reason: str, *, muted: bool = False) -> PlaybackResult | None:
        self.generation += 1
        if muted:
            self.mute_revision += 1
        identity, self.identity = self.identity, None
        return PlaybackResult(identity, False, reason) if identity is not None else None
