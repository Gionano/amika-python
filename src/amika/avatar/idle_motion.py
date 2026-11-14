"""Authored idle clips evaluated on the reference's local 120 Hz clock.

Pose channels retain their application data names. This module owns no Core,
camera, audio, filesystem or provider state; the renderer applies its result.
"""

from collections.abc import Mapping
from dataclasses import dataclass
import math
import random
from types import MappingProxyType


POSE_KEYS = ("headX", "headY", "headZ", "eyeX", "eyeY", "browL", "browR",
             "bodyX", "bodyY", "bodyZ")
_MAX_CLIPS = 128


class IdleMotionError(ValueError):
    """An idle input cannot be evaluated safely."""


def _number(value, label, *, maximum=1e9):
    if type(value) not in (int, float):
        raise IdleMotionError(f"{label} requires a finite number.")
    try:
        result = float(value)
    except OverflowError:
        raise IdleMotionError(f"{label} exceeds its numeric limit.") from None
    if not math.isfinite(result) or abs(result) > maximum:
        raise IdleMotionError(f"{label} exceeds its numeric limit.")
    return result


def _clamp(value, minimum, maximum):
    return max(minimum, min(maximum, value))


def _finite(value, fallback=0):
    """Match the original composition's missing/non-number fallback."""
    if type(value) not in (int, float):
        return fallback
    try:
        return value if math.isfinite(value) else fallback
    except OverflowError:
        return fallback


def zero_pose():
    return dict.fromkeys(POSE_KEYS, 0.)


def _pose(head_x, head_y, head_z, eye_x, eye_y, body_x, body_y, body_z, brow=0):
    return MappingProxyType(dict(zip(POSE_KEYS, (
        head_x, head_y, head_z, eye_x, eye_y, brow, brow, body_x, body_y, body_z))))


def _admit_pose(value):
    if not isinstance(value, Mapping):
        raise IdleMotionError("Idle poses require a mapping.")
    return MappingProxyType({key: _number(value.get(key, 0), "Idle pose", maximum=1e6)
                             for key in POSE_KEYS})


@dataclass(frozen=True)
class IdleClip:
    name: str
    duration: float
    weight: float
    peak: Mapping | None = None
    settled: Mapping | None = None
    sample: object = None

    def __post_init__(self):
        if type(self.name) is not str or not self.name or len(self.name) > 256 or "\x00" in self.name:
            raise IdleMotionError("Idle clip names must be bounded nonempty strings.")
        duration = _number(self.duration, "Idle duration", maximum=3600)
        weight = _number(self.weight, "Idle weight", maximum=1e6)
        if duration <= 0 or weight < 0:
            raise IdleMotionError("Idle duration must be positive and weight nonnegative.")
        if self.sample is not None and not callable(self.sample):
            raise IdleMotionError("Custom idle samplers must be callable.")
        object.__setattr__(self, "duration", duration)
        object.__setattr__(self, "weight", weight)
        if self.sample is None:
            object.__setattr__(self, "peak", _admit_pose(self.peak))
            object.__setattr__(self, "settled", _admit_pose(self.settled))


