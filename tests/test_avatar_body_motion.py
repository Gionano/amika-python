"""Owned torso-follow state and additive authored-idle pre-physics fixtures."""

import math
from threading import Thread

import pytest

from amika.avatar.authored_parameters import AuthoredParameterError
from amika.avatar.body_motion import (
    BodyMotionController, BodyParameter, apply_idle_physics_body_offsets,
    resolve_physics_body_parameters,
)
from amika.avatar.native_motion import ParameterRange


def catalogue():
    return {
        "ParamAngleX": ParameterRange(-30, 30, 3),
        "ParamAngleY": ParameterRange(-30, 30, -3),
        "ParamAngleZ": ParameterRange(-30, 30, 0),
        "ParamBodyAngleX": ParameterRange(-30, 40, 5),
        "ParamBodyX": ParameterRange(-15, 15, 0),
        "ParamBodyAngleY": ParameterRange(-30, 30, 0),
        "ParamBodyAngleZ": ParameterRange(-30, 30, 2),
        "hair": ParameterRange(-1, 1, 0),
    }


def defaults(parameters):
    return {name: bounds.default for name, bounds in parameters.items()}


BODY = ("ParamBodyAngleX", "ParamBodyAngleY", "ParamBodyAngleZ")


def test_body_selection_requires_scanned_head_and_actual_output():
    parameters = catalogue()
    selected = resolve_physics_body_parameters(parameters, ("ParamBodyX", "ParamBodyAngleY"))
    assert selected["bodyX"] == BodyParameter("ParamBodyX", "ParamAngleX")
    assert selected["bodyY"] == BodyParameter("ParamBodyAngleY", "ParamAngleY")
    assert selected["bodyZ"] is None
    del parameters["ParamAngleY"]
    assert resolve_physics_body_parameters(parameters, BODY)["bodyY"] is None
    with pytest.raises(TypeError):
        selected["bodyX"] = None


def test_primary_physics_body_wins_over_secondary_candidate():
    selected = resolve_physics_body_parameters(catalogue(), (*BODY, "ParamBodyX"))
    assert selected["bodyX"] == BodyParameter("ParamBodyAngleX", "ParamAngleX")


def test_absent_physics_rig_leaves_every_input_value_unchanged():
    parameters = catalogue()
    values = defaults(parameters)
    controller = BodyMotionController(parameters)
    assert all(value is None for value in controller.parameters.values())
    assert controller.update(values, {"bodyX": 3}, .1) == values
    assert controller.offsets == {}


def test_body_follow_subtracts_head_default_and_uses_fresh_baseline():
    parameters = catalogue()
    values = defaults(parameters)
    values["ParamAngleX"] = 12  # Follow is 3, not 4.
    controller = BodyMotionController(parameters, BODY)
    alpha = 1 - math.exp(-.1 / .18)
    first = controller.update(values, {"bodyX": 1}, .1)
    assert first["ParamBodyAngleX"] == pytest.approx(5 + 8 * alpha)
    second = controller.update(values, {"bodyX": 1}, .1)
    assert second["ParamBodyAngleX"] == pytest.approx(5 + 8 * (1 - (1 - alpha)**2))
    assert first["hair"] == values["hair"]
    assert values["ParamBodyAngleX"] == 5
    assert first["ParamBodyAngleX"] < second["ParamBodyAngleX"] < 13


def test_body_strength_zero_preserves_follow_and_fades_existing_gesture():
    parameters = catalogue()
    values = defaults(parameters)
    values["ParamAngleX"] = 12
    controller = BodyMotionController(parameters, BODY)
    active = controller.update(values, {"bodyX": 1}, .1)
    faded = controller.update(values, {"bodyX": 1}, .1, strength=0)
    assert 8 < active["ParamBodyAngleX"]
    assert 8 < faded["ParamBodyAngleX"] < active["ParamBodyAngleX"]
    for _ in range(30):
        faded = controller.update(values, {}, .1, enabled=False)
    assert faded["ParamBodyAngleX"] == pytest.approx(8, abs=1e-6)


def test_body_ranges_are_default_centered_and_roll_stays_narrow():
    parameters = catalogue()
    values = defaults(parameters)
    controller = BodyMotionController(parameters, BODY)
    for _ in range(40):
        positive = controller.update(values, {"bodyX": 100, "bodyY": 100, "bodyZ": 100}, .1)
    assert positive["ParamBodyAngleX"] == pytest.approx(25, abs=1e-7)
    assert positive["ParamBodyAngleY"] == pytest.approx(20, abs=1e-7)
    assert positive["ParamBodyAngleZ"] == pytest.approx(12, abs=1e-7)
    for _ in range(80):
        negative = controller.update(values, {"bodyX": -100, "bodyY": -100, "bodyZ": -100}, .1)
    assert negative["ParamBodyAngleX"] == pytest.approx(-15, abs=1e-7)
    assert negative["ParamBodyAngleY"] == pytest.approx(-20, abs=1e-7)
    assert negative["ParamBodyAngleZ"] == pytest.approx(-8, abs=1e-7)


