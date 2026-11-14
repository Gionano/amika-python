"""Bounded physics3 evaluation for the optional native animation path.

The public physics3 format and read-only Cubism Framework physics/math sources
were consulted for normalization, pendulum equations and fixed-step timing.
This independently authored Python module loads no files, native code or devices.
The consulted sources retain Live2D's Open Software Agreement:
https://www.live2d.com/eula/live2d-open-software-license-agreement_en.html.

Compatibility deliberately retains the inspected reference's range-midpoint
normalization, sequential coordinate rotation and zero X/Y output scale. The
reference only assigns its angle scale from JSON; a corrected translation-scale
profile would be a separate change. Metadata forces are retained; runtime options
default to gravity (0,-1) and no wind, as in that reference. Explicit stabilization
settles strands without advancing time; the reference application never invokes
it automatically. Full visual/controller parity remains separate acceptance.
"""

from collections.abc import Mapping
from dataclasses import dataclass
import math
import struct
from types import MappingProxyType


MAX_PARAMETERS = 8192
MAX_SETTINGS = 128
MAX_INPUTS = 4096
MAX_OUTPUTS = 4096
MAX_PARTICLES = 4096
MAX_FPS = 120.0
MAX_DELTA = 1.0
MAX_WORK = 300_000
_KINDS = frozenset({"X", "Y", "Angle"})
_FLOAT32 = struct.Struct("<f")


class PhysicsValidationError(ValueError):
    """A physics definition or frame cannot be safely evaluated."""


class UnsupportedPhysicsError(PhysicsValidationError):
    """The selected physics requires unsupported target semantics."""


def _number(value, label, *, maximum=1_000_000.0, minimum=None):
    if isinstance(value, bool) or not isinstance(value, (float, int)):
        raise PhysicsValidationError(f"{label} must be a finite number.")
    try:
        result = float(value)
    except OverflowError:
        raise PhysicsValidationError(f"{label} exceeds its limit.") from None
    if not math.isfinite(result) or abs(result) > maximum or (minimum is not None and result < minimum):
        raise PhysicsValidationError(f"{label} exceeds its finite range.")
    return result


def _count(value, label, maximum):
    if type(value) is not int or not 0 <= value <= maximum:
        raise PhysicsValidationError(f"{label} must be a bounded integer.")
    return value


def _id(value):
    if not isinstance(value, str) or not value or "\0" in value:
        raise PhysicsValidationError("Physics IDs must be nonempty strings without NUL.")
    try:
        length = len(value.encode("utf-8"))
    except UnicodeError:
        raise PhysicsValidationError("Physics IDs must be valid UTF-8.") from None
    if length > 256:
        raise PhysicsValidationError("Physics IDs exceed their length limit.")
    return value


def _object(value, label):
    if not isinstance(value, dict):
        raise PhysicsValidationError(f"{label} must be an object.")
    return value


def _list(value, label, maximum):
    if not isinstance(value, list) or len(value) > maximum:
        raise PhysicsValidationError(f"{label} must be a bounded list.")
    return value


def _vector(value, label):
    data = _object(value, label)
    return (_number(data.get("X"), label), _number(data.get("Y"), label))


def _tuple_vector(value, label):
    if not isinstance(value, tuple) or len(value) != 2:
        raise PhysicsValidationError(f"{label} requires an immutable vector.")
    return tuple(_number(item, label) for item in value)


def _reflect(value):
    if type(value) is not bool:
        raise PhysicsValidationError("Physics reflection must be boolean.")
    return value


def _kind(value):
    if type(value) is not str or value not in _KINDS:
        raise UnsupportedPhysicsError("Physics components must be X, Y or Angle.")
    return value


def _f32(value):
    if not math.isfinite(value):
        raise PhysicsValidationError("Physics evaluation produced a nonfinite value.")
    try:
        return _FLOAT32.unpack(_FLOAT32.pack(value))[0]
    except (OverflowError, struct.error):
        raise PhysicsValidationError("Physics evaluation exceeded float32 storage.") from None


