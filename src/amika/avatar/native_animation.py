"""Ordered animation components above one owned Native Core model.

Optional authored controllers run at their original insertion points. Device
speech time remains distinct from GUI frame delta and saved idle state.
"""

from collections.abc import Mapping
from dataclasses import dataclass
import math
from threading import get_ident
from types import MappingProxyType

from .native_expression import ExpressionController
from .native_motion import MotionTracks, ParameterRange
from .native_physics import PhysicsController
from .native_virtual import admit_virtual_ids, admit_virtual_value


class AnimationError(ValueError):
    """A frame cannot be safely composed or published."""


def _finite(value):
    if type(value) not in (int, float):
        raise AnimationError("Animation values must be finite numbers.")
    try:
        value = float(value)
    except OverflowError:
        raise AnimationError("Animation values exceed their numeric limit.") from None
    if not math.isfinite(value) or abs(value) > 1e9:
        raise AnimationError("Animation values exceed their numeric limit.")
    return value


@dataclass(frozen=True)
class AnimationFrame:
    generation: int
    parameters: Mapping
    part_opacities: Mapping
    model_opacity: float
    drawables: tuple
    authored_pose: object = None
    motion_notifications: tuple = ()
    speech_time: float = 0.0


class AnimationController:
    """Compose idle/action, expressions and physics, then evaluate Core once.

    Native mutation or component failure retires this controller. The owner must
    dispose its model before replacement; a partial frame is never published.
    """

    def __init__(self, model, *, eye_blink_ids=(), lip_sync_ids=(), physics=None,
                 part_opacity_behavior="parameter", authored=None,
                 virtual_parameters=(), virtual_parts=(), emit_motion_notifications=False):
        self.model = model
        self._thread = get_ident()
        self.parameters = MappingProxyType({name: ParameterRange(
            bounds.minimum, bounds.maximum, bounds.default)
            for name, bounds in model.parameter_catalogue.items()})
        self.parts = tuple(part.id for part in model.parts)
        self.virtual_parameters = admit_virtual_ids(virtual_parameters, known_ids=tuple(self.parameters))
        self.virtual_parts = admit_virtual_ids(virtual_parts, known_ids=self.parts, limit=16384)
        self._virtual_parameter_ids = frozenset(self.virtual_parameters)
        self._virtual_part_ids = frozenset(self.virtual_parts)
        self._part_ids = frozenset(self.parts)
        if type(emit_motion_notifications) is not bool:
            raise AnimationError("Motion notification delivery must be explicitly selected.")
        self._emit_motion_notifications = emit_motion_notifications
        self._has_virtual_state = bool(self.virtual_parameters or self.virtual_parts)
        if self._has_virtual_state and (
                tuple(getattr(model, "virtual_parameter_ids", ())) != self.virtual_parameters
                or tuple(getattr(model, "virtual_part_ids", ())) != self.virtual_parts
                or any(not callable(getattr(model, name, None)) for name in (
                    "animation_parameter_values", "animation_part_opacities", "set_animation_frame_values"))):
            raise AnimationError("Animation requires this model's explicitly registered virtual state.")
        self.motions = MotionTracks(self.parameters, parts=self.parts,
            eye_blink_ids=eye_blink_ids, lip_sync_ids=lip_sync_ids,
            part_opacity_behavior=part_opacity_behavior, loop_behavior="v2",
            virtual_parameters=self.virtual_parameters, virtual_parts=self.virtual_parts,
            emit_notifications=emit_motion_notifications)
        self.expressions = ExpressionController(self.parameters, virtual_parameters=self.virtual_parameters)
        self.physics = None if physics is None else PhysicsController(physics)
        if authored is not None:
            from .authored_animation import AuthoredAnimation
            if not isinstance(authored, AuthoredAnimation) or authored.catalogue != self.parameters:
                raise AnimationError("Authored controllers require this model's parameter catalogue.")
        self.authored = authored
        current = self._values(self._model_parameters(), complete=True)
        current_parts = self._part_values(self._model_parts(), complete=True)
        self._saved_parameters = {name: current[name] for name in self.parameters}
        self._saved_parts = {name: current_parts[name] for name in self.parts}
        self._saved_opacity = 1.0
        self._last_time = None
        self._retired = False
        self._buffered_snapshot_reader = None
        self._notification_frame = None
        self._last_frame = None
        self._dispatching_notifications = False

    def _model_parameters(self):
        return (self.model.animation_parameter_values() if self._has_virtual_state
                else self.model.parameter_values())

    def _model_parts(self):
        return (self.model.animation_part_opacities() if self._has_virtual_state
                else self.model.part_opacities())

    def _clamp(self, name, value):
        return admit_virtual_value(value) if name in self._virtual_parameter_ids else self.parameters[name].clamp(value)

    def _apply_real_component(self, method, values, *args):
        if not self._has_virtual_state:
            return method(values, *args)
        real = {name: values[name] for name in self.parameters}
        composed = method(real, *args)
        if not isinstance(composed, Mapping) or set(composed) != set(self.parameters):
            raise AnimationError("Authored and physics components require the real Core frame.")
        return dict(composed) | {name: values[name] for name in self.virtual_parameters}

    def enable_buffered_drawables(self):
        """Opt in to a model's admitted buffered API; fixtures keep tuple fallback."""
        if self._retired or get_ident() != self._thread:
            raise AnimationError("Animation controller is retired or owned by another thread.")
        reader = getattr(self.model, "buffered_drawables", None)
        if not callable(reader):
            return False
        self._buffered_snapshot_reader = reader
        return True

    def _values(self, values, *, complete=False):
        if not isinstance(values, Mapping) or any(
                name not in self.parameters and name not in self._virtual_parameter_ids for name in values):
            raise AnimationError("Frame contains an unknown parameter.")
        if complete and set(values) != set(self.parameters) | self._virtual_parameter_ids:
            raise AnimationError("Frame requires the complete Core parameter catalogue.")
        return {name: self._clamp(name, _finite(value)) for name, value in values.items()}

    def _part_values(self, values, *, complete=False):
        if not isinstance(values, Mapping) or any(
                name not in self._part_ids and name not in self._virtual_part_ids for name in values):
            raise AnimationError("Frame contains an unknown part.")
        if complete and set(values) != self._part_ids | self._virtual_part_ids:
            raise AnimationError("Frame requires the complete Core part catalogue.")
        result = {}
        for name, value in values.items():
            value = _finite(value)
            if name in self._virtual_part_ids:
                result[name] = admit_virtual_value(value)
                continue
            if not 0 <= value <= 1:
                raise AnimationError("Part opacity must be between zero and one.")
            result[name] = value
        return result

    def evaluate(self, now, delta_seconds, *, blink_values=None, face_values=None,
                 overrides=None, offsets=None, part_overrides=None,
                 mouth_level=0, speech_time=None, speaking=None):
        if self._retired or self._dispatching_notifications or get_ident() != self._thread:
            raise AnimationError("Animation controller is retired or owned by another thread.")
        if self._notification_frame is not None:
            raise AnimationError("Present and dispatch the pending motion frame before advancing.")
        now, delta = _finite(now), _finite(delta_seconds)
        if now < 0 or not 0 <= delta <= .25:
            raise AnimationError("Animation requires a nonnegative clock and bounded frame delta.")
        if self._last_time is not None and (now <= self._last_time or not math.isclose(
                now - self._last_time, delta, rel_tol=1e-7, abs_tol=1e-7)):
            raise AnimationError("Each animation timestamp must advance once by its frame delta.")
        # Admit all caller data before advancing any component or native state.
        blink = self._values({} if blink_values is None else blink_values)
        face = self._values({} if face_values is None else face_values)
        overwrite = self._values({} if overrides is None else overrides)
        if offsets is None:
            offsets = {}
        if not isinstance(offsets, Mapping) or any(
                name not in self.parameters and name not in self._virtual_parameter_ids for name in offsets):
            raise AnimationError("Offsets contain an unknown parameter.")
        offsets = {name: _finite(value) for name, value in offsets.items()}
        parts = self._part_values({} if part_overrides is None else part_overrides)
        speech_time = now if speech_time is None else _finite(speech_time)
        mouth_level = _finite(mouth_level)
        if speaking is not None and type(speaking) is not bool:
            raise AnimationError("Playback speaking state must be boolean.")
        if speech_time < 0:
            raise AnimationError("Speech time must be nonnegative.")
        if self.authored is not None:
            self.authored.admit(speech_time, delta, mouth_level)
        try:
            if self.authored is not None:
                self.authored.begin(speech_time, delta)
                self.authored.route_expression(self.expressions, now)
                self.authored.advance_tracks(self.motions, now, speaking=speaking)
            # Framework Save/LoadParameters retains only actual Core values.
            # Missing-ID state persists independently after action/expression writes.
            saved = dict(self._saved_parameters)
            saved_parts = dict(self._saved_parts)
            if self._has_virtual_state:
                current = self._values(self._model_parameters(), complete=True)
                current_parts = self._part_values(self._model_parts(), complete=True)
                saved.update((name, current[name]) for name in self.virtual_parameters)
                saved_parts.update((name, current_parts[name]) for name in self.virtual_parts)
            motion = self.motions.compose(saved, now,
                base_part_opacities=saved_parts, base_model_opacity=self._saved_opacity)
            values = dict(motion.values)
            if self.authored is not None:
                values = self._apply_real_component(self.authored.apply_blink, values, delta)
            values.update(blink)
            blink_snapshot = {name: values[name] for name in ("ParamEyeLOpen", "ParamEyeROpen")
                if name in values}
            values = dict(self.expressions.compose(values, now))
            if self.authored is not None:
                values = self._apply_real_component(self.authored.apply_face, values, blink_snapshot)
            values.update(face)
            values.update(overwrite)
            if self.authored is not None:
                values = self._apply_real_component(self.authored.apply_breath_mouth, values, delta, mouth_level)
                values = self._apply_real_component(self.authored.apply_offsets, values, speech_time, delta)
            for name, offset in offsets.items():
                values[name] = self._clamp(name, values[name] + offset)
            if self.physics is not None:
                values = dict(self._apply_real_component(self.physics.evaluate, values, delta))
            values = self._values(values, complete=True)
            part_values = self._part_values(motion.part_opacities, complete=True)
            part_values.update(parts)
            opacity = _finite(motion.model_opacity)
            if not 0 <= opacity <= 1:
                raise AnimationError("Model opacity must be between zero and one.")
            set_frame_values = getattr(self.model, "set_animation_frame_values" if self._has_virtual_state
                                       else "set_frame_values", None)
            if set_frame_values is not None:
                if not set_frame_values(values, part_values):
                    raise AnimationError("Core frame catalogue changed during animation.")
            else:
                for name, value in values.items():
                    if not self.model.set_parameter(name, value):
                        raise AnimationError("Core parameter catalogue changed during animation.")
                for name, value in part_values.items():
                    if not self.model.set_part_opacity(name, value):
                        raise AnimationError("Core part catalogue changed during animation.")
            self.model.update()
            reader = self.model.drawables if self._buffered_snapshot_reader is None else (
                self._buffered_snapshot_reader)
            drawables = reader()
            parameters = self._values(self._model_parameters(), complete=True)
            opacities = self._part_values(self._model_parts(), complete=True)
            if type(drawables) is not tuple or type(self.model.generation) is not int:
                raise AnimationError("Core must return an immutable evaluated frame.")
            frame = AnimationFrame(self.model.generation, MappingProxyType(parameters),
                MappingProxyType(opacities), opacity, drawables,
                None if self.authored is None else self.authored.pose, motion.notifications, speech_time)
        except Exception:
            self._retired = True
            self._notification_frame = None
            self._last_frame = None
            self.motions.discard_notifications()
            raise
        self._saved_parameters = {name: motion.idle_values[name] for name in self.parameters}
        self._saved_parts = {name: motion.idle_part_opacities[name] for name in self.parts}
        self._saved_opacity = motion.idle_model_opacity
        self._last_time = now
        self._last_frame = frame
        self._notification_frame = frame if frame.motion_notifications else None
        return frame

    def dispatch_motion_notifications(self, frame):
        """Consume an exact successful frame once, after its owner accepts presentation."""
        if (self._retired or self._dispatching_notifications or get_ident() != self._thread
                or frame is not self._last_frame or self.model.generation != frame.generation):
            raise AnimationError("Motion callbacks require the current owned successful frame.")
        if not frame.motion_notifications:
            return ()
        if frame is not self._notification_frame:
            raise AnimationError("Motion callbacks require an undispatched successful frame.")
        self._notification_frame = None
        self._dispatching_notifications = True
        try:
            return self.motions.dispatch_notifications(frame.motion_notifications)
        finally:
            self._dispatching_notifications = False

    def retire(self):
        """Fence queued callbacks before disposal; the owner still closes native resources."""
        if get_ident() != self._thread:
            raise AnimationError("Animation controller is owned by another thread.")
        self._retired = True
        self._notification_frame = None
        self._last_frame = None
        self.motions.discard_notifications()
