"""Compatibility offsets use fresh, discovered native parameters."""

import math
from types import SimpleNamespace

import pytest

from amika.avatar.binding import Parameter
from amika.avatar.compatibility_motion import CompatibilityMotion


class Model:
    def __init__(self, values, *, physics_outputs=(), motion_groups=None):
        self.values = values
        self.parameters = {name: Parameter(index, -30., 30., 0.)
            for index, name in enumerate(values)}
        self.descriptor = SimpleNamespace(physics_outputs=physics_outputs)
        self.native = self
        self.reads, self.writes, self.motions = [], {}, []
        self.motion_groups = motion_groups or {}

    def GetMotionGroups(self):
        return self.motion_groups

    def IsMotionFinished(self):
        return not self.motions

    def StartMotion(self, group, index, priority):
        self.motions.append((group, index, priority))

    def GetParamValueById(self, name):
        self.reads.append(name)
        return self.values[name]

    def set_parameter(self, name, value):
        self.writes[name] = value


def test_compatibility_uses_fresh_pose_and_excludes_physics_outputs(monkeypatch):
    model = Model({"ParamAngleX": 4., "ParamEyeBallX": 2., "ParamBodyAngleX": 3., "Decoration": 1.},
        physics_outputs=("ParamEyeBallX",), motion_groups={"Idle": 0})
    motion = CompatibilityMotion(model, physics_body_ids=("ParamBodyAngleX", "ParamBodyY"))
    samples = []

    def tracking(delta, speaking):
        samples.append((delta, speaking))
        return {"headX": 6., "eyeX": 1.}

    monkeypatch.setattr(motion._animation.tracking, "sample", tracking)
    monkeypatch.setattr(motion._animation.idle, "update", lambda *_args, **flags: {"active": flags["enabled"]})
    motion.apply(model, .2, .2)

    assert samples == [(.05, False)]
    assert model.reads == ["ParamAngleX", "ParamEyeBallX", "ParamBodyAngleX"]
    assert set(model.writes) == {"ParamAngleX", "ParamBodyAngleX"}
    assert model.writes["ParamAngleX"] == pytest.approx(10.)
    assert model.writes["ParamBodyAngleX"] == pytest.approx(3 + (10 / 3) * (1 - math.exp(-.05 / .18)))
    assert motion._animation.pose.idle["active"]
    assert not model.motions


def test_recorded_idle_and_missing_rig_require_no_parameter_writes():
    model = Model({"Decoration": 1.}, motion_groups={"Idle": 1, "talking": 1})
    motion = CompatibilityMotion(model)
    motion.apply(model, .01, .01)
    motion.apply(model, .02, .01)

    assert model.motions == [("Idle", 0, 1)]
    assert not motion._animation.pose.idle["active"]
    assert not model.reads and not model.writes