@dataclass(frozen=True)
class PhysicsRange:
    minimum: float
    maximum: float
    default: float

    def __post_init__(self):
        for name in ("minimum", "maximum", "default"):
            object.__setattr__(self, name, _number(getattr(self, name), "Physics range"))
        if not self.minimum <= self.default <= self.maximum:
            raise PhysicsValidationError("Physics ranges must contain their default.")

    def clamp(self, value):
        return max(self.minimum, min(self.maximum, value))


def _catalogue(parameters):
    if not isinstance(parameters, Mapping) or len(parameters) > MAX_PARAMETERS:
        raise PhysicsValidationError("A bounded Core parameter catalogue is required.")
    result = {}
    for name, bounds in parameters.items():
        name = _id(name)
        try:
            result[name] = PhysicsRange(bounds.minimum, bounds.maximum, bounds.default)
        except AttributeError:
            raise PhysicsValidationError("Parameters require actual Core bounds.") from None
    return MappingProxyType(result)


@dataclass(frozen=True)
class PhysicsInput:
    parameter: str
    kind: str
    weight: float
    reflect: bool

    def __post_init__(self):
        _id(self.parameter)
        _kind(self.kind)
        object.__setattr__(self, "weight", _number(self.weight, "Input weight", maximum=100, minimum=0))
        _reflect(self.reflect)


@dataclass(frozen=True)
class PhysicsOutput:
    parameter: str
    kind: str
    vertex: int
    scale: float
    weight: float
    reflect: bool

    def __post_init__(self):
        _id(self.parameter)
        _kind(self.kind)
        _count(self.vertex, "Output vertex", MAX_PARTICLES)
        object.__setattr__(self, "scale", _number(self.scale, "Output scale"))
        object.__setattr__(self, "weight", _number(self.weight, "Output weight", maximum=100, minimum=0))
        _reflect(self.reflect)

    @property
    def effective_scale(self):
        return self.scale if self.kind == "Angle" else 0.0


@dataclass(frozen=True)
class PhysicsParticle:
    position: tuple[float, float]
    mobility: float
    delay: float
    acceleration: float
    radius: float

    def __post_init__(self):
        object.__setattr__(self, "position", _tuple_vector(self.position, "Particle position"))
        for name, maximum in (("mobility", 1), ("delay", 100), ("acceleration", 1000), ("radius", 1000000)):
            object.__setattr__(self, name, _number(getattr(self, name), name, maximum=maximum, minimum=0))


@dataclass(frozen=True)
class PhysicsSetting:
    id: str
    position: PhysicsRange
    angle: PhysicsRange
    inputs: tuple[PhysicsInput, ...]
    outputs: tuple[PhysicsOutput, ...]
    particles: tuple[PhysicsParticle, ...]

    def __post_init__(self):
        _id(self.id)
        if not isinstance(self.position, PhysicsRange) or not isinstance(self.angle, PhysicsRange):
            raise PhysicsValidationError("Normalization requires validated ranges.")
        for name, kind, maximum in (("inputs", PhysicsInput, MAX_INPUTS), ("outputs", PhysicsOutput, MAX_OUTPUTS),
                                     ("particles", PhysicsParticle, MAX_PARTICLES)):
            values = getattr(self, name)
            if not isinstance(values, tuple) or len(values) > maximum or any(not isinstance(v, kind) for v in values):
                raise PhysicsValidationError("Physics settings require bounded immutable components.")
        if len(self.particles) < 2 or any(p.radius <= 0 for p in self.particles[1:]):
            raise PhysicsValidationError("Physics strands need a root and positive-radius children.")
        if any(not 1 <= output.vertex < len(self.particles) for output in self.outputs):
            raise PhysicsValidationError("Output vertex must name a nonroot strand particle.")


