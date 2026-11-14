"""Frame ownership/order regressions with a deterministic Core fixture."""

from threading import Thread
from types import SimpleNamespace

import pytest

from amika.avatar.native_animation import AnimationController, AnimationError
from amika.avatar.native_expression import parse_expression
from amika.avatar.native_motion import ParameterRange, parse_motion


class CoreFixture:
    def __init__(self):
        self.parameter_catalogue = {name: ParameterRange(-1, 1, 0) for name in ("p", "q")}
        self.parts = (SimpleNamespace(id="part"),)
        self.values = {"p": 0., "q": 0.}
        self.opacities = {"part": 1.}
        self.generation = 0
        self.calls = []
        self.refuse = False

    def parameter_values(self):
        return dict(self.values)

    def part_opacities(self):
        return dict(self.opacities)

    def set_parameter(self, name, value):
        self.calls.append(("parameter", name, value))
        if self.refuse:
            return False
        self.values[name] = value
        return True

    def set_part_opacity(self, name, value):
        self.calls.append(("part", name, value))
        self.opacities[name] = value
        return True

    def update(self):
        self.calls.append(("update",))
        self.generation += 1

    def drawables(self):
        self.calls.append(("snapshot",))
        return (self.generation,)


def motion(parameters, value, *, target="Parameter", name="p"):
    document = {"Version": 3, "FadeInTime": 0, "FadeOutTime": 0,
        "Meta": {"Duration": 1, "Fps": 30, "Loop": False, "CurveCount": 1,
                 "TotalSegmentCount": 1, "TotalPointCount": 2},
        "Curves": [{"Target": target, "Id": name, "Segments": [0, value, 0, 1, value]}]}
    return parse_motion(document, parameters, parts=("part",))


def test_idle_is_saved_before_action_expression_offsets_and_physics():
    core = CoreFixture()
    controller = AnimationController(core)
    controller.motions.start_idle(motion(controller.parameters, .2), 0)
    action = controller.motions.start_action(motion(controller.parameters, .5), 0)
    expression = parse_expression({"FadeInTime": 0, "Parameters": [
        {"Id": "p", "Value": .1, "Blend": "Add"}]}, controller.parameters)
    controller.expressions.start(expression, 0)
    physics_inputs = []

    def physics(values, delta):
        physics_inputs.append((dict(values), delta))
        return {**values, "p": values["p"] + .1}

    controller.physics = SimpleNamespace(evaluate=physics)
    first = controller.evaluate(.1, .1, offsets={"p": .1}, part_overrides={"part": 0})
    assert first.parameters["p"] == pytest.approx(.8)
    assert physics_inputs[-1][0]["p"] == pytest.approx(.7)
    assert first.part_opacities["part"] == 0
    assert core.calls[-2:] == [("update",), ("snapshot",)]
    controller.motions.cancel(action, .1, fade_out=0)
    second = controller.evaluate(.2, .1, offsets={"p": .1})
    third = controller.evaluate(.3, .1, offsets={"p": .1})
    assert second.parameters["p"] == pytest.approx(.5)
    assert third.parameters["p"] == pytest.approx(.5)
    assert second.part_opacities["part"] == 1
    assert [item for item in core.calls if item == ("update",)] == [("update",)] * 3
    assert first.parameters["p"] == pytest.approx(.8)
    with pytest.raises(TypeError):
        first.parameters["p"] = 0


def test_blink_precedes_expression_and_face_and_overrides_precede_physics():
    core = CoreFixture()
    controller = AnimationController(core)
    expression = parse_expression({"FadeInTime": 0, "Parameters": [
        {"Id": "p", "Value": .5, "Blend": "Multiply"}]}, controller.parameters)
    controller.expressions.start(expression, 0)
    frame = controller.evaluate(.1, .1, blink_values={"p": .8},
        face_values={"q": .3}, overrides={"q": .4}, offsets={"q": .1})
    assert frame.parameters == pytest.approx({"p": .4, "q": .5})