IDLE_MOTION_BANK = (
    IdleClip("lookLeft", 5.6, 1.3, _pose(-9, -1, -2, -.27, .02, -.38, .04, -.18, .03),
             _pose(-2, 0, -1, 0, 0, -.12, 0, -.06)),
    IdleClip("lookRight", 6.1, 1.3, _pose(9, -1, 2, .27, .02, .38, .04, .18, .03),
             _pose(2, 0, 1, 0, 0, .12, 0, .06)),
    IdleClip("lookUp", 4.8, .7, _pose(1, 5, 1, .03, .15, .08, .32, .04, .04),
             _pose(0, 1, 0, 0, .01, 0, .08, 0)),
    IdleClip("lookDown", 4.5, .7, _pose(-1, -5, 1, -.03, -.18, -.08, -.28, .04),
             _pose(0, -1, 0, 0, 0, 0, -.08, 0)),
    IdleClip("tiltLeft", 6.6, 1.1, _pose(-3, 1, -8, -.06, 0, -.45, .04, -.65, .02),
             _pose(-1, 0, -2, 0, 0, -.14, 0, -.15)),
    IdleClip("tiltRight", 6.9, 1.1, _pose(3, 1, 8, .06, 0, .45, .04, .65, .02),
             _pose(1, 0, 2, 0, 0, .14, 0, .15)),
    IdleClip("postureLeft", 7.4, 1.2, _pose(-6, 2, -3, -.08, .02, -.8, .2, -.25),
             _pose(-2, 0, -1, 0, 0, -.24, .06, -.08)),
    IdleClip("postureRight", 7.8, 1.2, _pose(6, 2, 3, .08, .02, .8, .2, .25),
             _pose(2, 0, 1, 0, 0, .24, .06, .08)),
    IdleClip("softNod", 4.1, .6, _pose(1, -4, 0, .02, -.07, .08, -.28, 0, .02),
             _pose(0, -1, 0, 0, 0, 0, -.06, 0)),
    IdleClip("listenTurn", 6.3, .9, _pose(8, -3, 2, .2, -.04, .45, -.3, .12, .06),
             _pose(2, -1, 0, .02, 0, .12, -.08, 0)),
    IdleClip("slowTurnLeft", 8.6, .8, _pose(-11, 1, -4, -.24, .02, -.5, .1, -.3),
             _pose(-3, 0, -1, -.02, 0, -.16, .04, -.08)),
    IdleClip("slowTurnRight", 8.9, .8, _pose(11, 1, 4, .24, .02, .5, .1, .3),
             _pose(3, 0, 1, .02, 0, .16, .04, .08)),
    IdleClip("settleCenter", 7, 1.4, _pose(-2, 2, 1, -.03, .02, .25, .3, .08),
             _pose(0, 0, 0, 0, 0, 0, .06, 0)),
    IdleClip("relaxShoulders", 7.6, 1, _pose(3, -2, 2, .04, -.03, .18, -.55, .18, -.05),
             _pose(1, -1, 0, 0, 0, .06, -.14, 0, -.01)),
    IdleClip("curiousLean", 5.7, .8, _pose(2, -2, 5, .12, -.08, .55, -.4, .35, .09),
             _pose(0, -1, 1, 0, 0, .12, -.1, .08, .01)),
)


def _mix(origin, target, amount):
    return {key: _finite(origin.get(key)) +
            (_finite(target.get(key)) - _finite(origin.get(key))) * amount for key in POSE_KEYS}


def _ease(amount):
    return amount * amount * (3 - 2 * amount)


def compose_idle_pose(tracking=None, bank=None):
    tracking = {} if tracking is None else tracking
    bank = {} if bank is None else bank
    if not isinstance(tracking, Mapping) or not isinstance(bank, Mapping):
        raise IdleMotionError("Idle composition requires pose mappings.")
    weight = _clamp(_finite(bank.get("trackingWeight"), 1), 0, 1)
    return {key: _finite(bank.get(key)) + _finite(tracking.get(key)) * weight for key in POSE_KEYS}