@dataclass(frozen=True)
class NativePhysics:
    parameters: Mapping[str, PhysicsRange]
    settings: tuple[PhysicsSetting, ...]
    fps: float
    gravity: tuple[float, float]
    wind: tuple[float, float]

    def __post_init__(self):
        object.__setattr__(self, "parameters", _catalogue(self.parameters))
        object.__setattr__(self, "fps", _number(self.fps, "Physics FPS", maximum=MAX_FPS, minimum=0))
        if 0 < self.fps < 1.0:
            raise PhysicsValidationError("Physics FPS must be zero or between 1 and 120.")
        object.__setattr__(self, "gravity", _tuple_vector(self.gravity, "Metadata gravity"))
        object.__setattr__(self, "wind", _tuple_vector(self.wind, "Metadata wind"))
        if (not isinstance(self.settings, tuple) or len(self.settings) > MAX_SETTINGS
                or any(not isinstance(s, PhysicsSetting) for s in self.settings)):
            raise PhysicsValidationError("A bounded immutable physics rig is required.")
        if len({s.id for s in self.settings}) != len(self.settings):
            raise PhysicsValidationError("Physics setting IDs must be unique.")
        totals = tuple(sum(len(getattr(s, field)) for s in self.settings) for field in ("inputs", "outputs", "particles"))
        if any(count > bound for count, bound in zip(totals, (MAX_INPUTS, MAX_OUTPUTS, MAX_PARTICLES))):
            raise PhysicsValidationError("Physics rig exceeds aggregate component limits.")
        if any(item.parameter not in self.parameters for s in self.settings for item in (*s.inputs, *s.outputs)):
            raise UnsupportedPhysicsError("Physics references a parameter absent from Core.")


def _target(document, field, parameters):
    target = _object(document.get(field), field)
    if target.get("Target") != "Parameter":
        raise UnsupportedPhysicsError("Only Core parameter physics targets are supported.")
    name = _id(target.get("Id"))
    if name not in parameters:
        raise UnsupportedPhysicsError("Physics references a parameter absent from Core.")
    return name


def _normalization(value):
    data = _object(value, "Normalization")
    lower = _number(data.get("Minimum"), "Normalization minimum")
    upper = _number(data.get("Maximum"), "Normalization maximum")
    return PhysicsRange(min(lower, upper), max(lower, upper), data.get("Default"))


def parse_physics(document, parameters) -> NativePhysics:
    """Admit an already-read physics3 document against actual Core bounds."""
    catalogue = _catalogue(parameters)
    data = _object(document, "Physics document")
    if type(data.get("Version")) is not int or data["Version"] != 3:
        raise PhysicsValidationError("Physics metadata must have version 3.")
    meta = _object(data.get("Meta"), "Physics Meta")
    expected = tuple(_count(meta.get(field), field, bound) for field, bound in
                     (("PhysicsSettingCount", MAX_SETTINGS), ("TotalInputCount", MAX_INPUTS),
                      ("TotalOutputCount", MAX_OUTPUTS), ("VertexCount", MAX_PARTICLES)))
    raw_settings = _list(data.get("PhysicsSettings"), "PhysicsSettings", MAX_SETTINGS)
    if len(raw_settings) != expected[0]:
        raise PhysicsValidationError("PhysicsSettingCount does not match the rig.")
    settings = []
    totals = [0, 0, 0]
    for raw in raw_settings:
        raw = _object(raw, "Physics setting")
        raw_inputs = _list(raw.get("Input"), "Physics input", MAX_INPUTS)
        raw_outputs = _list(raw.get("Output"), "Physics output", MAX_OUTPUTS)
        raw_particles = _list(raw.get("Vertices"), "Physics vertices", MAX_PARTICLES)
        for index, values in enumerate((raw_inputs, raw_outputs, raw_particles)):
            totals[index] += len(values)
            if totals[index] > expected[index + 1]:
                raise PhysicsValidationError("Physics components exceed their declared aggregate count.")
        inputs = []
        for value in raw_inputs:
            value = _object(value, "Input")
            inputs.append(PhysicsInput(_target(value, "Source", catalogue), value.get("Type"),
                                       value.get("Weight"), value.get("Reflect")))
        outputs = []
        for value in raw_outputs:
            value = _object(value, "Output")
            outputs.append(PhysicsOutput(_target(value, "Destination", catalogue), value.get("Type"),
                                         value.get("VertexIndex"), value.get("Scale"),
                                         value.get("Weight"), value.get("Reflect")))
        particles = []
        for value in raw_particles:
            value = _object(value, "Vertex")
            particles.append(PhysicsParticle(_vector(value.get("Position"), "Particle position"),
                value.get("Mobility"), value.get("Delay"), value.get("Acceleration"), value.get("Radius")))
        norms = _object(raw.get("Normalization"), "Normalization")
        settings.append(PhysicsSetting(raw.get("Id"), _normalization(norms.get("Position")),
            _normalization(norms.get("Angle")), tuple(inputs), tuple(outputs), tuple(particles)))
    actual = tuple(sum(len(getattr(s, field)) for s in settings) for field in ("inputs", "outputs", "particles"))
    if actual != expected[1:]:
        raise PhysicsValidationError("Physics input/output/vertex counts do not match the rig.")
    forces = _object(meta.get("EffectiveForces"), "EffectiveForces")
    return NativePhysics(catalogue, tuple(settings), meta.get("Fps", 0.0),
                         _vector(forces.get("Gravity"), "Gravity"), _vector(forces.get("Wind"), "Wind"))


