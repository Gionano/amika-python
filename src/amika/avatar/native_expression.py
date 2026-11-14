"""Bounded exp3 blending above copied Native Core parameter values.

The public exp3 format and read-only CubismExpressionMotion/Manager sources
were consulted for Add/Multiply/Overwrite, fade defaults and component
crossfades, including the reference's per-expression overwrite-base reset.
This independently authored Python controller owns its cancellation
tokens and bounded outgoing queue. Explicit cancellation uses a continuous sine
envelope; it does not claim complete Framework or authored-bank parity.

Every frame starts from the caller's motion-composed parameter snapshot. The
controller never loads native code/files and never saves expression offsets as
the next frame's base. Unknown blend strings recover as Add, as in the reference.
Missing Core parameters reject by default; explicit ignore records their IDs.
Explicit registered virtual IDs retain finite float32 values without Core bounds.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
import math
from types import MappingProxyType

from .native_motion import ParameterRange


MAX_EXPRESSION_PARAMETERS = 2048
MAX_CORE_PARAMETERS = 8192
MAX_ACTIVE_EXPRESSIONS = 16
MAX_FADE_SECONDS = 3600.0
MAX_VALUE = 1_000_000_000.0
MAX_CLOCK = 1_000_000_000_000.0
_MISSING = object()
_BLENDS = frozenset({"Add", "Multiply", "Overwrite"})


class ExpressionValidationError(ValueError):
    """An expression or frame cannot safely use this Core catalogue."""


def _number(value, label, *, limit=MAX_VALUE):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ExpressionValidationError(f"{label} must be a finite number.")
    try:
        result = float(value)
    except OverflowError as error:
        raise ExpressionValidationError(f"{label} exceeds its numeric limit.") from error
    if not math.isfinite(result) or abs(result) > limit:
        raise ExpressionValidationError(f"{label} must be finite and bounded.")
    return result


def _id(value):
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ExpressionValidationError("Expression IDs must be nonempty strings without NUL.")
    try:
        length = len(value.encode("utf-8"))
    except UnicodeError as error:
        raise ExpressionValidationError("Expression IDs must be UTF-8.") from error
    if length > 256:
        raise ExpressionValidationError("Expression IDs exceed 256 UTF-8 bytes.")
    return value


def _catalogue(parameters):
    if not isinstance(parameters, Mapping) or len(parameters) > MAX_CORE_PARAMETERS:
        raise ExpressionValidationError("A bounded structural Core catalogue is required.")
    result = {}
    for identity, bounds in parameters.items():
        identity = _id(identity)
        try:
            minimum = _number(bounds.minimum, "Parameter minimum")
            maximum = _number(bounds.maximum, "Parameter maximum")
            default = _number(bounds.default, "Parameter default")
        except AttributeError as error:
            raise ExpressionValidationError("Core ranges require minimum/maximum/default.") from error
        if not minimum <= default <= maximum:
            raise ExpressionValidationError("Core ranges must contain their default value.")
        result[identity] = ParameterRange(minimum, maximum, default)
    return MappingProxyType(result)


def _fade(value):
    if value is _MISSING:
        return 1.0
    result = _number(value, "Expression fade", limit=MAX_FADE_SECONDS)
    # ACubismMotion's easing clamps negative fade progress to zero. Reject it
    # at admission instead of creating an expression that never becomes visible.
    if result < 0:
        raise ExpressionValidationError("Expression fades must be nonnegative.")
    return result


def _clock(value):
    result = _number(value, "Expression clock", limit=MAX_CLOCK)
    if result < 0:
        raise ExpressionValidationError("Expression clocks must be nonnegative.")
    return result


def _ease(fraction):
    fraction = min(1.0, max(0.0, fraction))
    return 0.5 - 0.5 * math.cos(math.pi * fraction)


@dataclass(frozen=True)
class ExpressionParameter:
    id: str
    value: float
    blend: str = "Add"

    def __post_init__(self):
        _id(self.id)
        object.__setattr__(self, "value", _number(self.value, "Expression value"))
        if not isinstance(self.blend, str) or self.blend not in _BLENDS:
            raise ExpressionValidationError("Constructed expression blends must be admitted.")


@dataclass(frozen=True)
class NativeExpression:
    fade_in: float
    fade_out: float
    values: tuple[ExpressionParameter, ...]
    parameters: Mapping[str, ParameterRange] = field(repr=False)
    skipped_parameters: tuple[str, ...] = ()
    virtual_parameters: tuple[str, ...] = ()
    _by_id: Mapping[str, ExpressionParameter] = field(init=False, repr=False)

    def __post_init__(self):
        object.__setattr__(self, "fade_in", _fade(self.fade_in))
        object.__setattr__(self, "fade_out", _fade(self.fade_out))
        if (not isinstance(self.values, tuple)
                or len(self.values) > MAX_EXPRESSION_PARAMETERS
                or any(not isinstance(value, ExpressionParameter) for value in self.values)):
            raise ExpressionValidationError("Expressions require bounded immutable parameter entries.")
        catalogue = _catalogue(self.parameters)
        virtual = _virtual_ids(self.virtual_parameters, catalogue)
        names = set()
        for value in self.values:
            if value.id in names or value.id not in catalogue and value.id not in virtual:
                raise ExpressionValidationError("Expression parameters must be unique and explicitly admitted.")
            names.add(value.id)
        if (not isinstance(self.skipped_parameters, tuple)
                or len(self.skipped_parameters) + len(self.values) > MAX_EXPRESSION_PARAMETERS):
            raise ExpressionValidationError("Skipped expression IDs must be an immutable bounded tuple.")
        for identity in self.skipped_parameters:
            _id(identity)
            if identity in names or identity in catalogue or identity in virtual:
                raise ExpressionValidationError("Skipped IDs must be unique and absent from Core.")
            names.add(identity)
        object.__setattr__(self, "parameters", catalogue)
        object.__setattr__(self, "virtual_parameters", virtual)
        object.__setattr__(self, "_by_id", MappingProxyType({value.id: value for value in self.values}))


def _virtual_ids(values, parameters):
    from .native_virtual import admit_virtual_ids
    try:
        return admit_virtual_ids(values, known_ids=tuple(parameters))
    except ValueError as error:
        raise ExpressionValidationError("Virtual expression IDs require explicit bounded admission.") from error


def _virtual_value(value):
    from .native_virtual import admit_virtual_value
    try:
        return admit_virtual_value(value)
    except ValueError as error:
        raise ExpressionValidationError("Virtual expression value exceeds finite float32 storage.") from error


def parse_expression(document, parameters, *, missing_parameters="reject", virtual_parameters=()):
    """Admit copied exp3 data; no file or native access occurs here.

    ``ignore`` is an explicit missing-ID fallback. Ignored entries remain
    validated and their IDs are returned in ``skipped_parameters``.
    ``virtual`` uses only the separately registered immutable ID tuple. Its
    values never inherit fabricated minimum/maximum/default Core bounds.
    """
    catalogue = _catalogue(parameters)
    if missing_parameters not in ("reject", "ignore", "virtual"):
        raise ExpressionValidationError("Choose reject, ignore or explicit virtual expression parameters.")
    virtual = _virtual_ids(virtual_parameters, catalogue)
    if virtual and missing_parameters != "virtual":
        raise ExpressionValidationError("Virtual expression IDs require explicit virtual mode.")
    if not isinstance(document, dict):
        raise ExpressionValidationError("Expression metadata must be an object.")
    if "Type" in document and document["Type"] != "Live2D Expression":
        raise ExpressionValidationError("Expected a Live2D Expression document.")
    entries = document.get("Parameters")
    if not isinstance(entries, list) or len(entries) > MAX_EXPRESSION_PARAMETERS:
        raise ExpressionValidationError("Expression Parameters must be a bounded array.")
    values, skipped, names = [], [], set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise ExpressionValidationError("Each expression parameter must be an object.")
        identity = _id(entry.get("Id"))
        if identity in names:
            raise ExpressionValidationError("Duplicate expression parameters are not admitted.")
        names.add(identity)
        value = _number(entry.get("Value"), "Expression value")
        blend = entry.get("Blend")
        if blend is not None and not isinstance(blend, str):
            raise ExpressionValidationError("Expression Blend must be a string or null.")
        blend = blend if blend in _BLENDS else "Add"
        if identity not in catalogue:
            if missing_parameters == "reject":
                raise ExpressionValidationError("Expression parameter is absent from Core.")
            if missing_parameters == "ignore":
                skipped.append(identity)
            elif identity not in virtual:
                raise ExpressionValidationError("Expression parameter is not a registered virtual ID.")
            else:
                values.append(ExpressionParameter(identity, value, blend))
        else:
            values.append(ExpressionParameter(identity, value, blend))
    return NativeExpression(_fade(document.get("FadeInTime", _MISSING)),
        _fade(document.get("FadeOutTime", _MISSING)), tuple(values), catalogue, tuple(skipped), virtual)


@dataclass(frozen=True)
class ExpressionToken:
    generation: int
    _owner: object = field(repr=False)


@dataclass
class _Entry:
    token: ExpressionToken
    expression: NativeExpression
    started: float
    weight: float
    stopped: float | None = None
    stop_duration: float = 0.0
    stop_scale: float = 1.0

    def stop_weight(self, now):
        if self.stopped is None:
            return 1.0
        if self.stop_duration == 0:
            return 0.0
        return self.stop_scale * _ease(1 - (now - self.stopped) / self.stop_duration)

    def envelope(self, now):
        if self.stopped is not None:
            return self.stop_weight(now)
        duration = self.expression.fade_in
        incoming = 1.0 if duration == 0 else _ease((now - self.started) / duration)
        return self.weight * incoming

    def finished(self, now):
        return self.stopped is not None and now >= self.stopped + self.stop_duration

    def request_stop(self, now, duration):
        if self.stopped is not None and self.stopped + self.stop_duration <= now + duration:
            return False
        self.stop_scale = self.envelope(now)
        self.stopped, self.stop_duration = now, duration
        return True


class ExpressionController:
    """Own expressions independently of idle/action motions and composed bases.

    Replacement crossfades Add/Multiply/Overwrite components in start order,
    including neutral components for parameters missing from the incoming
    expression. Cancellation is owned, continuous and never lengthens a prior
    stop. An explicit neutral selection calls ``stop(now)``.
    """

    def __init__(self, parameters, *, virtual_parameters=()):
        self.parameters = _catalogue(parameters)
        self.virtual_parameters = _virtual_ids(virtual_parameters, self.parameters)
        self._virtual_ids = frozenset(self.virtual_parameters)
        self._entries = []
        self._owner = object()
        self._token = None
        self._generation = 0
        self._last_time = 0.0

    @property
    def current_token(self):
        return self._token

    @property
    def is_clear(self):
        """Read current and outgoing ownership without sampling the clock."""
        return self._token is None and not self._entries

    def _time(self, now):
        now = _clock(now)
        if now < self._last_time:
            raise ExpressionValidationError("Expression clocks must be monotonic.")
        return now

    def _prune(self, now):
        self._entries[:] = [entry for entry in self._entries if not entry.finished(now)]
        if not any(entry.token == self._token for entry in self._entries):
            self._token = None

    def start(self, expression, now, *, weight=1.0):
        now = self._time(now)
        weight = _number(weight, "Expression weight", limit=1.0)
        if weight < 0:
            raise ExpressionValidationError("Expression weight must be from zero through one.")
        if not isinstance(expression, NativeExpression):
            raise ExpressionValidationError("Start only an admitted NativeExpression.")
        for value in expression.values:
            if (value.id in expression.virtual_parameters and value.id not in self._virtual_ids
                    or value.id not in expression.virtual_parameters
                    and expression.parameters.get(value.id) != self.parameters.get(value.id)):
                raise ExpressionValidationError("Expression ranges differ from this Core catalogue.")
        if any(identity in self.parameters or identity in self._virtual_ids
                for identity in expression.skipped_parameters):
            raise ExpressionValidationError("Skipped expression IDs are present in this Core catalogue.")
        if any(identity not in self._virtual_ids for identity in expression.virtual_parameters):
            raise ExpressionValidationError("Virtual expression IDs differ from this explicit catalogue.")
        remaining = [entry for entry in self._entries if not entry.finished(now)]
        if len(remaining) >= MAX_ACTIVE_EXPRESSIONS:
            raise ExpressionValidationError("Too many outgoing expression fades.")
        self._prune(now)
        for entry in self._entries:
            if entry.token == self._token:
                entry.request_stop(now, entry.expression.fade_out)
        self._generation += 1
        token = ExpressionToken(self._generation, self._owner)
        self._entries.append(_Entry(token, expression, now, weight))
        self._token = token
        self._prune(now)
        self._last_time = now
        return token

    def cancel(self, token, now, *, fade_out=None):
        now = self._time(now)
        duration = None if fade_out is None else _fade(fade_out)
        if not isinstance(token, ExpressionToken):
            raise ExpressionValidationError("Cancellation requires an expression token.")
        if token._owner is not self._owner:
            return False
        self._prune(now)
        changed = False
        for entry in self._entries:
            if entry.token == token:
                changed = entry.request_stop(now,
                    entry.expression.fade_out if duration is None else duration)
                if self._token == token:
                    self._token = None
                break
        self._prune(now)
        self._last_time = now
        return changed

    def stop(self, now, *, fade_out=0.0):
        now = self._time(now)
        duration = _fade(fade_out)
        self._prune(now)
        changed = False
        for entry in self._entries:
            changed = entry.request_stop(now, duration) or changed
        self._token = None
        self._prune(now)
        self._last_time = now
        return changed

    def compose(self, base_values, now):
        now = self._time(now)
        if not isinstance(base_values, Mapping):
            raise ExpressionValidationError("Expression base values require a mapping.")
        if any(identity not in self.parameters and identity not in self._virtual_ids for identity in base_values):
            raise ExpressionValidationError("Expression base values contain IDs absent from Core.")
        base = {identity: bounds.default for identity, bounds in self.parameters.items()}
        base.update({identity: 0.0 for identity in self.virtual_parameters})
        for identity, value in base_values.items():
            base[identity] = (self.parameters[identity].clamp(_number(value, "Expression base value"))
                if identity in self.parameters else _virtual_value(value))
        remaining = [entry for entry in self._entries if not entry.finished(now)]
        token = self._token if any(entry.token == self._token for entry in remaining) else None
        if not remaining:
            self._entries[:] = remaining
            self._token = token
            self._last_time = now
            return MappingProxyType(base)

        envelopes = [entry.envelope(now) for entry in remaining]
        active = [(entry, envelope) for entry, envelope in zip(remaining, envelopes)
                  if envelope > 0]
        affected = {value.id for entry, _ in active for value in entry.expression.values}
        outer_weight = min(1.0, sum(envelopes))
        for identity in affected:
            additive, multiplier, overwrite = 0.0, 1.0, base[identity]
            for index, (entry, envelope) in enumerate(active):
                target_add, target_multiply, target_overwrite = 0.0, 1.0, base[identity]
                value = entry.expression._by_id.get(identity)
                if value is not None:
                    if value.blend == "Add":
                        target_add = value.value
                    elif value.blend == "Multiply":
                        target_multiply = value.value
                    else:
                        target_overwrite = value.value
                if index == 0:
                    additive, multiplier, overwrite = target_add, target_multiply, target_overwrite
                else:
                    additive += (target_add - additive) * envelope
                    multiplier += (target_multiply - multiplier) * envelope
                    # The inspected manager refreshes overwrite from the
                    # motion-composed base for every queued expression.
                    overwrite = base[identity] + (target_overwrite - base[identity]) * envelope
            # CubismModel clamps the expression manager's aggregate target
            # before its weighted set, rather than clamping the blended result.
            target = (overwrite + additive) * multiplier
            if identity in self.parameters:
                target = self.parameters[identity].clamp(target)
            result = base[identity] + (target - base[identity]) * outer_weight
            if not math.isfinite(result):
                raise ExpressionValidationError("Expression composition produced a nonfinite value.")
            base[identity] = (self.parameters[identity].clamp(result)
                if identity in self.parameters else _virtual_value(result))
        # A fully faded-in replacement no longer needs older expressions. Keep
        # stopped or weighted latest entries until their own envelopes retire.
        latest = remaining[-1]
        if (len(remaining) > 1 and latest.token == token
                and envelopes[-1] >= 1.0):
            remaining = [latest]
        self._entries[:] = remaining
        self._token = token
        self._last_time = now
        return MappingProxyType(base)