class IdleMotionController:
    """Keep authored stance continuity, speaking suppression and tune transitions.

    ``update`` accepts a frame delta, exactly as the authored controller does.
    ``update_at`` is an optional increasing absolute-clock adapter. Custom clips
    accept a callable in-memory sampler; asset admission remains the caller's job.
    """

    def __init__(self, *, random_source=None, clips=None):
        self.random_source = random.random if random_source is None else random_source
        if not callable(self.random_source):
            raise IdleMotionError("Idle randomness requires a callable.")
        if clips is None:
            clips = IDLE_MOTION_BANK
        admitted = []
        for item in clips:
            if len(admitted) >= _MAX_CLIPS:
                raise IdleMotionError("Idle clip count exceeds its limit.")
            if isinstance(item, Mapping):
                try:
                    item = IdleClip(**item)
                except TypeError:
                    raise IdleMotionError("Idle clip fields are invalid.") from None
            if not isinstance(item, IdleClip):
                raise IdleMotionError("Idle clips require admitted clip records.")
            admitted.append(item)
        self.bank = tuple(admitted)
        self.reset()

    def reset(self):
        self.time = self.next_check_at = self.resume_at = self.amount = 0.
        self.current = None
        self.last_name = None
        self.pose = zero_pose()
        self.strength = None
        self.speaking = False
        self._absolute_time = None

    def _choose(self, pace):
        candidates = tuple(item for item in self.bank if item.weight > 0 and
                           (len(self.bank) == 1 or item.name != self.last_name))
        if not candidates:
            return
        remaining = _clamp(_finite(self.random_source(), .5), 0, .999999) * sum(
            item.weight for item in candidates)
        selected = candidates[-1]
        for item in candidates:
            remaining -= item.weight
            if remaining < 0:
                selected = item
                break
        origin = dict(self.pose)
        frames = None
        if selected.sample is None:
            peak = _mix(zero_pose(), selected.peak, self.strength)
            settled = _mix(zero_pose(), selected.settled, self.strength)
            frames = ((0., origin), (.16, _mix(origin, peak, .12)), (.42, peak),
                      (.68, _mix(peak, settled, .18)), (1., settled))
        self.current = {"name": selected.name, "startAt": self.time,
                        "duration": selected.duration / pace, "origin": origin,
                        "sample": selected.sample, "pace": pace, "strength": self.strength,
                        "frames": frames}
        self.last_name = selected.name

    def _sample(self):
        recording = self.current
        elapsed = max(0, self.time - recording["startAt"])
        if recording["sample"] is not None:
            target = _admit_pose(recording["sample"](elapsed * recording["pace"]))
            return _mix(recording["origin"], _mix(zero_pose(), target, recording["strength"]),
                        _ease(_clamp(elapsed / .4, 0, 1)))
        phase = _clamp(elapsed / recording["duration"], 0, 1)
        frames = recording["frames"]
        for previous, following in zip(frames, frames[1:]):
            if phase <= following[0]:
                return _mix(previous[1], following[1], _ease(_clamp(
                    (phase - previous[0]) / (following[0] - previous[0]), 0, 1)))
        return dict(frames[-1][1])

    def update(self, delta_seconds, *, speaking=False, enabled=True, strength=1, pace=1):
        delta = _clamp(_number(delta_seconds, "Idle delta"), 0, .1)
        strength = _clamp(_number(strength, "Idle strength"), 0, 2)
        pace = _clamp(_number(pace, "Idle pace"), .5, 2)
        if type(speaking) is not bool or type(enabled) is not bool:
            raise IdleMotionError("Idle speaking/enabled flags must be Boolean.")
        if self.time + delta > 1e9:
            raise IdleMotionError("Idle clock exceeds its numeric limit.")
        strength = strength if enabled else 0
        steps = math.ceil(delta * 120)
        for _ in range(steps):
            step_delta = delta / steps
            self.time += step_delta
            if speaking:
                self.resume_at = self.time + .4
                self.next_check_at = self.resume_at
                self.current = None
            if strength != self.strength:
                self.strength = strength
                self.current = None
            allowed = not speaking and self.time + 1e-8 >= self.resume_at and strength > 0
            if self.time + 1e-8 >= self.next_check_at:
                self.next_check_at += max(1, math.floor(
                    (self.time - self.next_check_at + 1e-8) / .3) + 1) * .3
                if allowed and (self.current is None or
                                self.time + 1e-8 >= self.current["startAt"] + self.current["duration"]):
                    self._choose(pace)
            target = self._sample() if allowed and self.current else zero_pose()
            alpha = 1 - math.exp(-step_delta / (.12 if allowed else .16))
            self.pose = _mix(self.pose, target, alpha)
            target_amount = min(1, strength) if allowed and self.current else 0
            self.amount += (target_amount - self.amount) * alpha
        self.speaking = speaking
        return {**self.pose, "active": self.amount > .001,
                "motion": None if self.current is None else self.current["name"],
                "trackingWeight": 1 - self.amount * .75}

    def update_at(self, now, **options):
        now = _number(now, "Idle timestamp")
        if now < 0 or self._absolute_time is not None and now <= self._absolute_time:
            raise IdleMotionError("Idle timestamps must be nonnegative and increase.")
        delta = 0 if self._absolute_time is None else now - self._absolute_time
        result = self.update(delta, **options)
        self._absolute_time = now
        return result