def _normalize(value, source, target, reflect):
    midpoint = (source.minimum + source.maximum) * .5
    value = source.clamp(value)
    if value > midpoint:
        length = source.maximum - midpoint
        result = target.default + (value - midpoint) * (target.maximum - target.default) / length if length else 0.0
    elif value < midpoint:
        length = source.minimum - midpoint
        result = target.default + (value - midpoint) * (target.minimum - target.default) / length if length else 0.0
    else:
        result = target.default
    return result if reflect else -result


def _angle(first, second):
    value = math.atan2(second[1], second[0]) - math.atan2(first[1], first[0])
    if value < -math.pi:
        value += 2 * math.pi
    elif value > math.pi:
        value -= 2 * math.pi
    return value


def _rotate_reference(vector, radians):
    # Preserve the inspected runtime's sequential x-then-y coordinate update.
    cosine, sine = math.cos(radians), math.sin(radians)
    x = cosine * vector[0] - sine * vector[1]
    y = sine * x + cosine * vector[1]
    return (x, y)


def _unit(vector):
    length = math.hypot(*vector)
    if not math.isfinite(length) or length <= 1e-12:
        raise PhysicsValidationError("Physics produced a degenerate particle direction.")
    return (vector[0] / length, vector[1] / length)


@dataclass
class _ParticleState:
    position: tuple[float, float]
    velocity: tuple[float, float] = (0.0, 0.0)
    gravity: tuple[float, float] = (0.0, 1.0)


@dataclass
class _Runtime:
    strands: list[list[_ParticleState]]
    current: list[tuple[float, ...]]
    previous: list[tuple[float, ...]]
    inputs: dict[str, float] | None = None
    remaining: float = 0.0
    steps: int = 0
    outputs_ready: bool = False


def _copy_runtime(runtime):
    # All output rows and particle vectors are owned immutable tuples. Clone
    # only writable containers and particle state, retaining transactional
    # isolation without general recursive deepcopy on every simulation step.
    return _Runtime(
        [[_ParticleState(state.position, state.velocity, state.gravity)
          for state in strand] for strand in runtime.strands],
        list(runtime.current), list(runtime.previous),
        None if runtime.inputs is None else dict(runtime.inputs),
        runtime.remaining, runtime.steps, runtime.outputs_ready)


