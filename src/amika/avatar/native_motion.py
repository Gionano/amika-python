"""Bounded motion channels for the optional Native Core prototype.

This is not a Cubism Framework replacement. Model effects and reference
PartOpacity parameter routing are supported; actual part routing is explicit.
The optional V2 loop profile adds the source-frame endpoint correction.
User events are retained as bounded immutable data; notification delivery is opt-in.
The caller retains ``MotionFrame.idle_values`` as saved parameters
before applying expressions, authored offsets, physics, and Core evaluation.
No native library, model file, or application code is loaded here.

Independently authored Python: the public motion3 format and read-only Cubism
Framework motion sources were consulted for encoding, boundary behavior, and
fade defaults. Curve math uses standard de Casteljau and bisection algorithms;
the bounded ownership/cancellation state machine is specific to this prototype.
"""

from bisect import bisect_right
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
import json
import math
from types import MappingProxyType
from typing import Protocol

from .native_virtual import (MAX_VIRTUAL_PARTS, VirtualValueError,
                             admit_virtual_ids, admit_virtual_value)


MAX_PARAMETERS = 8192
MAX_PARTS = 16384
MAX_EFFECT_IDS = 64
MAX_CURVES = 2048
MAX_SEGMENTS = 65536
MAX_POINTS = 196608
MAX_SECONDS = 3600.0
MAX_VALUE = 1_000_000_000.0
MAX_ACTIVE_PER_TRACK = 16
MAX_USER_EVENTS = 4096
MAX_USER_DATA_BYTES = 1024 * 1024
MAX_USER_EVENT_BYTES = 64 * 1024
MAX_MOTION_NOTIFICATIONS = 256
MAX_NOTIFICATION_BYTES = 63 * 1024
MAX_NOTIFICATION_SEQUENCE = 0x7fffffff
_MAX_ENCODED_VALUES = MAX_POINTS * 2 + MAX_SEGMENTS
_MISSING = object()


class MotionValidationError(ValueError):
    """Motion data cannot be evaluated safely against this Core catalogue."""


class UnsupportedMotionError(MotionValidationError):
    """Valid-looking data requires Framework semantics not implemented here."""


class ParameterBounds(Protocol):
    minimum: float
    maximum: float
    default: float


def _number(value, label: str, *, limit: float = MAX_VALUE) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MotionValidationError(f"{label} must be a finite number.")
    try:
        result = float(value)
    except OverflowError as error:
        raise MotionValidationError(f"{label} exceeds its numeric limit.") from error
    if not math.isfinite(result) or abs(result) > limit:
        raise MotionValidationError(f"{label} must be finite and within {limit:g}.")
    return result


