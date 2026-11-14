"""Core commit, callback ownership and separate missing-ID state regressions."""

from dataclasses import replace
from threading import Thread

import pytest

from amika.avatar.authored_animation import AuthoredAnimation
from amika.avatar.native_animation import AnimationController, AnimationError
from amika.avatar.native_expression import parse_expression
from amika.avatar.native_motion import parse_motion
from amika.avatar.native_virtual import VirtualState
from test_avatar_native_animation import CoreFixture


class VirtualCore(CoreFixture):
    def __init__(self):
        super().__init__()
        self.virtual = VirtualState(tuple(self.parameter_catalogue), ("part",))
        self.virtual.register_ids(("ghost", "part"), ("ghost-part",))

    @property
    def virtual_parameter_ids(self):
        return self.virtual.parameter_ids

    @property
    def virtual_part_ids(self):
        return self.virtual.part_ids

    def animation_parameter_values(self):
        return self.values | dict(self.virtual.parameter_values())

    def animation_part_opacities(self):
        return self.opacities | dict(self.virtual.part_opacities())

    def set_animation_frame_values(self, parameters, parts):
        pending = self.virtual.prepare_frame(
            {name: parameters[name] for name in self.virtual_parameter_ids},
            {name: parts[name] for name in self.virtual_part_ids})
        if self.refuse:
            return False
        self.values.update((name, parameters[name]) for name in self.parameter_catalogue)
        self.opacities.update(part=parts["part"])
        self.virtual.commit_frame(pending)
        self.calls.append(("animation-frame", dict(parameters), dict(parts)))
        return True


def controller(core=None, *, events=False, authored=False):
    core = VirtualCore() if core is None else core
    return AnimationController(core, virtual_parameters=core.virtual_parameter_ids,
        virtual_parts=core.virtual_part_ids, emit_motion_notifications=events,
        authored=AuthoredAnimation(core.parameter_catalogue, seed=1) if authored else None)


def motion(owner, *, identity="ghost", target="Parameter", value=5.5, events=(), duration=1.):
    document = {"Version": 3, "FadeInTime": 0, "FadeOutTime": 0,
        "Meta": {"Duration": duration, "Fps": 30, "Loop": False, "CurveCount": 1,
            "TotalSegmentCount": 1, "TotalPointCount": 2,
            "UserDataCount": len(events),
            "TotalUserDataSize": sum(len(text.encode("utf-8")) for _, text in events)},
        "Curves": [{"Target": target, "Id": identity, "Segments": [0, value, 0, duration, value]}],
        "UserData": [{"Time": stamp, "Value": text} for stamp, text in events]}
    return parse_motion(document, owner.parameters, parts=owner.parts,
        missing_parameters="virtual", virtual_parameters=owner.virtual_parameters,
        virtual_parts=owner.virtual_parts)


@pytest.mark.parametrize("authored", [False, True])
def test_virtual_action_value_persists_outside_saved_idle_and_real_capabilities(authored):
    owner = controller(authored=authored)
    token = owner.motions.start_action(motion(owner), 0)
    first = owner.evaluate(.1, .1)
    assert first.parameters["ghost"] == 5.5
    assert "ghost" not in owner.parameters and "ghost" not in owner._saved_parameters
    assert owner.model.parameter_catalogue.keys() == {"p", "q"}
    owner.motions.cancel(token, .1, fade_out=0)
    second = owner.evaluate(.2, .1)
    assert second.parameters["ghost"] == 5.5 and first.parameters["ghost"] == 5.5
    assert owner.model.virtual.parameter_values()["ghost"] == 5.5


def test_reference_part_opacity_curve_updates_virtual_parameter_and_preserves_native_part():
    owner = controller()
    owner.motions.start_action(motion(owner, identity="part", target="PartOpacity", value=2.5), 0)
    frame = owner.evaluate(.1, .1)
    assert frame.parameters["part"] == 2.5
    assert frame.part_opacities["part"] == owner.model.opacities["part"] == 1


def test_explicit_virtual_part_is_unclamped_and_independent_of_real_saved_parts():
    owner = controller()
    first = owner.evaluate(.1, .1, part_overrides={"ghost-part": 2.5})
    second = owner.evaluate(.2, .1)
    assert first.part_opacities["ghost-part"] == second.part_opacities["ghost-part"] == 2.5
    assert "ghost-part" not in owner._saved_parts
    assert second.part_opacities["part"] == 1
    with pytest.raises(AnimationError):
        owner.evaluate(.3, .1, part_overrides={"part": 2.5})
    assert owner.model.generation == 2


