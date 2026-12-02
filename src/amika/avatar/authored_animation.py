"""Reference authored controllers composed at their native frame insertion points.

This owns no device or renderer. Speech time is supplied by the playback bridge
or by an explicitly scripted diagnostic; frame delta belongs to the GUI clock.
"""

from collections.abc import Mapping
from dataclasses import dataclass
import math
import random
from types import MappingProxyType

from .authored_catalogue import prepare_authored_catalogue
from .authored_parameters import apply_motion_offsets, resolve_model_capabilities
from .body_motion import BodyMotionController, apply_idle_physics_body_offsets
from .expression_map import resolve_expression
from .face_motion import BlinkController, BreathController, MouthController, prepare_face_catalogue
from .idle_motion import IDLE_MOTION_BANK, IdleClip, IdleMotionController, compose_idle_pose
from .speech_motion import SpeechMotionController
from .synthetic_tracking import SyntheticTracker
from .native_expression import NativeExpression
from .native_motion import _catalogue


def _number(value, low, high):
    if type(value) not in (int, float):
        raise ValueError("Authored animation requires finite numeric input.")
    try:
        value = float(value)
    except OverflowError:
        raise ValueError("Authored animation input exceeds its limits.") from None
    if not math.isfinite(value) or not low <= value <= high:
        raise ValueError("Authored animation input exceeds its limits.")
    return value


@dataclass(frozen=True)
class AuthoredPose:
    speech: Mapping
    idle: Mapping
    render_body: Mapping
    bank_event: object = None