def test_model_opacity_is_separate_from_core_drawable_or_parameter_values():
    core = CoreFixture()
    controller = AnimationController(core)
    controller.motions.start_action(motion(controller.parameters, .35,
        target="Model", name="Opacity"), 0)
    frame = controller.evaluate(.1, .1)
    assert frame.model_opacity == pytest.approx(.35)
    assert frame.parameters == {"p": 0, "q": 0}


@pytest.mark.parametrize("options", [{"offsets": {"missing": 1}},
    {"blink_values": {"p": float("nan")}}, {"face_values": {"q": True}},
    {"part_overrides": {"missing": 0}}, {"part_overrides": {"part": 2}},
    {"overrides": []}, {"offsets": {"p": 10**1000}}])
def test_rejected_caller_data_does_not_advance_components_or_core(options):
    core = CoreFixture()
    controller = AnimationController(core)
    with pytest.raises(AnimationError):
        controller.evaluate(.1, .1, **options)
    assert not core.calls
    assert controller.evaluate(.1, .1).generation == 1


@pytest.mark.parametrize("now,delta", [(.1, .1), (.05, .05), (.2, .2),
    (float("nan"), .1), (.2, -.1), (.4, .3)])
def test_duplicate_or_inconsistent_clock_cannot_double_evaluate_physics(now, delta):
    core = CoreFixture()
    controller = AnimationController(core)
    controller.evaluate(.1, .1)
    before = list(core.calls)
    with pytest.raises(AnimationError):
        controller.evaluate(now, delta)
    assert core.calls == before
    assert controller.evaluate(.2, .1).generation == 2


def test_native_failure_retires_controller_without_publishing_partial_frame():
    core = CoreFixture()
    controller = AnimationController(core)
    core.refuse = True
    with pytest.raises(AnimationError):
        controller.evaluate(.1, .1)
    assert core.generation == 0
    core.refuse = False
    before = list(core.calls)
    with pytest.raises(AnimationError, match="retired"):
        controller.evaluate(.2, .1)
    assert core.calls == before


def test_bulk_core_frame_commit_preserves_composition_order_and_single_update():
    core = CoreFixture()
    def commit(parameters, parts):
        core.calls.append(("frame", dict(parameters), dict(parts)))
        core.values.update(parameters)
        core.opacities.update(parts)
        return True
    core.set_frame_values = commit
    controller = AnimationController(core)
    controller.motions.start_idle(motion(controller.parameters, .2), 0)
    controller.motions.start_action(motion(controller.parameters, .5), 0)
    expression = parse_expression({"FadeInTime": 0, "Parameters": [
        {"Id": "p", "Value": .1, "Blend": "Add"}]}, controller.parameters)
    controller.expressions.start(expression, 0)
    physics_inputs = []
    def physics(values, delta):
        physics_inputs.append((dict(values), delta))
        return {**values, "p": values["p"] + .1}
    controller.physics = SimpleNamespace(evaluate=physics)
    frame = controller.evaluate(.1, .1, offsets={"p": .1}, part_overrides={"part": .3})
    assert frame.parameters == pytest.approx({"p": .8, "q": 0})
    assert frame.part_opacities == {"part": .3}
    assert physics_inputs == [({"p": pytest.approx(.7), "q": 0}, .1)]
    assert core.calls == [("frame", pytest.approx({"p": .8, "q": 0}), {"part": .3}),
                          ("update",), ("snapshot",)]
    assert frame.generation == 1


def test_bulk_core_frame_refusal_retires_before_update_or_snapshot():
    core = CoreFixture()
    def refuse(parameters, parts):
        core.calls.append(("frame", dict(parameters), dict(parts)))
        return False
    core.set_frame_values = refuse
    controller = AnimationController(core)
    with pytest.raises(AnimationError, match="frame catalogue"):
        controller.evaluate(.1, .1)
    assert core.calls == [("frame", {"p": 0., "q": 0.}, {"part": 1.})]
    assert core.generation == 0
    with pytest.raises(AnimationError, match="retired"):
        controller.evaluate(.2, .1)