def test_expression_writes_virtual_value_without_synthetic_real_bounds():
    owner = controller()
    expression = parse_expression({"FadeInTime": 0, "Parameters": [
        {"Id": "ghost", "Value": -4.5, "Blend": "Overwrite"}]}, owner.parameters,
        missing_parameters="virtual", virtual_parameters=owner.virtual_parameters)
    owner.expressions.start(expression, 0)
    frame = owner.evaluate(.1, .1)
    assert frame.parameters["ghost"] == -4.5 and frame.parameters["p"] == 0
    assert owner.model.parameter_catalogue.keys() == {"p", "q"}


def test_undispatched_frame_blocks_advance_without_orphaning_notification_queue():
    owner = controller(events=True)
    owner.motions.start_action(motion(owner, events=((.2, "cue"),)), 0)
    first = owner.evaluate(.1, .1)
    with pytest.raises(AnimationError, match="pending motion frame"):
        owner.evaluate(.2, .1)
    assert owner.model.generation == first.generation
    assert owner.dispatch_motion_notifications(first) == ()
    second = owner.evaluate(.2, .1)
    assert owner.dispatch_motion_notifications(second) == ()
    assert [notice.value for notice in owner.motions.last_dispatched_notifications] == ["cue"]


def test_physics_receives_only_real_parameters_and_leaves_virtual_values_untouched():
    owner = controller()
    seen = []

    class Physics:
        def evaluate(self, values, delta):
            seen.append((dict(values), delta))
            return values | {"p": .25}

    owner.physics = Physics()
    frame = owner.evaluate(.1, .1, overrides={"ghost": 7.5})
    assert seen == [({"p": 0, "q": 0}, .1)]
    assert frame.parameters["ghost"] == 7.5 and frame.parameters["p"] == .25


def test_unadmitted_physics_output_retires_without_any_core_or_virtual_commit():
    owner = controller()

    class Physics:
        def evaluate(self, values, delta):
            return values | {"ghost": 1}

    owner.physics = Physics()
    with pytest.raises(AnimationError):
        owner.evaluate(.1, .1, overrides={"ghost": 7.5})
    assert owner.model.generation == 0 and not owner.model.calls
    assert owner.model.virtual.parameter_values()["ghost"] == 0


def test_refused_combined_commit_never_publishes_virtual_state_or_callbacks():
    core = VirtualCore()
    owner = controller(core, events=True)
    seen = []
    owner.motions.start_action(motion(owner, events=((.2, "cue"),)), 0,
        on_began=seen.append, on_finished=seen.append)
    owner.motions.set_event_callback(seen.append)
    core.refuse = True
    with pytest.raises(AnimationError):
        owner.evaluate(.1, .1)
    assert not seen and core.generation == 0
    assert core.virtual.parameter_values()["ghost"] == 0
    assert owner.motions.last_dispatched_notifications == ()


def test_motion_callbacks_wait_for_exact_successful_frame_and_dispatch_once():
    owner = controller(events=True)
    seen = []

    def callback(notification):
        seen.append((notification.kind, notification.value, owner.model.generation))

    owner.motions.start_action(motion(owner, events=((.2, "cue"),), duration=.3), 0,
        on_began=callback, on_finished=callback)
    owner.motions.set_event_callback(callback)
    first = owner.evaluate(.1, .1)
    assert not seen
    with pytest.raises(AnimationError):
        owner.dispatch_motion_notifications(replace(first))
    assert owner.dispatch_motion_notifications(first) == ()
    assert seen == [("began", None, 1)]
    with pytest.raises(AnimationError):
        owner.dispatch_motion_notifications(first)
    second = owner.evaluate(.2, .1)
    assert seen == [("began", None, 1)]
    owner.dispatch_motion_notifications(second)
    assert ("user", "cue", 2) in seen
    third = owner.evaluate(.3, .1)
    owner.dispatch_motion_notifications(third)
    assert seen[-1] == ("finished", None, 3)


def test_retirement_fences_pending_motion_callbacks():
    owner = controller(events=True)
    seen = []
    owner.motions.start_action(motion(owner), 0, on_began=seen.append)
    frame = owner.evaluate(.1, .1)
    owner.retire()
    with pytest.raises(AnimationError):
        owner.dispatch_motion_notifications(frame)
    assert not seen and owner.model.generation == 1


def test_cross_thread_or_reentrant_dispatch_cannot_evaluate_core_twice():
    owner = controller(events=True)
    errors = []

    def reentrant(notification):
        owner.evaluate(.2, .1)

    owner.motions.start_action(motion(owner), 0, on_began=reentrant)
    frame = owner.evaluate(.1, .1)

    def foreign_thread():
        try:
            owner.dispatch_motion_notifications(frame)
        except AnimationError as error:
            errors.append(type(error))

    task = Thread(target=foreign_thread)
    task.start()
    task.join()
    assert errors == [AnimationError]
    assert owner.dispatch_motion_notifications(frame) == ("motion_callback_failed",)
    assert owner.model.generation == 1
    assert len([call for call in owner.model.calls if call == ("update",)]) == 1
