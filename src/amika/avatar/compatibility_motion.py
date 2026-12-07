"""Apply the shared authored pose to a fresh Compatibility model frame."""

import math

from .authored_animation import AuthoredAnimation
from .authored_parameters import PARAMETER_IDS


class CompatibilityMotion:
    """Bridge the small discovered pose catalogue to live2d-py's parameter API."""

    def __init__(self, model, *, physics_body_ids=()):
        catalogue = {name: model.parameters[name] for candidates in PARAMETER_IDS.values()
            for name in candidates if name in model.parameters}
        self._parameter_ids = tuple(catalogue)
        body_ids = tuple(name for name in physics_body_ids if name in catalogue)
        outputs = set(model.descriptor.physics_outputs).union(body_ids)
        motion_groups = model.native.GetMotionGroups()
        self._idle_group = next((name for name, count in motion_groups.items()
            if name.casefold() == "idle" and count > 0), None)
        self._animation = AuthoredAnimation(catalogue,
            physics_output_ids=tuple(name for name in catalogue if name in outputs),
            physics_body_ids=body_ids, model_idle_available=self._idle_group is not None)

    @property
    def speech(self):
        return self._animation.speech

    def apply(self, model, playback_time, delta):
        """Compose on the frame after native expression and breath evaluation."""
        if type(delta) not in (int, float) or not math.isfinite(delta) or delta < 0:
            raise ValueError("Animation delta must be finite and non-negative.")
        playback_time, delta, _ = self._animation.admit(playback_time, min(delta, .05), 0.)
        self._animation.begin(playback_time, delta)
        native = model.native
        if self._idle_group is not None and native.IsMotionFinished():
            # UpdateMotion consumes this selection on the following frame.
            native.StartMotion(self._idle_group, 0, 1)
        if not self._parameter_ids:
            return
        values = {name: native.GetParamValueById(name) for name in self._parameter_ids}
        offsets = self._animation.apply_offsets(values, playback_time, delta)
        for name, value in offsets.items():
            if value != values[name]:
                model.set_parameter(name, value)
