"""Bounded, immutable sampling of explicitly admitted authored bank motions.

Bank curves use the original bank sampler's 24-step time bisection, independently
of native motion fades and tracks. Only Parameter curves affect the sampled pose.
No files, native model, renderer, or device are opened by this module.
"""

from bisect import bisect_right
from collections.abc import Mapping
from dataclasses import dataclass, field
import math
import random


MAX_BANK_CURVES = 2048
MAX_BANK_SEGMENTS = 65536
MAX_BANK_POINTS = 196608
MAX_BANK_ITEMS = 2048
MAX_BANK_SECONDS = 3600.0
MAX_BANK_VALUE = 1_000_000_000.0
_MAX_ENCODED_VALUES = MAX_BANK_POINTS * 2 + MAX_BANK_SEGMENTS
_MISSING = object()


class BankValidationError(ValueError):
    """Bank data cannot safely be admitted or sampled."""


def _number(value, *, limit=MAX_BANK_VALUE):
    if type(value) not in (int, float):
        raise BankValidationError("Bank numbers must be finite numeric values.")
    try:
        result = float(value)
    except OverflowError as error:
        raise BankValidationError("Bank numbers exceed their numeric limit.") from error
    if not math.isfinite(result) or abs(result) > limit:
        raise BankValidationError("Bank numbers must be finite and bounded.")
    return result


def _identifier(value):
    if type(value) is not str or not value or "\x00" in value:
        raise BankValidationError("Bank IDs must be nonempty strings without NUL.")
    try:
        length = len(value.encode("utf-8"))
    except UnicodeError as error:
        raise BankValidationError("Bank IDs must be valid UTF-8.") from error
    if length > 256:
        raise BankValidationError("Bank IDs exceed their size limit.")
    return value


def weighted_choice(items, previous=None, random_source=random.random):
    """Select a positive finite weight, avoiding the prior ID when possible.

    Invalid weights are ignored, as in the authored sampler. The returned item
    is one of the supplied items; this function never changes it.
    """
    if not isinstance(items, (list, tuple)) or len(items) > MAX_BANK_ITEMS:
        raise BankValidationError("Weighted choices require a bounded item sequence.")
    if not callable(random_source):
        raise BankValidationError("Weighted choices require a random source.")
    available = []
    for item in items:
        if not isinstance(item, Mapping):
            raise BankValidationError("Weighted items must be mappings.")
        weight = item.get("weight")
        if type(weight) not in (int, float):
            continue
        try:
            weight = float(weight)
        except OverflowError:
            continue
        if not math.isfinite(weight) or weight <= 0:
            continue
        if weight > MAX_BANK_VALUE:
            raise BankValidationError("Choice weight exceeds its numeric limit.")
        available.append((item, weight))
    candidates = ([(item, weight) for item, weight in available
                   if item.get("id", _MISSING) != previous]
                  if len(available) > 1 else available)
    if not candidates:
        return None
    ticket = random_source()
    try:
        ticket = float(ticket)
    except OverflowError:
        ticket = -math.inf if type(ticket) is int and ticket < 0 else math.inf
    except (TypeError, ValueError):
        ticket = 0.0
    if math.isnan(ticket):
        ticket = 0.0
    # JavaScript Number.EPSILON is 2**-52, not the adjacent float below one.
    ticket = min(1.0 - 2**-52, max(0.0, ticket)) * sum(weight for _, weight in candidates)
    for item, weight in candidates:
        ticket -= weight
        if ticket < 0:
            return item
    return candidates[-1][0]


@dataclass(frozen=True)
class BankPoint:
    time: float
    value: float

    def __post_init__(self):
        object.__setattr__(self, "time", _number(self.time, limit=MAX_BANK_SECONDS))
        object.__setattr__(self, "value", _number(self.value))


@dataclass(frozen=True)
class BankSegment:
    kind: int
    start: BankPoint
    points: tuple[BankPoint, ...]

    def __post_init__(self):
        if type(self.kind) is not int or self.kind not in (0, 1, 2, 3):
            raise BankValidationError("Bank segment kind is unsupported.")
        if (type(self.start) is not BankPoint or type(self.points) is not tuple
                or len(self.points) != (3 if self.kind == 1 else 1)
                or any(type(point) is not BankPoint for point in self.points)):
            raise BankValidationError("Bank segments require immutable admitted points.")
        if self.end.time <= self.start.time:
            raise BankValidationError("Bank segment endpoints must advance.")

    @property
    def end(self):
        return self.points[-1]


