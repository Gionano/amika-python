"""Timing and sampled-pixel evidence for a bounded native chat smoke check."""

from math import ceil
from statistics import median
from time import perf_counter
from zlib import crc32


class ScenePacing:
    def __init__(self, warmup_ms, clock=perf_counter):
        self.warmup_ms = warmup_ms
        self._clock = clock
        self._sample_start = clock() + warmup_ms / 1000
        self._times = []
        self._last_key = None
        self._last_sample = None
        self._content_changes = 0

    def observe(self, image):
        """Count new avatar images after painting, excluding redraws of the same image."""
        now = self._clock()
        if now < self._sample_start or image.isNull() or image.cacheKey() == self._last_key:
            return
        self._last_key = image.cacheKey()
        self._times.append(now)

        # Compare a few rows without copying or retaining any avatar pixels.
        raw = image.constBits()
        stride = image.bytesPerLine()
        row_size = (image.width() * image.depth() + 7) // 8
        step = max(1, ceil(image.height() / 24))
        checksum = 0
        for y in range(step // 2, image.height(), step):
            start = y * stride
            checksum = crc32(raw[start:start + row_size], checksum)
        sample = (image.width(), image.height(), checksum)
        if self._last_sample is not None and sample != self._last_sample:
            self._content_changes += 1
        self._last_sample = sample

    def report(self):
        count = len(self._times)
        span = self._times[-1] - self._times[0] if count else 0
        window = max(0, self._clock() - self._sample_start)
        intervals = sorted((b - a) * 1000 for a, b in zip(self._times, self._times[1:]))
        return {
            "warmup_ms": self.warmup_ms, "painted_frames": count,
            "sampled_content_changes": self._content_changes,
            "sample_span_s": round(span, 4), "observation_s": round(window, 4),
            "fps": round((count - 1) / span, 2) if span else None,
            "observation_fps": round(count / window, 2) if window else None,
            "interval_p50_ms": round(median(intervals), 2) if intervals else None,
            "interval_p95_ms": round(intervals[ceil(.95 * len(intervals)) - 1], 2) if intervals else None,
        }