class PhysicsController:
    """Own particle/input history; compose outputs onto fresh caller values."""

    def __init__(self, definition: NativePhysics, *, gravity=(0.0, -1.0), wind=(0.0, 0.0)):
        if not isinstance(definition, NativePhysics):
            raise PhysicsValidationError("An admitted native physics definition is required.")
        self._definition = definition
        self._gravity = _tuple_vector(gravity, "Runtime gravity")
        self._wind = _tuple_vector(wind, "Runtime wind")
        self.reset()

    @property
    def definition(self):
        return self._definition

    @property
    def gravity(self):
        return self._gravity

    @property
    def wind(self):
        return self._wind

    def reset(self):
        strands = []
        for setting in self.definition.settings:
            y = 0.0
            strand = [_ParticleState((0.0, 0.0))]
            for particle in setting.particles[1:]:
                y += particle.radius
                strand.append(_ParticleState((0.0, y)))
            strands.append(strand)
        outputs = [(0.0,) * len(setting.outputs) for setting in self.definition.settings]
        self._runtime = _Runtime(strands, outputs, list(outputs))
        self.changed_output_ids = ()

    @property
    def remaining_time(self):
        return self._runtime.remaining

    @property
    def step_count(self):
        return self._runtime.steps

    def _values(self, base):
        if not isinstance(base, Mapping) or any(name not in self.definition.parameters for name in base):
            raise PhysicsValidationError("Physics values must refer to admitted Core parameters.")
        result = {}
        for name, bounds in self.definition.parameters.items():
            value = bounds.clamp(_number(base.get(name, bounds.default), "Physics parameter"))
            result[name] = _f32(value)
        return result

    def _apply_output(self, values, output, raw):
        bounds = self.definition.parameters[output.parameter]
        lower, upper = bounds.minimum, bounds.maximum
        target = raw * output.effective_scale
        # Preserve min/max's first-operand boundary ties, including signed zero
        # and its existing nonfinite-target behavior before float32 admission.
        if not target < upper:
            target = upper
        if not target > lower:
            target = lower
        weight = output.weight / 100.0
        values[output.parameter] = _f32(values[output.parameter] * (1 - weight) + target * weight)

    def _setting_inputs(self, setting, values):
        translation = [0.0, 0.0]
        angle = 0.0
        for source in setting.inputs:
            bounds = self.definition.parameters[source.parameter]
            normalization = setting.angle if source.kind == "Angle" else setting.position
            value = _normalize(values[source.parameter], bounds, normalization, source.reflect) * source.weight / 100.0
            if source.kind == "Angle":
                angle += value
            else:
                translation[0 if source.kind == "X" else 1] += value
        return _rotate_reference(translation, math.radians(-angle)), angle

    def _advance_setting(self, setting, strand, values, step):
        strand[0].position, angle = self._setting_inputs(setting, values)
        radians = math.radians(angle)
        gravity = (math.sin(radians), math.cos(radians))
        for index, particle in enumerate(setting.particles[1:], start=1):
            state, parent = strand[index], strand[index - 1]
            old = state.position
            delay = particle.delay * step * 30.0
            direction = (old[0] - parent.position[0], old[1] - parent.position[1])
            direction = _rotate_reference(direction, _angle(state.gravity, gravity) / 5.0)
            force = (gravity[0] * particle.acceleration + self.wind[0],
                     gravity[1] * particle.acceleration + self.wind[1])
            direction = (direction[0] + state.velocity[0] * delay + force[0] * delay * delay,
                         direction[1] + state.velocity[1] * delay + force[1] * delay * delay)
            direction = _unit(direction)
            position = (parent.position[0] + direction[0] * particle.radius,
                        parent.position[1] + direction[1] * particle.radius)
            if abs(position[0]) < .001 * setting.position.maximum:
                position = (0.0, position[1])
            state.position = position
            if delay:
                state.velocity = ((position[0] - old[0]) / delay * particle.mobility,
                                  (position[1] - old[1]) / delay * particle.mobility)
            state.gravity = gravity
            if any(not math.isfinite(value) or abs(value) > 1e12 for value in (*state.position, *state.velocity)):
                raise PhysicsValidationError("Physics state exceeded its finite budget.")
        return self._setting_outputs(setting, strand, values)

    def _setting_outputs(self, setting, strand, values):
        outputs = []
        for output in setting.outputs:
            index = output.vertex
            translation = (strand[index].position[0] - strand[index - 1].position[0],
                           strand[index].position[1] - strand[index - 1].position[1])
            if output.kind == "Angle":
                parent = ((strand[index - 1].position[0] - strand[index - 2].position[0],
                           strand[index - 1].position[1] - strand[index - 2].position[1]) if index >= 2
                          else (-self.gravity[0], -self.gravity[1]))
                raw = _angle(parent, translation)
            else:
                raw = translation[0 if output.kind == "X" else 1]
            raw = -raw if output.reflect else raw
            outputs.append(raw)
            self._apply_output(values, output, raw)
        return tuple(outputs)

    def stabilize(self, base_values):
        """Settle at selected parameter values and prime interpolation atomically.

        This is an explicit load/reset option, not an animation frame or a loop
        that repeatedly advances time. Remaining time and step count are kept.
        A strand without a nonzero gravity/wind force cannot be stabilized and
        rejects without changing the previously owned history.
        """
        values = self._values(base_values)
        baseline = dict(values)
        work = 2 * len(self.definition.parameters) + sum(
            len(s.inputs) + 2 * len(s.outputs) + len(s.particles)
            for s in self.definition.settings)
        if work > MAX_WORK:
            raise PhysicsValidationError("Physics stabilization exceeds its bounded work budget.")
        runtime = _copy_runtime(self._runtime)
        # The reference primes the external input history before any rig output
        # is applied. Output-mutated values only propagate to later rigs here.
        runtime.inputs = dict(values)
        for index, setting in enumerate(self.definition.settings):
            strand = runtime.strands[index]
            strand[0].position, angle = self._setting_inputs(setting, values)
            gravity = _unit((math.sin(math.radians(angle)), math.cos(math.radians(angle))))
            for j, particle in enumerate(setting.particles[1:], start=1):
                force = _unit((gravity[0] * particle.acceleration + self.wind[0],
                               gravity[1] * particle.acceleration + self.wind[1]))
                parent = strand[j - 1].position
                position = (parent[0] + force[0] * particle.radius,
                            parent[1] + force[1] * particle.radius)
                if abs(position[0]) < .001 * setting.position.maximum:
                    position = (0.0, position[1])
                if any(not math.isfinite(value) or abs(value) > 1e12 for value in position):
                    raise PhysicsValidationError("Physics state exceeded its finite budget.")
                strand[j].position = position
                strand[j].velocity = (0.0, 0.0)
                strand[j].gravity = gravity
            outputs = self._setting_outputs(setting, strand, values)
            runtime.current[index] = outputs
            runtime.previous[index] = outputs
        runtime.outputs_ready = bool(self.definition.settings)
        changed = tuple(dict.fromkeys(output.parameter for setting in self.definition.settings
            for output in setting.outputs if values[output.parameter] != baseline[output.parameter]))
        self._runtime = runtime
        self.changed_output_ids = changed
        return MappingProxyType(values)

    def evaluate(self, base_values, delta_seconds):
        """Advance at most one second; failure leaves particle history unchanged."""
        delta = _number(delta_seconds, "Physics delta", maximum=MAX_DELTA, minimum=0)
        if 0 < delta < 1e-6:
            raise PhysicsValidationError("Positive physics deltas must be at least one microsecond.")
        values = self._values(base_values)
        baseline = dict(values)
        if delta == 0 or not self.definition.settings:
            self.changed_output_ids = ()
            return MappingProxyType(values)
        step = 1.0 / self.definition.fps if self.definition.fps else delta
        remaining = self._runtime.remaining + delta
        per_step = len(self.definition.parameters) + sum(
            len(s.inputs) + len(s.outputs) + len(s.particles) for s in self.definition.settings)
        work = (math.floor((remaining + 1e-12) / step) * per_step
                + len(self.definition.parameters)
                + sum(len(s.outputs) for s in self.definition.settings))
        if work > MAX_WORK:
            raise PhysicsValidationError("Physics frame exceeds its bounded work budget.")
        runtime = _copy_runtime(self._runtime)
        runtime.remaining = remaining
        if runtime.inputs is None:
            runtime.inputs = dict(values)
        while runtime.remaining + 1e-12 >= step:
            runtime.previous = runtime.current
            runtime.current = []
            weight = min(1.0, step / runtime.remaining)
            inputs = {name: _f32(runtime.inputs[name] * (1 - weight) + value * weight)
                      for name, value in values.items()}
            runtime.inputs = dict(inputs)
            for index, setting in enumerate(self.definition.settings):
                runtime.current.append(self._advance_setting(setting, runtime.strands[index], inputs, step))
            runtime.remaining = max(0.0, runtime.remaining - step)
            runtime.steps += 1
            runtime.outputs_ready = True
        alpha = min(1.0, runtime.remaining / step)
        if runtime.outputs_ready:
            for index, setting in enumerate(self.definition.settings):
                for j, output in enumerate(setting.outputs):
                    raw = runtime.previous[index][j] * (1 - alpha) + runtime.current[index][j] * alpha
                    self._apply_output(values, output, raw)
        self.changed_output_ids = tuple(dict.fromkeys(output.parameter for setting in self.definition.settings
            for output in setting.outputs if values[output.parameter] != baseline[output.parameter]))
        self._runtime = runtime
        return MappingProxyType(values)