def test_raising_bulk_core_commit_retires_before_update_snapshot_or_second_commit():
    core = CoreFixture()
    def failure(parameters, parts):
        core.calls.append(("frame", dict(parameters), dict(parts)))
        raise RuntimeError("synthetic bulk commit failure")
    core.set_frame_values = failure
    controller = AnimationController(core)
    with pytest.raises(RuntimeError, match="synthetic bulk commit"):
        controller.evaluate(.1, .1)
    assert core.calls == [("frame", {"p": 0., "q": 0.}, {"part": 1.})]
    assert core.generation == 0
    with pytest.raises(AnimationError, match="retired"):
        controller.evaluate(.2, .1)
    assert len(core.calls) == 1


def test_cross_thread_frame_does_not_mutate_the_owned_model():
    core = CoreFixture()
    controller = AnimationController(core)
    failures = []

    def other_thread():
        try:
            controller.evaluate(.1, .1)
        except AnimationError as error:
            failures.append(error)

    thread = Thread(target=other_thread)
    thread.start()
    thread.join(1)
    assert not thread.is_alive() and len(failures) == 1 and not core.calls
    assert controller.evaluate(.1, .1).generation == 1


def test_unsupported_buffered_opt_in_preserves_default_snapshot_path_and_call_order():
    core = CoreFixture()
    controller = AnimationController(core)
    assert not controller.enable_buffered_drawables() and not core.calls
    frame = controller.evaluate(.1, .1)
    assert frame.drawables == (1,)
    assert core.calls[-2:] == [("update",), ("snapshot",)]


def test_buffered_opt_in_takes_effect_after_default_frame_without_extra_evaluation():
    core = CoreFixture()
    def buffered():
        core.calls.append(("buffered_snapshot",))
        return (core.generation, "buffered")
    core.buffered_drawables = buffered
    controller = AnimationController(core)
    assert controller.evaluate(.1, .1).drawables == (1,)
    before = list(core.calls)
    assert controller.enable_buffered_drawables() and core.calls == before
    assert controller.evaluate(.2, .1).drawables == (2, "buffered")
    assert core.calls[-2:] == [("update",), ("buffered_snapshot",)]
    assert core.calls.count(("update",)) == 2 and core.calls.count(("snapshot",)) == 1


def test_failed_buffered_snapshot_retires_without_retrying_eager_path():
    core = CoreFixture()
    def buffered_failure():
        core.calls.append(("buffered_snapshot",))
        raise RuntimeError("synthetic buffered snapshot failure")
    core.buffered_drawables = buffered_failure
    controller = AnimationController(core)
    assert controller.enable_buffered_drawables()
    with pytest.raises(RuntimeError, match="synthetic buffered snapshot"):
        controller.evaluate(.1, .1)
    assert core.calls[-2:] == [("update",), ("buffered_snapshot",)]
    assert ("snapshot",) not in core.calls
    before = list(core.calls)
    with pytest.raises(AnimationError, match="retired"):
        controller.enable_buffered_drawables()
    with pytest.raises(AnimationError, match="retired"):
        controller.evaluate(.2, .1)
    assert core.calls == before


def test_cross_thread_buffered_opt_in_does_not_change_controller_reader():
    core = CoreFixture()
    core.buffered_drawables = lambda: (core.generation,)
    controller = AnimationController(core)
    failures = []
    def other_thread():
        try:
            controller.enable_buffered_drawables()
        except AnimationError as error:
            failures.append(error)
    thread = Thread(target=other_thread)
    thread.start()
    thread.join(1)
    assert not thread.is_alive() and len(failures) == 1 and not core.calls
    assert controller.evaluate(.1, .1).drawables == (1,)
    assert core.calls[-1] == ("snapshot",)
