"""Bounded native PCM VAD and echo-cancelled proactive interruption gates."""

from array import array
from dataclasses import dataclass, field
import math
import sys


SAMPLE_RATE = 16000
FRAME_BYTES = 2
MAX_PACKET_BYTES = 4096
MAX_COUNTER = 0x7fffffff


def _finite(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _parameter(value, low, high):
    if not _finite(value) or not low <= value <= high:
        raise ValueError('Voice detection parameters exceed their finite bounds.')
    return float(value)


class ProactiveVoiceGate:
    """Match sustained above-threshold samples without recognizing speech."""

    def __init__(self, *, duration_ms=200, threshold_gain=1.5, max_sample_gap_ms=100):
        self.duration_ms = _parameter(duration_ms, 0, 60000)
        self.threshold_gain = _parameter(threshold_gain, 0, 100)
        self.max_sample_gap_ms = _parameter(max_sample_gap_ms, 0, 30000)
        self.reset()

    def reset(self):
        self.since = self.last_sample_at = None

    def sample(self, *, active=False, muted=False, rms, now, threshold=.055):
        if (active is not True or muted is not False or not _finite(rms)
                or not _finite(now) or not _finite(threshold)
                or rms <= threshold * self.threshold_gain):
            self.reset()
            return False
        if (self.since is None or now < self.last_sample_at
                or now - self.last_sample_at > self.max_sample_gap_ms):
            self.since = now
        self.last_sample_at = now
        if now - self.since < self.duration_ms:
            return False
        self.reset()
        return True


@dataclass(frozen=True)
class VadEvent:
    kind: str
    pcm: bytes = field(repr=False)
    duration_ms: float
    id: int
    generation: int
    reason: str | None = None

    @property
    def segment_id(self):
        return self.id


class NativeVad:
    """One bounded 16 kHz mono PCM16 segment, never synthesized gap/silence PCM.

    The caller supplies observed capture timestamps in milliseconds. Silence,
    continuity and interruption gates use those observations; published duration
    and the minimum segment threshold use only the captured sample count.
    """

    def __init__(self, *, start=.055, stop=.035, silence_ms=900, min_segment_ms=400,
                 max_segment_ms=30000, max_gap_ms=100):
        self.start_threshold = _parameter(start, 0, 1)
        self.stop_threshold = _parameter(stop, 0, self.start_threshold)
        self.silence_ms = _parameter(silence_ms, 0, 30000)
        self.min_segment_ms = _parameter(min_segment_ms, 0, 30000)
        self.max_segment_ms = _parameter(max_segment_ms, max(1, self.min_segment_ms), 30000)
        self.max_gap_ms = _parameter(max_gap_ms, 0, 30000)
        self.min_pcm_bytes = math.ceil(self.min_segment_ms * SAMPLE_RATE / 1000) * FRAME_BYTES
        self.max_pcm_bytes = math.floor(self.max_segment_ms * SAMPLE_RATE / 1000) * FRAME_BYTES
        self.gate = ProactiveVoiceGate(max_sample_gap_ms=self.max_gap_ms)
        self.speaking = False
        self.id = self.generation = 0
        self._pcm = bytearray()
        self._last_at = self._started_at = self._silence_at = None

    @property
    def buffered_bytes(self):
        return len(self._pcm)

    def _event(self, kind, *, pcm=b'', reason=None):
        return VadEvent(kind, pcm, len(pcm) * 1000 / (SAMPLE_RATE * FRAME_BYTES),
            self.id, self.generation, reason)

    def _clear(self):
        self.speaking = False
        self._pcm.clear()
        self._last_at = self._started_at = self._silence_at = None
        self.gate.reset()

    def _cancel(self, reason):
        events = ()
        if self.speaking:
            events = (VadEvent('cancel', b'', len(self._pcm) * 1000 / (SAMPLE_RATE * FRAME_BYTES),
                self.id, self.generation, reason),)
        self._clear()
        return events

    def reset(self):
        return self._cancel('reset')

    def finish(self):
        """Finalize only after the caller verifies a clean native capture epoch.

        This uses captured samples already owned here and adds no tail silence.
        An invalid/cancelled capture must use reset instead.
        """
        if not self.speaking:
            self._clear()
            return ()
        return self._finish('capture_complete')

    def _begin(self, now, *, interrupted=False):
        if self.id >= MAX_COUNTER or self.generation >= MAX_COUNTER:
            self._clear()
            raise ValueError('The voice segment identity budget is exhausted.')
        self.id += 1
        self.generation += 1
        self.speaking = True
        self._started_at, self._silence_at = now, None
        self._pcm.clear()
        events = (self._event('start'),)
        if interrupted:
            events = (self._event('interrupt'), *events)
        return events

    def _finish(self, reason):
        if len(self._pcm) < self.min_pcm_bytes:
            return self._cancel('short_segment')
        event = self._event('segment', pcm=bytes(self._pcm), reason=reason)
        self._clear()
        return (event,)

    @staticmethod
    def _rms(pcm):
        samples = array('h')
        samples.frombytes(pcm)
        if sys.byteorder != 'little':
            samples.byteswap()
        return math.sqrt(sum(value * value for value in samples) / len(samples)) / 32768

    def feed(self, pcm, now, *, mode='idle', muted=False, echo_cancelled=False):
        if type(pcm) is bytes and len(pcm) > MAX_PACKET_BYTES:
            raise ValueError('A capture packet exceeds the native VAD limit.')
        if (type(pcm) is not bytes or not pcm or len(pcm) % FRAME_BYTES
                or not _finite(now) or now < 0 or type(mode) is not str or mode not in ('idle', 'proactive', 'blocked')
                or type(muted) is not bool or type(echo_cancelled) is not bool):
            return self._cancel('invalid_frame')
        if muted or mode == 'blocked':
            return self._cancel('muted' if muted else 'turn_blocked')
        if mode == 'proactive' and not echo_cancelled:
            return self._cancel('echo_cancellation_unavailable')
        if self._last_at is not None:
            if now < self._last_at:
                return self._cancel('clock_reversed')
            if now - self._last_at > self.max_gap_ms:
                return self._cancel('capture_gap')
        level = self._rms(pcm)
        events = ()
        if not self.speaking:
            if mode == 'proactive':
                if not self.gate.sample(active=True, rms=level, now=now, threshold=self.start_threshold):
                    self._last_at = now
                    return ()
                events = self._begin(now, interrupted=True)
            else:
                self.gate.reset()
                if level <= self.start_threshold:
                    self._last_at = now
                    return ()
                events = self._begin(now)
        else:
            self.gate.reset()
        self._last_at = now
        remaining = self.max_pcm_bytes - len(self._pcm)
        self._pcm.extend(pcm[:remaining])
        if len(self._pcm) == self.max_pcm_bytes or now - self._started_at >= self.max_segment_ms:
            return (*events, *self._finish('maximum_duration'))
        if level > self.stop_threshold:
            self._silence_at = None
        elif self._silence_at is None:
            self._silence_at = now
        elif now - self._silence_at > self.silence_ms:
            return (*events, *self._finish('silence'))
        return events
