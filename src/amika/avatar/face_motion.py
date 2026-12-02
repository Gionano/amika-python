"""Pure blink, breath and mouth components at the authored frame insertion points.

Independently authored Python. The read-only companion and Cubism Framework
effect sources were consulted for timing, additive breath and default settings.
The components own no native model, GUI, device, clock or files. Callers supply
fresh parameter values each frame; their saved idle base remains separate.
Missing selected IDs are ignored explicitly, without virtual parameter state.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
import math
import random
from types import MappingProxyType
from typing import NamedTuple
from weakref import WeakKeyDictionary

from .native_motion import MAX_PARAMETERS, ParameterRange


MAX_FACE_PARAMETERS = 64
MAX_SECONDS = 1_000_000_000.0
MAX_FRAME_DELTA = .25


class _PreparedCatalogue:
    """Opaque lifetime token; admitted state never lives in caller attributes."""

    __slots__ = ("__weakref__",)


class _PreparedRange(NamedTuple):
    minimum: float
    maximum: float
    default: float

    def clamp(self, value):
        return max(self.minimum, min(self.maximum, value))


_prepared_catalogues = WeakKeyDictionary()


class FaceMotionError(ValueError):
    """A face component input cannot be evaluated safely."""


def _number(value, label, *, maximum=MAX_SECONDS):
    if type(value) not in (int, float):
        raise FaceMotionError(f"{label} must be a finite number.")
    try:
        value = float(value)
    except OverflowError:
        raise FaceMotionError(f"{label} exceeds its numeric limit.") from None
    if not math.isfinite(value) or abs(value) > maximum:
        raise FaceMotionError(f"{label} exceeds its numeric limit.")
    return value


def _identifier(value):
    if type(value) is not str or not value or "\0" in value:
        raise FaceMotionError("Face parameter IDs must be nonempty strings without NUL.")
    try:
        if len(value.encode("utf-8")) > 256:
            raise FaceMotionError("Face parameter IDs exceed their length limit.")
    except UnicodeError:
        raise FaceMotionError("Face parameter IDs must be valid UTF-8.") from None
    return value


def _positive_duration(value, label):
    value = _number(value, label, maximum=3600)
    if value < 1e-6:
        raise FaceMotionError(f"{label} must be at least one microsecond.")
    return value


def _delta(value):
    value = _number(value, "Frame delta", maximum=MAX_FRAME_DELTA)
    if value < 0:
        raise FaceMotionError("Frame delta cannot be negative.")
    return value


def _frame(values, catalogue):
    if type(catalogue) is _PreparedCatalogue:
        admitted = _prepared_catalogues.get(catalogue)
        if admitted is None:
            raise FaceMotionError("The prepared face catalogue is not admitted.")
        names, bounds = admitted
        if not isinstance(values, Mapping) or set(values) != names:
            raise FaceMotionError("Face composition requires a complete parameter frame.")
        result = {name: limits.clamp(_number(values[name], "Parameter value"))
            for name, limits in bounds.items()}
        return result, bounds
    if not isinstance(catalogue, Mapping) or len(catalogue) > MAX_PARAMETERS:
        raise FaceMotionError("A bounded parameter catalogue is required.")
    if not isinstance(values, Mapping) or set(values) != set(catalogue):
        raise FaceMotionError("Face composition requires a complete parameter frame.")
    bounds = {}
    result = {}
    for name, parameter in catalogue.items():
        _identifier(name)
        try:
            limits = ParameterRange(parameter.minimum, parameter.maximum, parameter.default)
        except (AttributeError, ValueError):
            raise FaceMotionError("Invalid face parameter range.") from None
        bounds[name] = limits
        result[name] = limits.clamp(_number(values[name], "Parameter value"))
    return result, bounds


def prepare_face_catalogue(catalogue):
    """Detach immutable face bounds once for an explicitly owned catalogue.

    Ordinary catalogue inputs still receive complete admission on every frame.
    Prepared state contains no caller-owned bounds, dictionaries or callbacks.
    A token made outside this function has no admitted state.
    """
    if not isinstance(catalogue, Mapping) or len(catalogue) > MAX_PARAMETERS:
        raise FaceMotionError("A bounded parameter catalogue is required.")
    bounds = {}
    for index, (name, parameter) in enumerate(catalogue.items()):
        name = _identifier(name)
        if index >= MAX_PARAMETERS or name in bounds:
            raise FaceMotionError("Prepared face parameters must be bounded and unique.")
        try:
            limits = ParameterRange(parameter.minimum, parameter.maximum, parameter.default)
        except (AttributeError, ValueError):
            raise FaceMotionError("Invalid face parameter range.") from None
        bounds[name] = _PreparedRange(limits.minimum, limits.maximum, limits.default)
    token = _PreparedCatalogue()
    _prepared_catalogues[token] = (frozenset(bounds), MappingProxyType(bounds))
    return token


def _advance(elapsed, delta):
    return _number(elapsed + delta, "Face elapsed time")


class BlinkState(Enum):
    FIRST = "first"
    INTERVAL = "interval"
    CLOSING = "closing"
    CLOSED = "closed"
    OPENING = "opening"


class BlinkController:
    """One blink state transition per caller frame, including zero-delta frames.

    Parameter selection and fallback are the caller's model-capability decision.
    A first frame opens the supplied eyes. Waiting uses strict comparison, and
    completed phases start the next phase at the current frame time rather than
    carrying overshoot. The random callback must return a finite value in [0,1).
    """

    def __init__(self, ids, *, random_source=None, interval=4, closing=.1,
                 closed=.05, opening=.15):
        if not isinstance(ids, Sequence) or isinstance(ids, (str, bytes)):
            raise FaceMotionError("Blink IDs must be a bounded sequence.")
        if len(ids) > MAX_FACE_PARAMETERS:
            raise FaceMotionError("Too many blink parameters.")
        self.ids = tuple(dict.fromkeys(_identifier(name) for name in ids))
        self.interval = _number(interval, "Blink interval", maximum=3600)
        if self.interval < .5:
            raise FaceMotionError("Blink interval must be at least half a second.")
        self.closing = _positive_duration(closing, "Blink closing duration")
        self.closed = _positive_duration(closed, "Blink closed duration")
        self.opening = _positive_duration(opening, "Blink opening duration")
        self._random = random.random if random_source is None else random_source
        if not callable(self._random):
            raise FaceMotionError("Blink random source must be callable.")
        self.reset()

    def reset(self):
        self._elapsed = 0.0
        self._state = BlinkState.FIRST
        self._state_started = 0.0
        self._next_blink = 0.0

    @property
    def elapsed(self):
        return self._elapsed

    @property
    def state(self):
        return self._state

    def _schedule(self, now):
        value = _number(self._random(), "Blink random sample", maximum=1)
        if not 0 <= value < 1:
            raise FaceMotionError("Blink random sample must lie in [0,1).")
        return _number(now + value * (2 * self.interval - 1), "Next blink time")

    def apply(self, values, catalogue, delta):
        result, bounds = _frame(values, catalogue)
        now = _advance(self._elapsed, _delta(delta))
        state, started, next_blink = self._state, self._state_started, self._next_blink
        value = 1.0
        if state is BlinkState.FIRST:
            state, next_blink = BlinkState.INTERVAL, self._schedule(now)
        elif state is BlinkState.INTERVAL:
            if next_blink < now:
                state, started = BlinkState.CLOSING, now
        elif state is BlinkState.CLOSING:
            progress = (now - started) / self.closing
            if progress >= 1:
                progress, state, started = 1.0, BlinkState.CLOSED, now
            value = 1 - progress
        elif state is BlinkState.CLOSED:
            if (now - started) / self.closed >= 1:
                state, started = BlinkState.OPENING, now
            value = 0.0
        elif state is BlinkState.OPENING:
            progress = (now - started) / self.opening
            if progress >= 1:
                progress, state = 1.0, BlinkState.INTERVAL
                next_blink = self._schedule(now)
            value = progress
        for name in self.ids:
            if name in bounds:
                result[name] = bounds[name].clamp(value)
        self._elapsed, self._state = now, state
        self._state_started, self._next_blink = started, next_blink
        return result


@dataclass(frozen=True)
class BreathParameter:
    parameter_id: str
    offset: float
    peak: float
    cycle: float
    weight: float

    def __post_init__(self):
        object.__setattr__(self, "parameter_id", _identifier(self.parameter_id))
        for name in ("offset", "peak", "weight"):
            object.__setattr__(self, name, _number(getattr(self, name), f"Breath {name}"))
        object.__setattr__(self, "cycle", _positive_duration(self.cycle, "Breath cycle"))
        if not 0 <= self.weight <= 1:
            raise FaceMotionError("Breath weight must lie in [0,1].")


DEFAULT_BREATH_PARAMETERS = (
    BreathParameter("ParamAngleX", 0, 8, 6.5345, .35),
    BreathParameter("ParamAngleY", 0, 5, 3.5345, .3),
    BreathParameter("ParamAngleZ", 0, 6, 5.5345, .3),
    BreathParameter("ParamBreath", .5, .5, 3.2345, 1),
)


class BreathController:
    """Add weighted sinusoidal breath to each fresh frame, then clamp its range."""

    def __init__(self, parameters=None):
        parameters = DEFAULT_BREATH_PARAMETERS if parameters is None else parameters
        if (not isinstance(parameters, Sequence) or isinstance(parameters, (str, bytes))
                or len(parameters) > MAX_FACE_PARAMETERS
                or any(type(item) is not BreathParameter for item in parameters)):
            raise FaceMotionError("Breath parameters must be a bounded BreathParameter sequence.")
        self.parameters = tuple(parameters)
        self.reset()

    def reset(self):
        self._elapsed = 0.0

    @property
    def elapsed(self):
        return self._elapsed

    def apply(self, values, catalogue, delta):
        result, bounds = _frame(values, catalogue)
        now = _advance(self._elapsed, _delta(delta))
        for parameter in self.parameters:
            name = parameter.parameter_id
            if name not in bounds:
                continue
            offset = (parameter.offset + parameter.peak * math.sin(
                now * 2 * math.pi / parameter.cycle)) * parameter.weight
            result[name] = bounds[name].clamp(result[name] + offset)
        self._elapsed = now
        return result


class MouthController:
    """Persist amplitude smoothing separately from the fresh parameter base.

    The selected mouth parameter is overwritten after breath. ``None`` disables
    parameter writes explicitly. No other mouth parameter is selected implicitly.
    An absent selected ID is ignored while amplitude smoothing still advances.
    """

    def __init__(self, parameter_id="ParamMouthOpenY", *, smoothing=14):
        self.parameter_id = None if parameter_id is None else _identifier(parameter_id)
        self.smoothing = _number(smoothing, "Mouth smoothing", maximum=1000)
        if self.smoothing < 0:
            raise FaceMotionError("Mouth smoothing cannot be negative.")
        self.reset()

    def reset(self):
        self._smoothed = 0.0

    @property
    def smoothed(self):
        return self._smoothed

    def sample(self, level, delta) -> float:
        """Advance normalized amplitude without composing a parameter frame."""
        level = min(1.0, max(0.0, _number(level, "Mouth level")))
        delta = _delta(delta)
        self._smoothed += (level - self._smoothed) * (1 - math.exp(-self.smoothing * delta))
        return self._smoothed

    def apply(self, values, catalogue, level, delta):
        result, bounds = _frame(values, catalogue)
        value = self.sample(level, delta)
        if self.parameter_id in bounds:
            result[self.parameter_id] = bounds[self.parameter_id].clamp(value)
        return result
