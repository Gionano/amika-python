"""Pure newest-frame scheduling, source retirement and verified visual freshness."""

from dataclasses import dataclass, field, replace
import time

from .contracts import (MAX_DESCRIPTION_BYTES, SOURCES, VisionSignature, finite,
                        valid_counter, valid_frame, valid_identity)
from .vision_signature import compare_signatures


@dataclass(frozen=True)
class VisionObservation:
    description: str
    signature: VisionSignature = field(repr=False)
    captured_at_ms: float
    generated_at_ms: float
    verified_at_ms: float
    prompt_version: int


def _bounded(value, low, high):
    if not finite(value) or not low <= value <= high:
        raise ValueError('Vision scheduling settings must stay within finite bounds.')
    return float(value)


class ContinuousVisionSource:
    def __init__(self, source, *, clock=None, freshness_ms=5000,
                 min_inference_interval_ms=2000, change_threshold=None):
        if source not in SOURCES or clock is not None and not callable(clock):
            raise ValueError('A native source and monotonic millisecond clock are required.')
        self.source = source
        self.clock = clock or (lambda: time.monotonic() * 1000)
        self.freshness_ms = _bounded(freshness_ms, 1000, 5000)
        self.min_inference_interval_ms = _bounded(min_inference_interval_ms, 2000, 30000)
        self.change_threshold = _bounded(change_threshold if change_threshold is not None
                                         else 3 if source == 'screen' else 5, .001, 255)
        self.active = False
        self.session_id = None
        self.generation = 0
        self._last_active_generation = -1
        self.last_sequence = -1
        self.latest = self.accepted = self.recent = self.pending = self.inflight = None
        self.last_inference_at_ms = None
        self.last_score = None
        self.prompt_version = 0
        self._inflight_prompt_version = None
        self._inflight_completed = False
        self.stats = {name: 0 for name in ('captured', 'inferred', 'unchanged', 'rate_limited',
                                          'superseded', 'rejected', 'expired', 'errors')}

    def _now(self):
        value = self.clock()
        return float(value) if finite(value) and value >= 0 else None

    def set_status(self, active, session_id=None, generation=None):
        if type(active) is not bool:
            return False
        if active:
            if not valid_identity(session_id):
                return False
            if generation is None:
                generation = self.generation + 1
            if not valid_counter(generation):
                return False
            if self.active and (session_id, generation) == (self.session_id, self.generation):
                return True
            if generation <= self._last_active_generation:
                return False
        elif ((session_id is not None and session_id != self.session_id)
              or (generation is not None and generation != self.generation)):
            return False
        elif not self.active:
            return True
        self.active = active
        self.session_id = session_id if active else None
        self.generation = generation if active else self.generation + 1
        if active:
            self._last_active_generation = generation
        self.last_sequence = -1
        self.latest = self.accepted = self.recent = self.pending = None
        self.last_inference_at_ms = self.last_score = None
        # Actual provider cleanup remains represented by inflight until finish.
        return True

    def is_fresh(self, frame=None):
        frame = self.latest if frame is None else frame
        now = self._now()
        return bool(valid_frame(frame) and now is not None
                    and 0 <= now - frame.captured_at_ms <= self.freshness_ms)

    def _current(self, frame):
        return (self.active and valid_frame(frame) and frame.source == self.source
                and (frame.session_id, frame.generation) == (self.session_id, self.generation))

    def comparison(self, signature):
        return compare_signatures(self.accepted.signature if self.accepted else None,
                                  signature, self.source, self.change_threshold)

    def offer(self, frame):
        if (not self._current(frame) or frame.sequence <= self.last_sequence or not self.is_fresh(frame)
                or self.latest is not None and frame.captured_at_ms < self.latest.captured_at_ms):
            self.stats['rejected'] += 1
            return False
        self.last_sequence = frame.sequence
        self.stats['captured'] += 1
        self.latest = frame
        comparison = self.comparison(frame.signature)
        self.last_score = comparison.score
        if (self.accepted is not None and not comparison.changed
                and self.accepted.prompt_version == self.prompt_version):
            self.accepted = replace(self.accepted, verified_at_ms=frame.captured_at_ms)
            self.pending = None
            self.stats['unchanged'] += 1
            return True
        if self.pending is not None:
            self.stats['superseded'] += 1
        self.pending = frame
        return True

    def take_pending(self):
        if not self.active or self.inflight is not None or self.pending is None:
            return None
        if not self._current(self.pending) or not self.is_fresh(self.pending):
            self.pending = None
            self.stats['expired'] += 1
            return None
        now = self._now()
        if (self.last_inference_at_ms is not None
                and now - self.last_inference_at_ms < self.min_inference_interval_ms):
            self.stats['rate_limited'] += 1
            return None
        frame, self.pending = self.pending, None
        self.inflight = frame
        self._inflight_prompt_version = self.prompt_version
        self._inflight_completed = False
        self.last_inference_at_ms = now
        self.stats['inferred'] += 1
        return frame

    def complete(self, frame, description):
        if (frame is not self.inflight or self._inflight_completed or not self._current(frame) or not self.is_fresh(frame)
                or self._inflight_prompt_version != self.prompt_version or not self.is_fresh()):
            return False
        if type(description) is not str or not description.strip():
            return False
        try:
            if len(description.encode('utf-8')) > MAX_DESCRIPTION_BYTES:
                return False
        except UnicodeError:
            return False
        matches_latest = not compare_signatures(frame.signature, self.latest.signature,
                                                self.source, self.change_threshold).changed
        now = self._now()
        observation = VisionObservation(description.strip(), frame.signature, frame.captured_at_ms,
                                        now, self.latest.captured_at_ms if matches_latest else frame.captured_at_ms,
                                        self.prompt_version)
        if matches_latest or self.latest.sequence == frame.sequence:
            self.recent, self.accepted = self.accepted, observation
        else:
            self.recent = observation
        self._inflight_completed = True
        return True

    def finish(self, frame):
        if frame is not self.inflight or frame is None:
            return False
        self.inflight = None
        self._inflight_prompt_version = None
        self._inflight_completed = False
        return True

    def invalidate_prompt(self):
        self.prompt_version += 1
        self.accepted = self.recent = None
        self.pending = self.latest if self.active and self.is_fresh() else None

    def context(self):
        if not self.active or not self.is_fresh():
            return None
        label = 'Layar' if self.source == 'screen' else 'Kamera'
        if (self.accepted is not None and self.accepted.prompt_version == self.prompt_version
                and not self.comparison(self.latest.signature).changed):
            return f'[{label} saat ini] {self.accepted.description}'
        now = self._now()
        recent = [value for value in (self.accepted, self.recent) if value is not None
                  and value.prompt_version == self.prompt_version
                  and 0 <= now - value.captured_at_ms <= self.freshness_ms]
        if not recent:
            return None
        observation = max(recent, key=lambda value: value.generated_at_ms)
        return f'[{label} baru saja, bukan kondisi saat ini] {observation.description}'

    def snapshot(self):
        now = self._now()

        def age(timestamp):
            return now - timestamp if now is not None and 0 <= now - timestamp else None

        current = (self.accepted is not None and self.accepted.prompt_version == self.prompt_version
                   and self.latest is not None and not self.comparison(self.latest.signature).changed)
        freshness = ('off' if not self.active else 'expired' if not self.is_fresh()
                     else 'current' if current else 'recent' if self.context() else 'waiting')
        return {'source': self.source, 'active': self.active, 'session_id': self.session_id,
                'generation': self.generation, 'freshness': freshness, 'sequence': self.last_sequence,
                'pending': self.pending is not None, 'inflight': self.inflight is not None,
                'last_capture_age_ms': age(self.latest.captured_at_ms) if self.latest else None,
                'last_inference_age_ms': age(self.accepted.generated_at_ms) if self.accepted else None,
                'score': self.last_score, 'prompt_version': self.prompt_version, **self.stats}
