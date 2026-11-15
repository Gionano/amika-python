"""Bounded, success-only image-generation duration samples (milliseconds)."""

import math

from .contracts import PapError


class EtaStore:
    def __init__(self, samples=None, history_size=5):
        self.history_size = min(100, max(1, int(history_size)))
        self.samples = {}
        for key, values in (samples or {}).items():
            if (not isinstance(key, str) or len(key) > 100 or not isinstance(values, list)
                    or len(values) > 100 or any(type(value) not in (int, float)
                    or not math.isfinite(value) or value <= 0 for value in values)):
                raise PapError('STORAGE')
            self.samples[key] = list(values[-self.history_size:])

    def estimate(self, preset, provider):
        values = self.samples.get(f'{preset}:{provider}', [])
        return sum(values) / len(values) / 1000 if values else None

    def record_success(self, preset, provider, duration_ms):
        if type(duration_ms) not in (int, float) or not math.isfinite(duration_ms) or duration_ms <= 0:
            return
        key = f'{preset}:{provider}'
        values = self.samples.setdefault(key, [])
        values.append(float(duration_ms))
        self.samples[key] = values[-self.history_size:]

    def public(self):
        return {key: list(values) for key, values in self.samples.items()}