class AuthoredAnimation:
    """Speech/idle/tracking, blink/face, breath/mouth and body/bank composition.

    Optional banks must already be explicitly admitted. Controllers keep their
    state in Python; only AnimationController commits a frame to Native Core.
    """

    def __init__(self, catalogue, *, physics_output_ids=(), physics_body_ids=(),
                 eye_blink_ids=(), banks=None, seed=None, model_idle_available=False,
                 expression_assets=None, recorded_motions=None):
        if seed is not None and (type(seed) is not int or not 0 <= seed <= 0xffffffff):
            raise ValueError("An explicit animation seed must be a bounded integer.")
        if type(model_idle_available) is not bool:
            raise ValueError("Model idle availability must be explicit.")
        if recorded_motions is not None:
            from .authored_motion_tracks import AuthoredMotionTracks
            if not isinstance(recorded_motions, AuthoredMotionTracks):
                raise ValueError("Recorded motion lifecycle must be explicitly admitted.")
        self.recorded_motions = recorded_motions
        self.model_idle_available = model_idle_available or (
            recorded_motions is not None and recorded_motions.idle is not None)
        self.catalogue = _catalogue(catalogue)
        self._face_catalogue = prepare_face_catalogue(self.catalogue)
        self._offset_catalogue = prepare_authored_catalogue(self.catalogue)
        expression_assets = {} if expression_assets is None else expression_assets
        if (not isinstance(expression_assets, Mapping) or len(expression_assets) > 64
                or any(type(name) is not str or not name or len(name) > 256 or "\0" in name
                    or not isinstance(asset, NativeExpression) or asset.parameters != self.catalogue
                    for name, asset in expression_assets.items())):
            raise ValueError("Expressions require bounded names and this model's admitted assets.")
        self.expression_assets = MappingProxyType(dict(expression_assets))
        self.physics_output_ids = tuple(physics_output_ids)
        self.capabilities = resolve_model_capabilities(
            self.catalogue, blink_ids=eye_blink_ids)
        # Separate streams prevent one component's scheduling from changing
        # another component's trajectory in deterministic verification.
        def source(offset):
            return random.Random(None if seed is None else seed + offset).random
        self.speech = SpeechMotionController(random_source=source(0))
        clips = None
        if banks is not None:
            from .emotion_banks import authored_idle_clips
            clips = IDLE_MOTION_BANK + tuple(IdleClip(item.name, item.duration, item.weight, sample=item.sample)
                for item in authored_idle_clips(banks.bundle, self.catalogue))
        self.idle = IdleMotionController(random_source=source(1), clips=clips)
        self.tracking = SyntheticTracker(random_source=source(2))
        self.blink = BlinkController(self.capabilities["blinkIds"],
            random_source=source(3))
        self.breath = BreathController()
        self.mouth = MouthController(parameter_id=(
            "ParamMouthOpenY" if "ParamMouthOpenY" in catalogue else None))
        self.body = BodyMotionController(self.catalogue, physics_body_ids=physics_body_ids)
        if banks is not None and banks.parameters != self.catalogue:
            raise ValueError("Animation banks require this model's parameter catalogue.")
        self.banks = banks
        self.pose = None
        self.evaluations = 0
        self._last_speech_time = None
        self.current_emotion = "netral"
        self._speech_was_active = self._bank_was_enabled = self._bank_enabled = False

    def admit(self, speech_time, delta, mouth_level):
        time = _number(speech_time, 0, 1e9)
        delta = _number(delta, 0, .25)
        mouth = _number(mouth_level, -1e9, 1e9)
        if self._last_speech_time is not None and time < self._last_speech_time:
            raise ValueError("Authored speech time cannot move backwards.")
        return time, delta, mouth

    def begin(self, time, delta):
        speech = self.speech.update(time, delta)
        bank = self.banks.update(time, delta) if self.banks is not None else {}
        self._bank_enabled = self.banks is not None and getattr(self.banks, "enabled_snapshot", True)
        idle = self.idle.update(delta, speaking=bool(speech["active"] or bank.get("voiced")),
            enabled=not self.model_idle_available and not bank.get("motionActive", False))
        render = dict(speech)
        for key in ("bodyX", "bodyY", "bodyZ"):
            render[key] = speech.get(key, 0) + idle.get(key, 0)
        self.pose = AuthoredPose(MappingProxyType(dict(speech)),
            MappingProxyType(dict(idle)), MappingProxyType(render), bank.get("event"))
        self._last_speech_time = time
        self.evaluations += 1

    def route_expression(self, controller, now):
        """Route speech emotion through explicitly admitted model expression names."""
        speech = self.pose.speech
        if self._bank_enabled:
            if not self._bank_was_enabled:
                controller.stop(now)
            self.current_emotion = getattr(self.banks, "emotion", "netral")
        elif self._bank_was_enabled or ((speech["active"] or self._speech_was_active)
                and self.current_emotion != speech["emotion"]):
            self.current_emotion = speech["emotion"]
            name = resolve_expression(self.current_emotion, self.expression_assets)
            asset = self.expression_assets.get(name)
            if asset is None:
                controller.stop(now)
            else:
                controller.start(asset, now)
        self._bank_was_enabled = self._bank_enabled
        self._speech_was_active = speech["active"]

    def advance_tracks(self, tracks, now, *, speaking=None):
        if self.recorded_motions is not None:
            self.recorded_motions.update(tracks, now,
                speaking=self.pose.speech["active"] if speaking is None else speaking,
                bank_enabled=self._bank_enabled)

    def apply_blink(self, values, delta):
        return self.blink.apply(values, self._face_catalogue, delta)

    def apply_face(self, values, blink):
        return self.banks.apply_face(values, blink) if self._bank_enabled else dict(values)

    def apply_breath_mouth(self, values, delta, mouth_level):
        values = self.breath.apply(values, self._face_catalogue, delta)
        return self.mouth.apply(values, self._face_catalogue, mouth_level, delta)

    def apply_offsets(self, values, time, delta):
        pose = self.pose
        if pose is None:
            raise RuntimeError("Begin an authored frame before composing offsets.")
        tracking = self.tracking.sample(delta, pose.speech["active"])
        idle = compose_idle_pose(tracking, pose.idle)
        values = apply_motion_offsets(values, self._offset_catalogue, pose.speech, idle,
            physics_outputs=self.physics_output_ids)
        values = self.body.update(values, pose.speech, delta)
        values = apply_idle_physics_body_offsets(
            values, self._offset_catalogue, self.body.parameters, pose.idle)
        if self._bank_enabled:
            values = self.banks.apply_offsets(values)
            values = self.banks.apply_reaction(values, time)
        return values