def test_target_clamps_before_smoothing_on_changing_baseline():
    parameters = catalogue()
    values = defaults(parameters)
    controller = BodyMotionController(parameters, BODY)
    controller.update(values, {"bodyX": 1}, .1)
    old = controller.offsets["bodyX"]
    values["ParamBodyAngleX"] = 24
    alpha = 1 - math.exp(-.1 / .18)
    result = controller.update(values, {"bodyX": 1}, .1)
    assert controller.offsets["bodyX"] == pytest.approx(old + (1 - old) * alpha)
    assert result["ParamBodyAngleX"] == 25


def test_delta_is_clamped_and_zero_delta_keeps_offset_history():
    parameters = catalogue()
    values = defaults(parameters)
    first = BodyMotionController(parameters, BODY)
    second = BodyMotionController(parameters, BODY)
    assert first.update(values, {"bodyX": 1}, 3) == second.update(values, {"bodyX": 1}, .1)
    offsets = dict(first.offsets)
    assert first.update(values, {"bodyX": -1}, 0) == first.update(values, {"bodyX": -1}, -1)
    assert first.offsets == offsets


def test_reset_clears_owned_history_and_exposed_history_is_immutable():
    parameters = catalogue()
    values = defaults(parameters)
    controller = BodyMotionController(parameters, BODY)
    first = controller.update(values, {"bodyX": 1}, .1)
    snapshot = controller.offsets
    with pytest.raises(TypeError):
        snapshot["bodyX"] = 0
    controller.reset()
    assert controller.offsets == {}
    assert snapshot["bodyX"] != 0
    assert controller.update(values, {"bodyX": 1}, .1) == first


def test_degenerate_body_ranges_do_not_allocate_offsets():
    parameters = catalogue()
    parameters["ParamBodyAngleX"] = ParameterRange(5, 5, 5)
    controller = BodyMotionController(parameters, ("ParamBodyAngleX",))
    values = defaults(parameters)
    assert controller.update(values, {"bodyX": 3}, .1) == values
    assert controller.offsets == {}


@pytest.mark.parametrize("options", [{"delta": math.nan}, {"delta": True},
    {"strength": math.inf}, {"enabled": "off"}, {"pose": {"bodyX": math.nan}},
    {"pose": []}])
def test_invalid_body_inputs_do_not_advance_history(options):
    parameters = catalogue()
    values = defaults(parameters)
    controller = BodyMotionController(parameters, BODY)
    controller.update(values, {"bodyX": 1}, .1)
    before = dict(controller.offsets)
    arguments = {"pose": {}, "delta": .1, **options}
    with pytest.raises(AuthoredParameterError):
        controller.update(values, **arguments)
    assert controller.offsets == before


def test_invalid_unrelated_frame_value_is_rejected_before_body_history_advances():
    parameters = catalogue()
    values = defaults(parameters)
    controller = BodyMotionController(parameters, BODY)
    values["hair"] = math.nan
    with pytest.raises(AuthoredParameterError):
        controller.update(values, {"bodyX": 1}, .1)
    assert controller.offsets == {}


def test_cross_thread_updates_preserve_owned_body_history():
    parameters = catalogue()
    controller = BodyMotionController(parameters, BODY)
    errors = []

    def update():
        try:
            controller.update(defaults(parameters), {"bodyX": 1}, .1)
        except AuthoredParameterError as error:
            errors.append(error)

    thread = Thread(target=update)
    thread.start()
    thread.join(1)
    assert not thread.is_alive() and len(errors) == 1
    assert controller.offsets == {}


def test_idle_body_additions_are_separate_unscaled_and_default_centered():
    parameters = catalogue()
    values = defaults(parameters)
    body = BodyMotionController(parameters, BODY)
    result = apply_idle_physics_body_offsets(values, parameters, body.parameters,
        {"bodyX": 1, "bodyY": -1, "bodyZ": .5, "headX": 100, "trackingWeight": 0})
    assert result["ParamBodyAngleX"] == 10
    assert result["ParamBodyAngleY"] == -5
    assert result["ParamBodyAngleZ"] == 4.5
    assert result["ParamAngleX"] == 3
    assert values["ParamBodyAngleX"] == 5
    assert body.offsets == {}
    limited = apply_idle_physics_body_offsets(values, parameters, body.parameters,
        {"bodyX": -10, "bodyY": 10, "bodyZ": -10})
    assert [limited[name] for name in BODY] == [-15, 20, -8]


def test_missing_idle_body_controls_are_explicit_noops():
    parameters = catalogue()
    values = defaults(parameters)
    assert apply_idle_physics_body_offsets(values, parameters, {}, {"bodyX": 1}) == values
    controls = resolve_physics_body_parameters(parameters, ())
    assert apply_idle_physics_body_offsets(values, parameters, controls, {"bodyX": 1}) == values


@pytest.mark.parametrize("controls", [{"other": None}, {"bodyX": "ParamBodyAngleX"},
    {"bodyX": BodyParameter("missing", "ParamAngleX")},
    {"bodyX": BodyParameter("hair", "ParamAngleX")},
    {"bodyX": BodyParameter("ParamBodyAngleX", "ParamAngleY")},
    {"bodyX": BodyParameter([], "ParamAngleX")}])
def test_invalid_idle_body_selection_rejects(controls):
    parameters = catalogue()
    with pytest.raises(AuthoredParameterError):
        apply_idle_physics_body_offsets(defaults(parameters), parameters, controls, {})