def _count(value, label: str, limit: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= limit:
        raise MotionValidationError(f"{label} must be an integer from 0 to {limit}.")
    return value


def _identifier(value) -> str:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise MotionValidationError("Parameter IDs must be nonempty strings without NUL.")
    try:
        length = len(value.encode("utf-8"))
    except UnicodeError as error:
        raise MotionValidationError("Parameter IDs must be valid UTF-8.") from error
    if length > 256:
        raise MotionValidationError("Parameter IDs exceed 256 UTF-8 bytes.")
    return value


@dataclass(frozen=True)
class ParameterRange:
    minimum: float
    maximum: float
    default: float

    def __post_init__(self):
        for name in ("minimum", "maximum", "default"):
            object.__setattr__(self, name, _number(getattr(self, name), f"Parameter {name}"))
        if not self.minimum <= self.default <= self.maximum:
            raise MotionValidationError("Parameter ranges must contain their default value.")

    def clamp(self, value: float) -> float:
        return max(self.minimum, min(self.maximum, value))


def _catalogue(parameters: Mapping[str, ParameterBounds]) -> Mapping[str, ParameterRange]:
    if not isinstance(parameters, Mapping) or len(parameters) > MAX_PARAMETERS:
        raise MotionValidationError("A bounded Core parameter catalogue is required.")
    result = {}
    for name, bounds in parameters.items():
        name = _identifier(name)
        try:
            result[name] = ParameterRange(bounds.minimum, bounds.maximum, bounds.default)
        except AttributeError as error:
            raise MotionValidationError("Core parameters must expose minimum/maximum/default.") from error
    return MappingProxyType(result)


def _virtual_ids(values, known, *, parts=False):
    try:
        return admit_virtual_ids(values, known_ids=tuple(known),
            **({"limit": MAX_VIRTUAL_PARTS} if parts else {}))
    except VirtualValueError as error:
        raise MotionValidationError("Invalid registered virtual motion IDs.") from error


def _virtual_value(value):
    try:
        return admit_virtual_value(value)
    except VirtualValueError as error:
        raise MotionValidationError("Virtual motion values must be finite float32 values.") from error


def _ids(values, label: str, limit: int, catalogue=None) -> tuple[str, ...]:
    if not isinstance(values, (tuple, list, Mapping)) or len(values) > limit:
        raise MotionValidationError(f"{label} requires a bounded ID catalogue.")
    result = tuple(_identifier(name) for name in values)
    if len(set(result)) != len(result):
        raise MotionValidationError(f"{label} IDs must be unique.")
    if catalogue is not None and any(name not in catalogue for name in result):
        raise MotionValidationError(f"{label} IDs must be present in Core.")
    return result


def _part_behavior(value: str) -> str:
    if value not in ("parameter", "parts"):
        raise MotionValidationError("PartOpacity behavior must be parameter or parts.")
    return value


def _loop_behavior(value: str) -> str:
    if value not in ("repeat", "v2"):
        raise MotionValidationError("Loop behavior must be repeat or v2.")
    return value


def _fade(value, *, inherited: bool = False) -> float | None:
    if value is _MISSING:
        return None if inherited else 1.0
    seconds = _number(value, "Fade time", limit=MAX_SECONDS)
    if seconds < 0:
        return None if inherited else 1.0
    return seconds


@dataclass(frozen=True)
class MotionPoint:
    time: float
    value: float

    def __post_init__(self):
        time = _number(self.time, "Point time", limit=MAX_SECONDS)
        if time < 0:
            raise MotionValidationError("Point times cannot be negative.")
        object.__setattr__(self, "time", time)
        object.__setattr__(self, "value", _number(self.value, "Point value"))


def _cubic(a: float, b: float, c: float, d: float, t: float) -> float:
    # De Casteljau avoids unnecessarily large polynomial coefficients.
    ab = a + (b - a) * t
    bc = b + (c - b) * t
    cd = c + (d - c) * t
    abc = ab + (bc - ab) * t
    bcd = bc + (cd - bc) * t
    return abc + (bcd - abc) * t


@dataclass(frozen=True)
class MotionSegment:
    kind: int
    points: tuple[MotionPoint, ...]

    def __post_init__(self):
        _count(self.kind, "Segment kind", 3)
        required_points = 4 if self.kind == 1 else 2
        if (not isinstance(self.points, tuple) or len(self.points) != required_points
                or any(not isinstance(point, MotionPoint) for point in self.points)):
            raise MotionValidationError("Motion segments require immutable, validated points.")
        first, last = self.points[0], self.points[-1]
        if last.time <= first.time:
            raise MotionValidationError("Segment endpoint times must strictly increase.")
        if any(not first.time <= point.time <= last.time for point in self.points[1:-1]):
            raise MotionValidationError("Bezier control times must lie within their endpoints.")

    def evaluate(self, time: float, *, restricted: bool) -> float:
        first, last = self.points[0], self.points[-1]
        if self.kind == 2:
            return first.value
        if self.kind == 3:
            return last.value
        if time <= first.time:
            return first.value
        if time >= last.time:
            return last.value
        t = max(0.0, min(1.0, (time - first.time) / (last.time - first.time)))
        if self.kind == 0:
            return first.value + (last.value - first.value) * t
        if not restricted:
            # Control times inside the endpoint interval yield monotonic x(t),
            # even when the two handles cross. Solve x(t), not linear time.
            low, high = 0.0, 1.0
            times = tuple(point.time for point in self.points)
            for _ in range(48):
                t = (low + high) * 0.5
                x = _cubic(*times, t)
                if x < time:
                    low = t
                else:
                    high = t
            t = (low + high) * 0.5
        return _cubic(*(point.value for point in self.points), t)


@dataclass(frozen=True)
class MotionCurve:
    parameter: str
    segments: tuple[MotionSegment, ...]
    fade_in: float | None
    fade_out: float | None
    target: str = "Parameter"
    _end_times: tuple[float, ...] = field(init=False, repr=False)

    def __post_init__(self):
        _identifier(self.parameter)
        if self.target not in ("Parameter", "Model", "PartOpacity"):
            raise UnsupportedMotionError("Unsupported motion curve target.")
        if (not isinstance(self.segments, tuple) or not 0 < len(self.segments) <= MAX_SEGMENTS
                or any(not isinstance(segment, MotionSegment) for segment in self.segments)):
            raise MotionValidationError("Motion curves require bounded, immutable segments.")
        for previous, following in zip(self.segments, self.segments[1:]):
            if previous.points[-1] != following.points[0]:
                raise MotionValidationError("Adjacent segments must share their endpoint.")
        for name in ("fade_in", "fade_out"):
            value = getattr(self, name)
            if value is not None:
                value = _number(value, "Curve fade", limit=MAX_SECONDS)
                if value < 0:
                    raise MotionValidationError("Constructed curve fades must be nonnegative or inherited.")
                object.__setattr__(self, name, value)
        object.__setattr__(self, "_end_times", tuple(s.points[-1].time for s in self.segments))

    def evaluate(self, time: float, *, restricted: bool) -> float:
        first = self.segments[0].points[0]
        if time < first.time:
            return first.value
        index = bisect_right(self._end_times, time)
        if index == len(self.segments):
            return self.segments[-1].points[-1].value
        return self.segments[index].evaluate(time, restricted=restricted)

    def evaluate_loop(self, time: float, *, restricted: bool, end: float) -> float:
        last = self.segments[-1].points[-1]
        if last.time <= time < end:
            first = self.segments[0].points[0]
            kind = self.segments[-1].kind
            if kind == 2:
                return last.value
            if kind == 3:
                return first.value
            fraction = (time - last.time) / (end - last.time)
            return last.value + (first.value - last.value) * fraction
        return self.evaluate(time, restricted=restricted)


def _event_value(value):
    if type(value) is not str or "\0" in value:
        raise MotionValidationError("Motion event values must be UTF-8 text without NUL.")
    try:
        size = len(value.encode("utf-8"))
    except UnicodeError as error:
        raise MotionValidationError("Motion event values must be valid UTF-8.") from error
    if size > MAX_USER_EVENT_BYTES:
        raise MotionValidationError("Motion event value exceeds its byte limit.")
    return value


@dataclass(frozen=True)
class MotionUserEvent:
    time: float
    value: str

    def __post_init__(self):
        when = _number(self.time, "Motion event time", limit=MAX_SECONDS)
        if when < 0:
            raise MotionValidationError("Motion event times cannot be negative.")
        object.__setattr__(self, "time", when)
        object.__setattr__(self, "value", _event_value(self.value))


@dataclass(frozen=True)
class NativeMotion:
    """Immutable admitted curves; metadata Loop does not select runtime looping."""

    duration: float
    fps: float
    loop_metadata: bool
    restricted_beziers: bool
    fade_in: float
    fade_out: float
    curves: tuple[MotionCurve, ...]
    parameters: Mapping[str, ParameterRange] = field(repr=False)
    parts: tuple[str, ...] = ()
    eye_blink_ids: tuple[str, ...] = ()
    lip_sync_ids: tuple[str, ...] = ()
    part_opacity_behavior: str = "parameter"
    virtual_parameters: tuple[str, ...] = ()
    virtual_parts: tuple[str, ...] = ()
    events: tuple[MotionUserEvent, ...] = ()

    def __post_init__(self):
        duration = _number(self.duration, "Duration", limit=MAX_SECONDS)
        fps = _number(self.fps, "Fps", limit=1000.0)
        if duration <= 0 or fps <= 0:
            raise MotionValidationError("Motion duration and FPS must be positive.")
        if fps < 1.0 / MAX_SECONDS:
            raise MotionValidationError("Source frame duration exceeds the bounded loop profile.")
        object.__setattr__(self, "duration", duration)
        object.__setattr__(self, "fps", fps)
        if not isinstance(self.loop_metadata, bool) or not isinstance(self.restricted_beziers, bool):
            raise MotionValidationError("Motion loop and Bezier metadata must be boolean.")
        for name in ("fade_in", "fade_out"):
            value = _number(getattr(self, name), "Motion fade", limit=MAX_SECONDS)
            if value < 0:
                raise MotionValidationError("Constructed motion fades must be nonnegative.")
            object.__setattr__(self, name, value)
        if (not isinstance(self.curves, tuple) or len(self.curves) > MAX_CURVES
                or any(not isinstance(curve, MotionCurve) for curve in self.curves)):
            raise MotionValidationError("Motions require bounded, immutable curves.")
        catalogue = _catalogue(self.parameters)
        object.__setattr__(self, "parameters", catalogue)
        object.__setattr__(self, "parts", _ids(self.parts, "Part", MAX_PARTS))
        virtual = _virtual_ids(self.virtual_parameters, catalogue)
        object.__setattr__(self, "virtual_parameters", virtual)
        object.__setattr__(self, "virtual_parts", _virtual_ids(self.virtual_parts, self.parts, parts=True))
        parameter_ids = (*catalogue, *virtual)
        object.__setattr__(self, "eye_blink_ids", _ids(
            self.eye_blink_ids, "EyeBlink", MAX_EFFECT_IDS, parameter_ids))
        object.__setattr__(self, "lip_sync_ids", _ids(
            self.lip_sync_ids, "LipSync", MAX_EFFECT_IDS, parameter_ids))
        if (type(self.events) is not tuple or len(self.events) > MAX_USER_EVENTS
                or any(type(event) is not MotionUserEvent or event.time > duration for event in self.events)
                or sum(len(event.value.encode("utf-8")) for event in self.events) > MAX_USER_DATA_BYTES):
            raise MotionValidationError("Motion events exceed their declared duration or limits.")
        _part_behavior(self.part_opacity_behavior)
        names = set()
        segments = points = 0
        previous_group = -1
        for curve in self.curves:
            identity = (curve.target, curve.parameter)
            if identity in names:
                raise MotionValidationError("Motion curve IDs must be unique within their target.")
            names.add(identity)
            group = {"Model": 0, "Parameter": 1, "PartOpacity": 2}[curve.target]
            if group < previous_group:
                raise MotionValidationError("Motion curves must be ordered Model, Parameter, PartOpacity.")
            previous_group = group
            if curve.target == "Model":
                if curve.parameter not in ("EyeBlink", "LipSync", "Opacity"):
                    raise UnsupportedMotionError("Unsupported Model motion curve.")
            elif curve.target == "Parameter":
                if curve.parameter not in parameter_ids:
                    raise MotionValidationError("Motion parameter is absent from Core.")
            else:
                target_catalogue = parameter_ids if self.part_opacity_behavior == "parameter" else (
                    *self.parts, *self.virtual_parts)
                if curve.parameter not in target_catalogue:
                    raise UnsupportedMotionError("PartOpacity ID is absent from its selected Core catalogue.")
            segments += len(curve.segments)
            points += 1 + sum(len(segment.points) - 1 for segment in curve.segments)
            if segments > MAX_SEGMENTS or points > MAX_POINTS:
                raise MotionValidationError("Motion exceeds its point/segment limits.")
            if curve.segments[-1].points[-1].time > duration:
                raise MotionValidationError("Point times must lie within the motion duration.")

    def sample(self, time: float, *, loop: bool = False,
               loop_behavior: str = "repeat") -> Mapping[str, float]:
        time = _elapsed(time)
        if not isinstance(loop, bool):
            raise MotionValidationError("Runtime loop selection must be boolean.")
        time, end = self._sample_time(time, loop, loop_behavior)
        return MappingProxyType({
            curve.parameter: self._value(curve.parameter, self._curve_value(curve, time, end))
            for curve in self.curves if curve.target == "Parameter"
        })

    def _value(self, name, value):
        if name in self.parameters:
            return self.parameters[name].clamp(value)
        return _virtual_value(value)

    def fired_events(self, before, through):
        """Inspect the reference's open/closed event interval without advancing state."""
        before = _number(before, "Previous event check", limit=1_000_000_000_000.0)
        through = _number(through, "Current event check", limit=1_000_000_000_000.0)
        return tuple(event for event in self.events if before < event.time <= through)

    def _sample_time(self, elapsed: float, loop: bool, behavior: str):
        behavior = _loop_behavior(behavior)
        if not loop:
            return min(elapsed, self.duration), None
        end = self.duration + (1.0 / self.fps if behavior == "v2" else 0.0)
        time = elapsed % end
        # Framework uses a strict > loop boundary; its exact endpoint stays last.
        if behavior == "v2" and elapsed > 0 and time == 0:
            time = end
        return time, end if behavior == "v2" else None

    def _curve_value(self, curve: MotionCurve, time: float, end: float | None):
        if end is not None:
            return curve.evaluate_loop(time, restricted=self.restricted_beziers, end=end)
        return curve.evaluate(time, restricted=self.restricted_beziers)


def parse_motion(document: dict, parameters: Mapping[str, ParameterBounds], *,
                 parts=(), eye_blink_ids=(), lip_sync_ids=(),
                 part_opacity_behavior: str = "parameter", missing_parameters="reject",
                 virtual_parameters=(), virtual_parts=()) -> NativeMotion:
    """Parse an already-admitted motion3 dictionary, without opening any files.

    Bounds are copied from the actual Core catalogue, rather than invented from
    motion curves. Missing IDs require an explicitly registered virtual tuple.
    User events retain source order; dispatch remains a separate owned operation.
    """
    catalogue = _catalogue(parameters)
    parts = _ids(parts, "Part", MAX_PARTS)
    if missing_parameters not in ("reject", "virtual"):
        raise MotionValidationError("Missing motion parameters require reject or virtual mode.")
    virtual_parameters = _virtual_ids(virtual_parameters, catalogue)
    virtual_parts = _virtual_ids(virtual_parts, parts, parts=True)
    if missing_parameters != "virtual" and (virtual_parameters or virtual_parts):
        raise MotionValidationError("Virtual motion IDs require explicit virtual mode.")
    parameter_ids = (*catalogue, *virtual_parameters)
    eye_blink_ids = _ids(eye_blink_ids, "EyeBlink", MAX_EFFECT_IDS, parameter_ids)
    lip_sync_ids = _ids(lip_sync_ids, "LipSync", MAX_EFFECT_IDS, parameter_ids)
    part_opacity_behavior = _part_behavior(part_opacity_behavior)
    if not isinstance(document, dict) or type(document.get("Version")) is not int:
        raise MotionValidationError("Expected motion metadata version 3.")
    if document["Version"] != 3 or not isinstance(document.get("Meta"), dict):
        raise MotionValidationError("Expected motion metadata version 3 and Meta object.")
    meta = document["Meta"]
    duration = _number(meta.get("Duration"), "Duration", limit=MAX_SECONDS)
    fps = _number(meta.get("Fps"), "Fps", limit=1000.0)
    if duration <= 0 or fps <= 0:
        raise MotionValidationError("Motion duration and FPS must be positive.")
    if not isinstance(meta.get("Loop"), bool):
        raise MotionValidationError("Meta.Loop must be boolean.")
    restricted = meta.get("AreBeziersRestricted", False)
    if not isinstance(restricted, bool):
        raise MotionValidationError("AreBeziersRestricted must be boolean.")
    expected_curves = _count(meta.get("CurveCount"), "CurveCount", MAX_CURVES)
    expected_segments = _count(meta.get("TotalSegmentCount"), "TotalSegmentCount", MAX_SEGMENTS)
    expected_points = _count(meta.get("TotalPointCount"), "TotalPointCount", MAX_POINTS)
    raw_curves = document.get("Curves")
    if not isinstance(raw_curves, list) or len(raw_curves) != expected_curves:
        raise MotionValidationError("CurveCount does not match Curves.")
    user_data = document.get("UserData", [])
    user_count = _count(meta.get("UserDataCount", 0), "UserDataCount", MAX_USER_EVENTS)
    _count(meta.get("TotalUserDataSize", 0), "TotalUserDataSize", MAX_USER_DATA_BYTES)
    if not isinstance(user_data, list) or len(user_data) != user_count:
        raise MotionValidationError("UserDataCount does not match UserData.")
    events = []
    for row in user_data:
        if type(row) is not dict or set(row) != {"Time", "Value"}:
            raise MotionValidationError("Each motion user event requires Time and Value.")
        events.append(MotionUserEvent(row["Time"], row["Value"]))
    if (any(event.time > duration for event in events)
            or sum(len(event.value.encode("utf-8")) for event in events) > MAX_USER_DATA_BYTES):
        raise MotionValidationError("Motion user events exceed their duration or byte limit.")

    curves = []
    names = set()
    segment_count = point_count = encoded_count = 0
    for raw in raw_curves:
        if not isinstance(raw, dict):
            raise MotionValidationError("Each motion curve must be an object.")
        target = raw.get("Target")
        if target not in ("Parameter", "Model", "PartOpacity"):
            raise UnsupportedMotionError("Unsupported motion curve target.")
        name = _identifier(raw.get("Id"))
        if target == "Model" and name not in ("EyeBlink", "LipSync", "Opacity"):
            raise UnsupportedMotionError("Unsupported Model motion curve.")
        if target == "Parameter" and name not in parameter_ids:
            raise MotionValidationError(f"Motion parameter {name!r} is absent from Core.")
        if target == "PartOpacity":
            selected = parameter_ids if part_opacity_behavior == "parameter" else (*parts, *virtual_parts)
            if name not in selected:
                raise UnsupportedMotionError("PartOpacity ID is absent from its selected Core catalogue.")
        identity = (target, name)
        if identity in names:
            raise MotionValidationError(f"Duplicate motion parameter {name!r}.")
        names.add(identity)
        encoded = raw.get("Segments")
        if not isinstance(encoded, list) or len(encoded) < 5:
            raise MotionValidationError("Curves require a starting point and at least one segment.")
        encoded_count += len(encoded)
        if encoded_count > _MAX_ENCODED_VALUES:
            raise MotionValidationError("Encoded motion data exceeds its point/segment limits.")

        def point(position: int) -> MotionPoint:
            when = _number(encoded[position], "Point time", limit=MAX_SECONDS)
            value = _number(encoded[position + 1], "Point value")
            if not 0 <= when <= duration:
                raise MotionValidationError("Point times must lie within the motion duration.")
            return MotionPoint(when, value)

        previous = point(0)
        point_count += 1
        segments = []
        position = 2
        while position < len(encoded):
            code = _number(encoded[position], "Segment code", limit=3.0)
            if code not in (0, 1, 2, 3):
                raise MotionValidationError("Segment code must be linear/Bezier/stepped/inverse-stepped.")
            kind = int(code)
            width = 7 if kind == 1 else 3
            if position + width > len(encoded):
                raise MotionValidationError("Truncated motion segment.")
            points = (previous, *(point(i) for i in range(position + 1, position + width, 2)))
            if points[-1].time <= previous.time:
                raise MotionValidationError("Segment endpoint times must strictly increase.")
            if any(not previous.time <= item.time <= points[-1].time for item in points[1:-1]):
                raise MotionValidationError("Bezier control times must lie within their endpoints.")
            point_count += len(points) - 1
            segment_count += 1
            if point_count > expected_points or segment_count > expected_segments:
                raise MotionValidationError("Encoded segments exceed their declared counts.")
            segments.append(MotionSegment(kind, points))
            previous = points[-1]
            position += width
        curves.append(MotionCurve(name, tuple(segments),
                                  _fade(raw.get("FadeInTime", _MISSING), inherited=True),
                                  _fade(raw.get("FadeOutTime", _MISSING), inherited=True), target))
    if point_count != expected_points or segment_count != expected_segments:
        raise MotionValidationError("Motion segment/point counts do not match encoded curves.")
    return NativeMotion(duration, fps, meta["Loop"], restricted,
                        _fade(document.get("FadeInTime", _MISSING)),
                        _fade(document.get("FadeOutTime", _MISSING)),
                        tuple(curves), catalogue, parts, eye_blink_ids, lip_sync_ids,
                        part_opacity_behavior, virtual_parameters, virtual_parts, tuple(events))


def _elapsed(time: float) -> float:
    result = _number(time, "Motion clock", limit=1_000_000_000_000.0)
    if result < 0:
        raise MotionValidationError("Motion clocks cannot be negative.")
    return result


def _ease(fraction: float) -> float:
    fraction = max(0.0, min(1.0, fraction))
    return 0.5 - 0.5 * math.cos(math.pi * fraction)


@dataclass(frozen=True)
class MotionToken:
    track: str
    generation: int
    _owner: object = field(repr=False)


@dataclass(frozen=True)
class MotionNotification:
    kind: str
    token: MotionToken
    time: float
    value: str | None
    reason: str | None
    sequence: int
    _admission: object = field(default=None, repr=False, compare=False)
    _entry: object = field(default=None, repr=False, compare=False)
    _revision: int = field(default=0, repr=False, compare=False)
    _event_revision: int = field(default=0, repr=False, compare=False)

    def __post_init__(self):
        if self.kind not in ("began", "user", "finished") or type(self.token) is not MotionToken:
            raise MotionValidationError("Invalid motion notification.")
        object.__setattr__(self, "time", _elapsed(self.time))
        _count(self.sequence, "Notification sequence", MAX_NOTIFICATION_SEQUENCE)
        if self.sequence == 0:
            raise MotionValidationError("Notification sequence must be positive.")
        if self.kind == "user":
            _event_value(self.value)
        elif self.value is not None:
            raise MotionValidationError("Only user notifications contain event text.")
        if ((self.kind == "finished" and self.reason not in ("natural", "loop"))
                or (self.kind != "finished" and self.reason is not None)):
            raise MotionValidationError("Invalid motion notification completion reason.")


def _notification_fingerprint(item):
    values = (item.kind, item.token.track, item.token.generation, item.time, item.value,
              item.reason, item.sequence, item._revision, item._event_revision)
    return (*values, *(type(value) for value in values), id(item.token), id(item._entry), id(item._admission))


def _notification_matches(item, expected, owner):
    try:
        return (_notification_fingerprint(item) == expected and type(item.token) is MotionToken
            and item.token._owner is owner and isinstance(item._entry, _Entry)
            and item._entry.token is item.token)
    except Exception:
        return False


@dataclass(frozen=True)
class MotionFrame:
    idle_values: Mapping[str, float]
    values: Mapping[str, float]
    idle_token: MotionToken | None
    action_token: MotionToken | None
    idle_part_opacities: Mapping[str, float] = field(default_factory=lambda: MappingProxyType({}))
    part_opacities: Mapping[str, float] = field(default_factory=lambda: MappingProxyType({}))
    idle_model_opacity: float = 1.0
    model_opacity: float = 1.0
    notifications: tuple[MotionNotification, ...] = ()


@dataclass
class _Entry:
    token: MotionToken
    motion: NativeMotion
    started: float
    loop: bool
    weight: float
    stop_started: float | None = None
    stop_duration: float = 0.0
    stop_scale: float = 1.0
    loop_fade_in: bool | None = None
    loop_fade_started: float | None = None
    on_began: object = field(default=None, repr=False)
    on_finished: object = field(default=None, repr=False)
    notification_began: bool = False
    event_started: float | None = None
    event_checked: float = 0.0
    revision: int = 0

    def stop_weight(self, now: float) -> float:
        if self.stop_started is None:
            return 1.0
        if self.stop_duration == 0:
            return 0.0
        return self.stop_scale * _ease(1.0 - (now - self.stop_started) / self.stop_duration)

    def finished(self, now: float) -> bool:
        return ((not self.loop and now >= self.started + self.motion.duration)
                or (self.stop_started is not None
                    and now >= self.stop_started + self.stop_duration))

    def request_stop(self, now: float, duration: float) -> bool:
        if (self.stop_started is not None
                and self.stop_started + self.stop_duration <= now + duration):
            return False
        self.stop_scale = self.stop_weight(now)
        self.stop_started = now
        self.stop_duration = duration
        return True

    def apply(self, values: dict[str, float], parts: dict[str, float], model: dict[str, float],
              now: float, loop_behavior: str, loop_fade_in: bool):
        loop_fade_in = loop_fade_in if self.loop_fade_in is None else self.loop_fade_in
        elapsed = now - self.started
        time, end = self.motion._sample_time(elapsed, self.loop, loop_behavior)
        fade_elapsed = now - (self.started if self.loop_fade_started is None
                              else self.loop_fade_started)

        def fade_weight(fade_in, fade_out):
            fin = 1.0 if fade_in == 0 else _ease(fade_elapsed / fade_in)
            fout = (1.0 if self.loop or fade_out == 0 else
                    _ease((self.motion.duration - elapsed) / fade_out))
            return self.weight * fin * fout * self.stop_weight(now)

        global_weight = fade_weight(self.motion.fade_in, self.motion.fade_out)
        effects = {}
        for curve in self.motion.curves:
            if curve.target == "Model":
                value = self.motion._curve_value(curve, time, end)
                if curve.parameter == "Opacity":
                    # Both reviewed Frameworks write model opacity without fades.
                    model["opacity"] = max(0.0, min(1.0, value))
                else:
                    effects[curve.parameter] = value
        explicit = set()
        for curve in self.motion.curves:
            if curve.target != "Parameter":
                continue
            explicit.add(curve.parameter)
            fade_in = self.motion.fade_in if curve.fade_in is None else curve.fade_in
            fade_out = self.motion.fade_out if curve.fade_out is None else curve.fade_out
            weight = fade_weight(fade_in, fade_out)
            target = self.motion._curve_value(curve, time, end)
            if "EyeBlink" in effects and curve.parameter in self.motion.eye_blink_ids:
                target *= effects["EyeBlink"]
            if "LipSync" in effects and curve.parameter in self.motion.lip_sync_ids:
                target += effects["LipSync"]
            source = values[curve.parameter]
            values[curve.parameter] = self.motion._value(
                curve.parameter, source + (target - source) * weight)
        for effect, ids in (("EyeBlink", self.motion.eye_blink_ids),
                            ("LipSync", self.motion.lip_sync_ids)):
            if effect not in effects:
                continue
            for name in ids:
                if name not in explicit:
                    source = values[name]
                    values[name] = self.motion._value(
                        name, source + (effects[effect] - source) * global_weight)
        for curve in self.motion.curves:
            if curve.target == "PartOpacity":
                value = self.motion._curve_value(curve, time, end)
                if self.motion.part_opacity_behavior == "parameter":
                    # Framework PartOpacity routes through parameters, not parts.
                    values[curve.parameter] = self.motion._value(curve.parameter, value)
                else:
                    # Explicit native correction; it is not literal Framework parity.
                    parts[curve.parameter] = (max(0.0, min(1.0, value))
                        if curve.parameter in self.motion.parts else _virtual_value(value))
        if self.loop and end is not None and loop_fade_in and elapsed >= end:
            # Framework resets its loop fade clock after evaluating this frame.
            self.loop_fade_started = now - time


@dataclass
class _Track:
    entries: list[_Entry] = field(default_factory=list)
    owner: MotionToken | None = None

    def prune(self, now: float):
        self.entries[:] = [entry for entry in self.entries if not entry.finished(now)]
        if not any(entry.token == self.owner for entry in self.entries):
            self.owner = None


class MotionTracks:
    """Independent idle/action ownership with bounded outgoing fade queues.

    New motions replace only their own track. Outgoing entries blend in start
    order, followed by the new owner. Cancellation adds a sine envelope to the
    authored fades; repeated cancellation can shorten but never extend it.
    The repeat profile retains the original prototype behavior. The V2 profile
    adds FPS endpoint correction and optional loop fade restart. Notifications are
    opt-in and require explicit delivery after the owning frame succeeds. The
    reference event interval/reset and V2 loop callback boundaries are retained.
    """

    def __init__(self, parameters: Mapping[str, ParameterBounds], *, parts=(),
                 eye_blink_ids=(), lip_sync_ids=(), part_opacity_behavior="parameter",
                 loop_behavior="repeat", loop_fade_in: bool | None = None,
                 virtual_parameters=(), virtual_parts=(), emit_notifications=False):
        self.parameters = _catalogue(parameters)
        self.parts = _ids(parts, "Part", MAX_PARTS)
        self.virtual_parameters = _virtual_ids(virtual_parameters, self.parameters)
        self.virtual_parts = _virtual_ids(virtual_parts, self.parts, parts=True)
        self._parameter_ids = frozenset((*self.parameters, *self.virtual_parameters))
        self._part_ids = frozenset((*self.parts, *self.virtual_parts))
        parameter_ids = (*self.parameters, *self.virtual_parameters)
        self.eye_blink_ids = _ids(eye_blink_ids, "EyeBlink", MAX_EFFECT_IDS, parameter_ids)
        self.lip_sync_ids = _ids(lip_sync_ids, "LipSync", MAX_EFFECT_IDS, parameter_ids)
        self.part_opacity_behavior = _part_behavior(part_opacity_behavior)
        self.loop_behavior = _loop_behavior(loop_behavior)
        if loop_fade_in is None:
            loop_fade_in = self.loop_behavior == "v2"
        if type(loop_fade_in) is not bool:
            raise MotionValidationError("Loop fade selection must be boolean.")
        self.loop_fade_in = loop_fade_in
        self._tracks = {name: _Track() for name in ("idle", "action")}
        self._owner = object()
        self._generation = 0
        self._last_time = 0.0
        if type(emit_notifications) is not bool:
            raise MotionValidationError("Notification selection must be boolean.")
        self.emit_notifications = emit_notifications
        self._retired_entries = []
        self._notification_admission = object()
        self._notification_sequence = self._delivered_sequence = 0
        self._issued_batches = deque()
        self._issued_count = self._issued_bytes = 0
        self._event_callback = None
        self._event_revision = 0
        self._dispatching = False
        self._last_dispatched_notifications = ()

    @property
    def last_dispatched_notifications(self):
        return self._last_dispatched_notifications

    def _callback(self, callback):
        if callback is not None and (not callable(callback) or not self.emit_notifications):
            raise MotionValidationError("Callbacks require explicit notification delivery and a callable.")
        return callback

    def set_event_callback(self, callback):
        """Register an owner-local observer; no document or IPC value is callable."""
        callback = self._callback(callback)
        self._event_callback = callback
        self._event_revision += 1

    def _prune(self, state, now):
        if self.emit_notifications:
            retiring = [entry for entry in state.entries
                if entry.finished(now) and entry.notification_began and not entry.loop
                and now >= entry.started + entry.motion.duration
                and (entry.stop_started is None or entry.started + entry.motion.duration
                    <= entry.stop_started + entry.stop_duration)]
            if len(self._retired_entries) + len(retiring) > 2 * MAX_ACTIVE_PER_TRACK:
                raise MotionValidationError("Undelivered motion completion history exceeds its limit.")
            self._retired_entries.extend(retiring)
        state.prune(now)

    def _prepare_notifications(self, now):
        if not self.emit_notifications:
            return (), (), 0
        plans, updates = [], []

        def add(kind, entry, value, reason):
            if value is not None:
                _event_value(value)
            if self._issued_count + len(plans) >= MAX_MOTION_NOTIFICATIONS:
                raise MotionValidationError("Undelivered motion notifications exceed their count limit.")
            plans.append((kind, entry, value, reason))

        for entry in (*self._retired_entries,
                      *(item for state in self._tracks.values() for item in state.entries)):
            # An entry never evaluated before its removal did not begin playback.
            if not entry.notification_began and entry.finished(now):
                continue
            if not entry.notification_began:
                add("began", entry, None, None)
            started = entry.started if entry.event_started is None else entry.event_started
            offset = now - started
            natural_end = entry.started + entry.motion.duration
            stop_end = (None if entry.stop_started is None else
                        entry.stop_started + entry.stop_duration)
            expired_stop = stop_end is not None and now >= stop_end
            natural = not entry.loop and now >= natural_end and (
                stop_end is None or natural_end <= stop_end)
            if entry.loop and not expired_stop:
                period = entry.motion.duration + (1.0 / entry.motion.fps
                    if self.loop_behavior == "v2" else 0.0)
                if offset >= period:
                    if self.loop_behavior == "v2":
                        local = offset % period
                        if offset > 0 and local == 0:
                            local = period
                        started = now - local
                        add("finished", entry, None, "loop")
                    else:
                        started = now
            elif natural:
                add("finished", entry, None, "natural")
            # The final evaluated fade frame still checks its user interval;
            # fade expiry does not manufacture a natural completion callback.
            for event in entry.motion.fired_events(entry.event_checked - started, now - started):
                add("user", entry, event.value, None)
            updates.append((entry, started, now))
        if self._issued_count + len(plans) > MAX_MOTION_NOTIFICATIONS:
            raise MotionValidationError("Undelivered motion notifications exceed their count limit.")
        if self._notification_sequence + len(plans) > MAX_NOTIFICATION_SEQUENCE:
            raise MotionValidationError("Motion notification sequence exhausted.")
        documents = [{"kind": kind, "track": entry.token.track,
            "generation": entry.token.generation, "time": now, "value": value, "reason": reason}
            for kind, entry, value, reason in plans]
        size = (len(json.dumps(documents, ensure_ascii=False, allow_nan=False,
            separators=(",", ":")).encode("utf-8")) if plans else 0)
        if self._issued_bytes + size > MAX_NOTIFICATION_BYTES:
            raise MotionValidationError("Undelivered motion notifications exceed their byte limit.")
        return tuple(plans), tuple(updates), size

    def current_notifications(self, notifications):
        """Inspect action revisions; the owning frame must separately be authenticated."""
        if (type(notifications) is not tuple
                or any(type(item) is not MotionNotification
                    or item._admission is not self._notification_admission
                    or item.token._owner is not self._owner
                    or not isinstance(item._entry, _Entry) or item._entry.token is not item.token
                    for item in notifications)):
            raise MotionValidationError("Motion notifications do not belong to this controller.")
        return tuple(item for item in notifications if item._revision == item._entry.revision
            and (item.kind != "user" or item._event_revision == self._event_revision))

    def dispatch_notifications(self, notifications):
        """Deliver an exact issued batch once, after the owning frame commits.

        Observer exceptions yield bounded codes. Consuming before callbacks and
        checking revisions between callbacks fence reentrant ownership changes.
        Notices from an already completed frame retain their endpoint order when
        its finished observer starts a new motion, as in the inspected source.
        """
        if type(notifications) is not tuple:
            raise MotionValidationError("Dispatch requires an issued immutable notification batch.")
        if not notifications:
            self._last_dispatched_notifications = ()
            return ()
        if self._dispatching or not self._issued_batches or self._issued_batches[0][0] is not notifications:
            raise MotionValidationError("Motion notification batch is foreign, replayed or out of order.")
        self.current_notifications(notifications)
        if tuple(_notification_fingerprint(item) for item in notifications) != self._issued_batches[0][2]:
            raise MotionValidationError("Issued motion notification metadata changed.")
        if tuple(item.sequence for item in notifications) != tuple(range(
                self._delivered_sequence + 1, self._delivered_sequence + 1 + len(notifications))):
            raise MotionValidationError("Motion notification sequence is invalid.")
        _, size, fingerprints = self._issued_batches.popleft()
        self._issued_count -= len(notifications)
        self._issued_bytes -= size
        self._delivered_sequence = notifications[-1].sequence
        failures, accepted = [], []
        self._last_dispatched_notifications = ()
        self._dispatching = True
        try:
            for item, expected in zip(notifications, fingerprints, strict=True):
                if not _notification_matches(item, expected, self._owner):
                    if "motion_notification_changed" not in failures:
                        failures.append("motion_notification_changed")
                    continue
                if (item._admission is not self._notification_admission
                        or item._revision != item._entry.revision
                        or item.kind == "user" and item._event_revision != self._event_revision):
                    if "motion_notification_stale" not in failures:
                        failures.append("motion_notification_stale")
                    continue
                accepted.append((item, expected))
                callback = (self._event_callback if item.kind == "user" else
                    item._entry.on_began if item.kind == "began" else item._entry.on_finished)
                if callback is not None:
                    try:
                        callback(item)
                    except Exception:
                        failures.append("motion_callback_failed")
        finally:
            self._dispatching = False
        published = []
        for item, expected in accepted:
            if not _notification_matches(item, expected, self._owner):
                if "motion_notification_changed" not in failures:
                    failures.append("motion_notification_changed")
                continue
            if (item._admission is self._notification_admission and item._revision == item._entry.revision
                    and (item.kind != "user" or item._event_revision == self._event_revision)):
                published.append(MotionNotification(item.kind, item.token, item.time, item.value,
                    item.reason, item.sequence, item._admission, item._entry, item._revision,
                    item._event_revision))
        self._last_dispatched_notifications = tuple(published)
        return tuple(failures)

    def discard_notifications(self):
        """Retire uncommitted observer work without invoking application callbacks."""
        self._issued_batches.clear()
        self._retired_entries.clear()
        self._issued_count = self._issued_bytes = 0
        self._delivered_sequence = self._notification_sequence
        self._notification_admission = object()
        self._last_dispatched_notifications = ()

    def _time(self, now: float) -> float:
        now = _elapsed(now)
        if now < self._last_time:
            raise MotionValidationError("Motion track clocks must be monotonic.")
        return now

    def _start(self, track: str, motion: NativeMotion, now: float,
               *, loop: bool, weight: float, loop_fade_in: bool | None = None,
               on_began=None, on_finished=None) -> MotionToken:
        now = self._time(now)
        on_began, on_finished = self._callback(on_began), self._callback(on_finished)
        weight = _number(weight, "Motion weight", limit=1.0)
        if not 0 <= weight <= 1 or not isinstance(loop, bool):
            raise MotionValidationError("Motion weight must be 0..1 and loop must be boolean.")
        if loop_fade_in is not None and type(loop_fade_in) is not bool:
            raise MotionValidationError("A motion's loop fade selection must be boolean or null.")
        if not isinstance(motion, NativeMotion):
            raise MotionValidationError("Start only an admitted NativeMotion.")
        if (motion.parts != self.parts or motion.eye_blink_ids != self.eye_blink_ids
                or motion.lip_sync_ids != self.lip_sync_ids
                or motion.part_opacity_behavior != self.part_opacity_behavior
                or not set(motion.virtual_parameters) <= set(self.virtual_parameters)
                or not set(motion.virtual_parts) <= set(self.virtual_parts)):
            raise MotionValidationError("Motion channel configuration must match its controller.")
        required_parameters = set(motion.eye_blink_ids + motion.lip_sync_ids)
        required_parameters.update(curve.parameter for curve in motion.curves
                                   if curve.target == "Parameter" or
                                   (curve.target == "PartOpacity"
                                    and self.part_opacity_behavior == "parameter"))
        for name in required_parameters:
            if name in motion.virtual_parameters:
                continue
            if motion.parameters.get(name) != self.parameters.get(name):
                raise MotionValidationError("Motion ranges do not match this Core catalogue.")
        state = self._tracks[track]
        remaining = [entry for entry in state.entries if not entry.finished(now)]
        if len(remaining) >= MAX_ACTIVE_PER_TRACK:
            raise MotionValidationError("Too many outgoing motion fades on this track.")
        if self._generation >= MAX_NOTIFICATION_SEQUENCE:
            raise MotionValidationError("Motion token sequence exhausted.")
        prior = state.owner
        self._prune(state, now)
        for entry in state.entries:
            if entry.token == prior:
                entry.request_stop(now, entry.motion.fade_out)
                entry.revision += 1
        self._generation += 1
        token = MotionToken(track, self._generation, self._owner)
        state.entries.append(_Entry(token, motion, now, loop, weight, loop_fade_in=loop_fade_in,
                                    on_began=on_began, on_finished=on_finished))
        state.owner = token
        self._prune(state, now)
        self._last_time = now
        return token

    def start_idle(self, motion: NativeMotion, now: float, *, loop: bool = True,
                   weight: float = 1.0, loop_fade_in: bool | None = None,
                   on_began=None, on_finished=None) -> MotionToken:
        return self._start("idle", motion, now, loop=loop, weight=weight, loop_fade_in=loop_fade_in,
                           on_began=on_began, on_finished=on_finished)

    def start_action(self, motion: NativeMotion, now: float, *, loop: bool = False,
                     weight: float = 1.0, loop_fade_in: bool | None = None,
                     on_began=None, on_finished=None) -> MotionToken:
        return self._start("action", motion, now, loop=loop, weight=weight, loop_fade_in=loop_fade_in,
                           on_began=on_began, on_finished=on_finished)

    def owns_token(self, token, now):
        """Inspect current and outgoing live entries without pruning or clock mutation."""
        now = self._time(now)
        if type(token) is not MotionToken or token._owner is not self._owner or token.track not in self._tracks:
            return False
        return any(entry.token is token and not entry.finished(now)
                   for entry in self._tracks[token.track].entries)

    def current_token(self, track: str, now: float) -> MotionToken | None:
        """Inspect live ownership without pruning, sampling or advancing clocks."""
        now = self._time(now)
        if type(track) is not str or track not in self._tracks:
            raise MotionValidationError("Choose the idle or action track.")
        state = self._tracks[track]
        return next((entry.token for entry in state.entries
            if entry.token == state.owner and not entry.finished(now)), None)

    def is_finished(self, track: str, now: float) -> bool:
        """Include outgoing fades in the read-only completion query."""
        now = self._time(now)
        if type(track) is not str or track not in self._tracks:
            raise MotionValidationError("Choose the idle or action track.")
        return all(entry.finished(now) for entry in self._tracks[track].entries)

    def cancel(self, token: MotionToken, now: float, *, fade_out: float | None = None) -> bool:
        now = self._time(now)
        duration = None if fade_out is None else _number(fade_out, "Stop fade", limit=MAX_SECONDS)
        if duration is not None and duration < 0:
            raise MotionValidationError("Stop fades cannot be negative.")
        if not isinstance(token, MotionToken):
            raise MotionValidationError("Cancellation requires an owned motion token.")
        if token._owner is not self._owner or token.track not in self._tracks:
            return False
        state = self._tracks[token.track]
        self._prune(state, now)
        changed = False
        for entry in state.entries:
            if entry.token == token:
                changed = entry.request_stop(now, entry.motion.fade_out if duration is None else duration)
                if changed or state.owner == token:
                    entry.revision += 1
                if state.owner == token:
                    state.owner = None
                break
        self._prune(state, now)
        self._last_time = now
        return changed

    def _stop(self, track: str, now: float, fade_out: float) -> bool:
        now = self._time(now)
        duration = _number(fade_out, "Stop fade", limit=MAX_SECONDS)
        if duration < 0:
            raise MotionValidationError("Stop fades cannot be negative.")
        state = self._tracks[track]
        self._prune(state, now)
        changed = False
        for entry in state.entries:
            stopped = entry.request_stop(now, duration)
            if stopped or state.owner == entry.token:
                entry.revision += 1
            changed = stopped or changed
        state.owner = None
        self._prune(state, now)
        self._last_time = now
        return changed

    def stop_action(self, now: float, *, fade_out: float = 0.0) -> bool:
        """Stop all action entries; idle ownership and saved values are preserved."""
        return self._stop("action", now, fade_out)

    def stop_idle(self, now: float, *, fade_out: float = 0.0) -> bool:
        return self._stop("idle", now, fade_out)

    def compose(self, base_values: Mapping[str, float], now: float, *,
                base_part_opacities: Mapping[str, float] | None = None,
                base_model_opacity: float = 1.0) -> MotionFrame:
        now = self._time(now)
        if not isinstance(base_values, Mapping):
            raise MotionValidationError("Saved Core parameter values must be a mapping.")
        if any(name not in self._parameter_ids for name in base_values):
            raise MotionValidationError("Saved values contain a parameter absent from Core.")
        values = {name: bounds.default for name, bounds in self.parameters.items()}
        values.update(dict.fromkeys(self.virtual_parameters, 0.0))
        for name, value in base_values.items():
            values[name] = (self.parameters[name].clamp(_number(value, "Saved parameter value"))
                if name in self.parameters else _virtual_value(value))
        if base_part_opacities is None:
            base_part_opacities = {}
        if (not isinstance(base_part_opacities, Mapping)
                or any(name not in self._part_ids for name in base_part_opacities)):
            raise MotionValidationError("Saved part values must belong to the current Core catalogue.")
        parts = {name: 1.0 for name in self.parts}
        parts.update(dict.fromkeys(self.virtual_parts, 0.0))
        for name, value in base_part_opacities.items():
            parts[name] = (max(0.0, min(1.0, _number(value, "Saved part opacity")))
                if name in self.parts else _virtual_value(value))
        model = {"opacity": max(0.0, min(1.0, _number(base_model_opacity, "Saved model opacity")))}
        plans, notification_updates, notification_bytes = self._prepare_notifications(now)
        for state in self._tracks.values():
            state.prune(now)
        for entry in self._tracks["idle"].entries:
            entry.apply(values, parts, model, now, self.loop_behavior, self.loop_fade_in)
        idle_values = MappingProxyType(dict(values))
        idle_parts = MappingProxyType(dict(parts))
        idle_opacity = model["opacity"]
        for entry in self._tracks["action"].entries:
            entry.apply(values, parts, model, now, self.loop_behavior, self.loop_fade_in)
        notifications = tuple(MotionNotification(kind, entry.token, now, value, reason,
            self._notification_sequence + index + 1, self._notification_admission,
            entry, entry.revision, self._event_revision)
            for index, (kind, entry, value, reason) in enumerate(plans))
        for entry, started, checked in notification_updates:
            entry.notification_began = True
            entry.event_started, entry.event_checked = started, checked
        self._retired_entries.clear()
        if notifications:
            self._notification_sequence += len(notifications)
            self._issued_batches.append((notifications, notification_bytes,
                                         tuple(_notification_fingerprint(item) for item in notifications)))
            self._issued_count += len(notifications)
            self._issued_bytes += notification_bytes
        self._last_time = now
        return MotionFrame(idle_values, MappingProxyType(values),
                           self._tracks["idle"].owner, self._tracks["action"].owner,
                           idle_parts, MappingProxyType(dict(parts)), idle_opacity, model["opacity"], notifications)