@dataclass(frozen=True)
class BankCurve:
    id: str
    initial: BankPoint
    segments: tuple[BankSegment, ...]
    _end_times: tuple[float, ...] = field(init=False, repr=False)

    def __post_init__(self):
        _identifier(self.id)
        if (type(self.initial) is not BankPoint or type(self.segments) is not tuple
                or len(self.segments) > MAX_BANK_SEGMENTS
                or any(type(segment) is not BankSegment for segment in self.segments)):
            raise BankValidationError("Bank curves require bounded immutable segments.")
        previous = self.initial
        for segment in self.segments:
            if segment.start != previous:
                raise BankValidationError("Bank curve segments must be continuous in time.")
            previous = segment.end
        object.__setattr__(self, "_end_times", tuple(segment.end.time for segment in self.segments))

    @property
    def end(self):
        return self.segments[-1].end if self.segments else self.initial

    def sample(self, time):
        time = _number(time, limit=1e12)
        index = bisect_right(self._end_times, time)
        if index >= len(self.segments):
            return self.end.value
        segment = self.segments[index]
        if time <= segment.start.time or segment.kind == 2:
            return segment.start.value
        if segment.kind == 3:
            return segment.end.value
        fraction = min(1.0, max(0.0, (time - segment.start.time)
                                   / (segment.end.time - segment.start.time)))
        if segment.kind == 0:
            return segment.start.value + (segment.end.value - segment.start.value) * fraction
        low, high = 0.0, 1.0
        for _ in range(24):
            fraction = (low + high) / 2
            if _cubic(segment.start.time, segment.points[0].time,
                      segment.points[1].time, segment.end.time, fraction) < time:
                low = fraction
            else:
                high = fraction
        return _cubic(segment.start.value, segment.points[0].value,
                      segment.points[1].value, segment.end.value, (low + high) / 2)


def _cubic(p0, p1, p2, p3, fraction):
    opposite = 1.0 - fraction
    return (opposite**3 * p0 + 3 * opposite**2 * fraction * p1
            + 3 * opposite * fraction**2 * p2 + fraction**3 * p3)


@dataclass(frozen=True)
class CompiledMotion:
    duration: float
    curves: tuple[BankCurve, ...]

    def __post_init__(self):
        duration = _number(self.duration, limit=MAX_BANK_SECONDS)
        if duration <= 0:
            raise BankValidationError("Bank motion duration must be positive.")
        object.__setattr__(self, "duration", duration)
        if (type(self.curves) is not tuple or len(self.curves) > MAX_BANK_CURVES
                or any(type(curve) is not BankCurve for curve in self.curves)):
            raise BankValidationError("Bank motion curves must be immutable and bounded.")
        if len({curve.id for curve in self.curves}) != len(self.curves):
            raise BankValidationError("Bank parameter curves must have unique IDs.")
        segments = sum(len(curve.segments) for curve in self.curves)
        points = sum(1 + sum(len(segment.points) for segment in curve.segments)
                     for curve in self.curves)
        if segments > MAX_BANK_SEGMENTS or points > MAX_BANK_POINTS:
            raise BankValidationError("Bank motion exceeds its aggregate curve budget.")


def compile_motion(document):
    """Copy selected motion data; bank metadata does not create looping/fades."""
    if not isinstance(document, Mapping) or not isinstance(document.get("Meta"), Mapping):
        raise BankValidationError("Bank motion requires metadata.")
    duration = _number(document["Meta"].get("Duration"), limit=MAX_BANK_SECONDS)
    if duration <= 0:
        raise BankValidationError("Bank motion duration must be positive.")
    curves = document.get("Curves", [])
    if not isinstance(curves, (list, tuple)) or len(curves) > MAX_BANK_CURVES:
        raise BankValidationError("Bank motion requires a bounded curve sequence.")
    selected = []
    encoded = 0
    for curve in curves:
        if not isinstance(curve, Mapping):
            raise BankValidationError("Bank curves must be mappings.")
        if curve.get("Target") != "Parameter":
            continue
        data = curve.get("Segments")
        if not isinstance(data, (list, tuple)) or len(data) < 2:
            raise BankValidationError("Bank curves require encoded points.")
        encoded += len(data)
        if encoded > _MAX_ENCODED_VALUES:
            raise BankValidationError("Bank motion exceeds its encoded data budget.")
        selected.append((curve, data))
    result = []
    total_segments, total_points = 0, 0
    for curve, data in selected:
        initial = previous = BankPoint(data[0], data[1])
        total_points += 1
        segments = []
        index = 2
        while index < len(data):
            kind = data[index]
            index += 1
            if type(kind) is not int or kind not in (0, 1, 2, 3):
                raise BankValidationError("Bank segment kind is unsupported.")
            count = 3 if kind == 1 else 1
            total_segments += 1
            total_points += count
            if (index + count * 2 > len(data) or total_segments > MAX_BANK_SEGMENTS
                    or total_points > MAX_BANK_POINTS):
                raise BankValidationError("Bank motion has incomplete or excessive segments.")
            points = tuple(BankPoint(data[offset], data[offset + 1])
                           for offset in range(index, index + count * 2, 2))
            index += count * 2
            segment = BankSegment(kind, previous, points)
            segments.append(segment)
            previous = segment.end
        result.append(BankCurve(curve.get("Id"), initial, tuple(segments)))
    return CompiledMotion(duration, tuple(result))


def sample_motion(document, time):
    """Return fresh parameter targets, holding the last point after duration."""
    motion = document if type(document) is CompiledMotion else compile_motion(document)
    time = min(motion.duration, max(0.0, _number(time, limit=1e12)))
    return {curve.id: curve.sample(time) for curve in motion.curves}
