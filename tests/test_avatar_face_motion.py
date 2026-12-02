"""Deterministic face timing and fresh-frame regressions; no native/audio I/O."""

import math
import gc
from types import MappingProxyType, SimpleNamespace
import weakref

import pytest

from amika.avatar.face_motion import (
    BlinkController, BlinkState, BreathController, BreathParameter,
    DEFAULT_BREATH_PARAMETERS, FaceMotionError, MouthController, prepare_face_catalogue,
)
from amika.avatar import face_motion
from amika.avatar.native_motion import ParameterRange


def frame():
    catalogue = {
        "ParamEyeLOpen": ParameterRange(0, 1, 1),
        "ParamEyeROpen": ParameterRange(0, 1, 1),
        "ParamMouthOpenY": ParameterRange(0, 1, 0),
        "ParamAngleX": ParameterRange(-30, 30, 0),
        "ParamAngleY": ParameterRange(-30, 30, 0),
        "ParamAngleZ": ParameterRange(-30, 30, 0),
        "ParamBreath": ParameterRange(0, 1, .5),
    }
    return {name: bounds.default for name, bounds in catalogue.items()}, catalogue


def test_blink_default_schedule_strict_deadline_and_synchronous_eyes():
    values, catalogue = frame()
    calls = []
    controller = BlinkController(("ParamEyeLOpen", "ParamEyeROpen"),
        random_source=lambda: calls.append(True) or .5)
    first = controller.apply(values, catalogue, 0)
    assert controller.state is BlinkState.INTERVAL
    assert calls == [True]
    assert first["ParamEyeLOpen"] == first["ParamEyeROpen"] == 1
    for _ in range(14):
        exact = controller.apply(values, catalogue, .25)
    assert controller.elapsed == 3.5
    assert controller.state is BlinkState.INTERVAL
    assert exact["ParamEyeLOpen"] == 1
    crossed = controller.apply(values, catalogue, .125)
    assert controller.state is BlinkState.CLOSING
    assert crossed["ParamEyeLOpen"] == 1
    halfway = controller.apply(values, catalogue, .05)
    assert halfway["ParamEyeLOpen"] == pytest.approx(.5)
    assert halfway["ParamEyeROpen"] == pytest.approx(.5)
    assert calls == [True]
    assert values["ParamEyeLOpen"] == 1


def test_blink_completes_only_one_phase_per_frame_without_overshoot_carry():
    values, catalogue = frame()
    calls = []
    controller = BlinkController(("ParamEyeLOpen",),
        random_source=lambda: calls.append(True) or 0,
        closing=.125, closed=.0625, opening=.125)
    controller.apply(values, catalogue, 0)
    controller.apply(values, catalogue, .25)
    assert controller.state is BlinkState.CLOSING
    assert controller.apply(values, catalogue, .25)["ParamEyeLOpen"] == 0
    assert controller.state is BlinkState.CLOSED
    assert controller.apply(values, catalogue, 0)["ParamEyeLOpen"] == 0
    assert controller.state is BlinkState.CLOSED
    assert controller.apply(values, catalogue, .25)["ParamEyeLOpen"] == 0
    assert controller.state is BlinkState.OPENING
    assert controller.apply(values, catalogue, .0625)["ParamEyeLOpen"] == .5
    assert controller.apply(values, catalogue, .0625)["ParamEyeLOpen"] == 1
    assert controller.state is BlinkState.INTERVAL
    assert calls == [True, True]


def test_blink_reset_restarts_first_frame_and_schedule():
    values, catalogue = frame()
    controller = BlinkController(("ParamEyeLOpen",), random_source=lambda: 0)
    controller.apply(values, catalogue, 0)
    controller.apply(values, catalogue, .1)
    controller.apply(values, catalogue, .05)
    assert controller.state is BlinkState.CLOSING
    controller.reset()
    assert controller.elapsed == 0
    assert controller.state is BlinkState.FIRST
    assert controller.apply(values, catalogue, 0)["ParamEyeLOpen"] == 1


def test_blink_missing_ids_are_explicitly_ignored_without_selecting_other_eyes():
    values, catalogue = frame()
    values["ParamEyeLOpen"] = .4
    controller = BlinkController(("missing",), random_source=lambda: 0)
    result = controller.apply(values, catalogue, .1)
    assert result == values
    assert result is not values
    assert controller.elapsed == .1


def test_blink_clamps_open_value_to_selected_actual_bounds():
    catalogue = {"custom": ParameterRange(-1, .7, 0)}
    controller = BlinkController(("custom",), random_source=lambda: 0)
    assert controller.apply({"custom": 0}, catalogue, 0) == {"custom": .7}


@pytest.mark.parametrize("random_value", [True, None, "0", float("nan"), float("inf"), -1, 1])
def test_invalid_random_sample_does_not_commit_blink_clock_or_state(random_value):
    values, catalogue = frame()
    controller = BlinkController(("ParamEyeLOpen",), random_source=lambda: random_value)
    with pytest.raises(FaceMotionError):
        controller.apply(values, catalogue, .1)
    assert controller.elapsed == 0
    assert controller.state is BlinkState.FIRST


def test_breath_defaults_match_authored_head_and_chest_settings():
    assert [(item.parameter_id, item.offset, item.peak, item.cycle, item.weight)
        for item in DEFAULT_BREATH_PARAMETERS] == [
        ("ParamAngleX", 0, 8, 6.5345, .35),
        ("ParamAngleY", 0, 5, 3.5345, .3),
        ("ParamAngleZ", 0, 6, 5.5345, .3),
        ("ParamBreath", .5, .5, 3.2345, 1)]
    values, catalogue = frame()
    values["ParamBreath"] = 0
    controller = BreathController()
    result = controller.apply(values, catalogue, 0)
    assert result["ParamBreath"] == .5
    assert result["ParamAngleX"] == result["ParamAngleY"] == result["ParamAngleZ"] == 0
    assert result["ParamMouthOpenY"] == values["ParamMouthOpenY"]


def test_breath_adds_to_fresh_base_and_does_not_accumulate_previous_frame_offsets():
    catalogue = {"angle": ParameterRange(-100, 100, 0)}
    values = {"angle": 10}
    controller = BreathController((BreathParameter("angle", 2, 8, 1, .5),))
    first = controller.apply(values, catalogue, .25)
    second = controller.apply(values, catalogue, .25)
    third = controller.apply(values, catalogue, .25)
    assert first["angle"] == 15
    assert second["angle"] == pytest.approx(11)
    assert third["angle"] == 7
    assert values == {"angle": 10}
    assert first["angle"] == 15
    assert controller.elapsed == .75


def test_breath_clamps_after_addition_and_ignores_missing_selected_ids():
    catalogue = {"a": ParameterRange(-1, 1, 0)}
    controller = BreathController((
        BreathParameter("a", 2, 8, 1, .5),
        BreathParameter("missing", 2, 8, 1, .5)))
    assert controller.apply({"a": .8}, catalogue, .25) == {"a": 1}
    assert controller.apply({"a": .8}, catalogue, .25) == {"a": 1}
    assert controller.apply({"a": .8}, catalogue, .25) == {"a": -1}


def test_breath_timing_depends_on_accumulated_delta_not_number_of_frames():
    values, catalogue = frame()
    one, two = BreathController(), BreathController()
    expected = one.apply(values, catalogue, .2)
    two.apply(values, catalogue, .1)
    assert two.apply(values, catalogue, .1) == pytest.approx(expected)
    assert one.elapsed == two.elapsed == .2
    one.reset()
    assert one.apply(values, catalogue, 0) == BreathController().apply(values, catalogue, 0)


def test_breath_ordered_duplicate_ids_preserve_weighted_adds_and_clamping():
    catalogue = {"a": ParameterRange(-1, 1, 0)}
    controller = BreathController((BreathParameter("a", 2, 0, 1, 1),
        BreathParameter("a", -1, 0, 1, 1)))
    assert controller.apply({"a": 0}, catalogue, 0) == {"a": 0}


def test_mouth_uses_persistent_smoothed_amplitude_over_fresh_expression_base():
    values, catalogue = frame()
    values["ParamMouthOpenY"] = .9
    controller = MouthController()
    first = controller.apply(values, catalogue, 1, .1)
    expected = 1 - math.exp(-1.4)
    assert first["ParamMouthOpenY"] == pytest.approx(expected)
    assert controller.smoothed == pytest.approx(expected)
    closed = controller.apply(values, catalogue, 0, .1)
    assert closed["ParamMouthOpenY"] == pytest.approx(expected * math.exp(-1.4))
    assert values["ParamMouthOpenY"] == .9
    assert first["ParamMouthOpenY"] == pytest.approx(expected)
    controller.reset()
    assert controller.smoothed == 0
    assert controller.apply(values, catalogue, 1, 0)["ParamMouthOpenY"] == 0


def test_mouth_exponential_response_is_frame_rate_independent_for_constant_target():
    values, catalogue = frame()
    one, two = MouthController(), MouthController()
    expected = one.apply(values, catalogue, 1, .2)
    two.apply(values, catalogue, 1, .1)
    assert two.apply(values, catalogue, 1, .1) == pytest.approx(expected)


def test_scalar_mouth_samples_ease_between_target_updates_at_different_frame_rates():
    one, two = MouthController(None), MouthController(None)
    first = two.sample(1, 1 / 120)
    second = two.sample(1, 1 / 120)
    assert 0 < first < second < 1
    assert first == pytest.approx(1 - math.exp(-14 / 120))
    assert second == pytest.approx(one.sample(1, 1 / 60))
    released = two.sample(0, 1 / 60)
    assert released == pytest.approx(second * math.exp(-14 / 60))
    assert 0 < released < second


@pytest.mark.parametrize("level, expected", [(-.5, 0), (2, 1 - math.exp(-1.4))])
def test_mouth_clips_audio_level_to_unit_interval(level, expected):
    values, catalogue = frame()
    controller = MouthController()
    assert controller.apply(values, catalogue, level, .1)["ParamMouthOpenY"] == pytest.approx(expected)


def test_mouth_ignores_missing_selected_id_and_does_not_choose_alternate_mouth():
    catalogue = {"ParamMouthForm": ParameterRange(-1, 1, 0)}
    controller = MouthController()
    assert controller.apply({"ParamMouthForm": .4}, catalogue, 1, .1) == {"ParamMouthForm": .4}
    assert controller.smoothed > 0
    values, catalogue = frame()
    assert controller.apply(values, catalogue, 1, .1)["ParamMouthOpenY"] == pytest.approx(
        1 - math.exp(-2.8))


def test_mouth_explicit_none_disables_writes_and_zero_smoothing_preserves_zero_level():
    values, catalogue = frame()
    assert MouthController(None).apply(values, catalogue, 1, .1) == values
    assert MouthController(smoothing=0).apply(values, catalogue, 1, .1)["ParamMouthOpenY"] == 0


def test_mouth_clamps_output_to_actual_model_bounds():
    catalogue = {"custom": ParameterRange(.2, .6, .2)}
    controller = MouthController("custom")
    assert controller.apply({"custom": .4}, catalogue, 1, .1) == {"custom": .6}
    controller.reset()
    assert controller.apply({"custom": .4}, catalogue, 0, 0) == {"custom": .2}


@pytest.mark.parametrize("component", ["blink", "breath", "mouth"])
@pytest.mark.parametrize("delta", [True, None, float("nan"), float("inf"), -.1, .250001])
def test_invalid_delta_is_rejected_before_component_state_changes(component, delta):
    values, catalogue = frame()
    if component == "blink":
        controller = BlinkController(("ParamEyeLOpen",), random_source=lambda: 0)
    elif component == "breath":
        controller = BreathController()
    else:
        controller = MouthController()
    with pytest.raises(FaceMotionError):
        if component == "mouth":
            controller.apply(values, catalogue, 1, delta)
        else:
            controller.apply(values, catalogue, delta)
    if component == "mouth":
        assert controller.smoothed == 0
    else:
        assert controller.elapsed == 0


@pytest.mark.parametrize("component", ["blink", "breath", "mouth"])
@pytest.mark.parametrize("problem", ["incomplete", "unknown", "nonfinite", "invalid_bounds"])
def test_invalid_parameter_frame_is_admitted_before_component_advancement(component, problem):
    values, catalogue = frame()
    if problem == "incomplete":
        values.pop("ParamAngleX")
    elif problem == "unknown":
        values["other"] = 0
    elif problem == "nonfinite":
        values["ParamAngleX"] = float("nan")
    else:
        catalogue["ParamAngleX"] = SimpleNamespace(minimum=5, maximum=1, default=2)
    random_calls = []
    if component == "blink":
        controller = BlinkController(("ParamEyeLOpen",),
            random_source=lambda: random_calls.append(True) or 0)
    elif component == "breath":
        controller = BreathController()
    else:
        controller = MouthController()
    with pytest.raises(FaceMotionError):
        if component == "mouth":
            controller.apply(values, catalogue, 1, .1)
        else:
            controller.apply(values, catalogue, .1)
    assert not random_calls
    if component == "mouth":
        assert controller.smoothed == 0
    else:
        assert controller.elapsed == 0


@pytest.mark.parametrize("constructor", [
    lambda: BlinkController("eye"),
    lambda: BlinkController(("eye",) * 65),
    lambda: BlinkController(("",)),
    lambda: BlinkController(("e\0ye",)),
    lambda: BlinkController(("eye",), interval=.4),
    lambda: BlinkController(("eye",), closing=0),
    lambda: BlinkController(("eye",), closed=float("nan")),
    lambda: BlinkController(("eye",), opening=1e-30),
    lambda: BlinkController(("eye",), random_source=1),
    lambda: BreathController(({},)),
    lambda: BreathController((BreathParameter("p", 0, 1, 1, 1),) * 65),
    lambda: BreathParameter("p", 0, 1, 0, 1),
    lambda: BreathParameter("p", 0, 1, 1, 2),
    lambda: BreathParameter("p", 0, True, 1, 1),
    lambda: MouthController(""),
    lambda: MouthController(smoothing=-1),
    lambda: MouthController(smoothing=float("nan")),
])
def test_invalid_configuration_is_rejected(constructor):
    with pytest.raises(FaceMotionError):
        constructor()


@pytest.mark.parametrize("level", [True, None, float("nan"), float("inf"), 10**400])
def test_invalid_mouth_level_does_not_mutate_smoothing(level):
    values, catalogue = frame()
    controller = MouthController()
    with pytest.raises(FaceMotionError):
        controller.apply(values, catalogue, level, .1)
    assert controller.smoothed == 0


def test_prepared_faces_match_public_path_over_variable_frame_times_and_fresh_values():
    values, catalogue = frame()
    prepared = prepare_face_catalogue(catalogue)
    public = (BlinkController(("ParamEyeLOpen", "ParamEyeROpen"), random_source=lambda: .1),
        BreathController(), MouthController())
    owned = (BlinkController(("ParamEyeLOpen", "ParamEyeROpen"), random_source=lambda: .1),
        BreathController(), MouthController())
    for index in range(100):
        delta = (.016, .1, 0, .05, .25)[index % 5]
        fresh = {name: value + math.sin(index / 7) * 40 for name, value in values.items()}
        expected = public[0].apply(fresh, catalogue, delta)
        actual = owned[0].apply(fresh, prepared, delta)
        assert actual == expected
        expected = public[1].apply(expected, catalogue, delta)
        actual = owned[1].apply(actual, prepared, delta)
        assert actual == expected
        expected = public[2].apply(expected, catalogue, index % 4 - 1, delta)
        actual = owned[2].apply(actual, prepared, index % 4 - 1, delta)
        assert actual == expected
        assert (owned[0].state, owned[0].elapsed, owned[0]._state_started, owned[0]._next_blink,
            owned[1].elapsed, owned[2].smoothed) == (
                public[0].state, public[0].elapsed, public[0]._state_started, public[0]._next_blink,
                public[1].elapsed, public[2].smoothed)


def test_prepared_catalogue_detaches_mutable_maps_ranges_and_ignores_foreign_clamp():
    def forbidden(*args):
        raise AssertionError("Foreign range methods must never enter the prepared frame.")
    bounds = SimpleNamespace(minimum=-1, maximum=1, default=0, clamp=forbidden)
    source = {"p": bounds}
    public = MappingProxyType(source)
    prepared = prepare_face_catalogue(public)
    bounds.maximum = 2
    values = {"p": 10}
    assert MouthController(None).apply(values, public, 0, .1) == {"p": 2}
    assert MouthController(None).apply(values, prepared, 0, .1) == {"p": 1}
    bounds.default = 3
    with pytest.raises(FaceMotionError):
        MouthController(None).apply(values, public, 0, .1)
    source.clear()
    source["other"] = ParameterRange(-10, 10, 0)
    assert MouthController(None).apply(values, prepared, 0, .1) == {"p": 1}
    with pytest.raises(FaceMotionError):
        MouthController(None).apply(values, public, 0, .1)


def test_prepared_state_and_returned_bounds_are_immutable_and_registry_does_not_leak():
    values, catalogue = frame()
    prepared = prepare_face_catalogue(catalogue)
    with pytest.raises(AttributeError):
        object.__setattr__(prepared, "bounds", {})
    result, bounds = face_motion._frame(values, prepared)
    assert list(result) == list(catalogue) == list(bounds)
    with pytest.raises(TypeError):
        bounds["other"] = bounds["ParamAngleX"]
    with pytest.raises(AttributeError):
        object.__setattr__(bounds["ParamAngleX"], "maximum", float("nan"))
    reference = weakref.ref(prepared)
    before = len(face_motion._prepared_catalogues)
    del prepared
    gc.collect()
    assert reference() is None
    assert len(face_motion._prepared_catalogues) <= before - 1


@pytest.mark.parametrize("subclass", [False, True])
def test_forged_prepared_token_cannot_bypass_catalogue_admission(subclass):
    values, _ = frame()
    token_type = face_motion._PreparedCatalogue
    if subclass:
        class Token(token_type):
            pass
        token_type = Token
    token = token_type()
    controller = BlinkController(("ParamEyeLOpen",), random_source=lambda: 0)
    with pytest.raises(FaceMotionError):
        controller.apply(values, token, .1)
    assert controller.elapsed == 0 and controller.state is BlinkState.FIRST


@pytest.mark.parametrize("component", ["blink", "breath", "mouth"])
@pytest.mark.parametrize("problem", ["incomplete", "unknown", "nonfinite", "boolean"])
def test_prepared_invalid_frames_do_not_advance_face_state(component, problem):
    values, catalogue = frame()
    prepared = prepare_face_catalogue(catalogue)
    if problem == "incomplete":
        values.pop("ParamAngleX")
    elif problem == "unknown":
        values["unknown"] = 0
    else:
        values["ParamAngleX"] = float("nan") if problem == "nonfinite" else True
    calls = []
    controllers = {"blink": BlinkController(("ParamEyeLOpen",), random_source=lambda: calls.append(1) or 0),
        "breath": BreathController(), "mouth": MouthController()}
    controller = controllers[component]
    with pytest.raises(FaceMotionError):
        if component == "mouth":
            controller.apply(values, prepared, 1, .1)
        else:
            controller.apply(values, prepared, .1)
    assert not calls
    assert (controller.smoothed if component == "mouth" else controller.elapsed) == 0


@pytest.mark.parametrize("problem", ["too_many", "duplicate"])
def test_preparation_bounds_actual_mapping_items_before_trusting_state(problem, monkeypatch):
    monkeypatch.setattr(face_motion, "MAX_PARAMETERS", 3)
    class Dishonest(dict):
        def items(self):
            if problem == "too_many":
                return ((str(index), ParameterRange(-1, 1, 0)) for index in range(5))
            return (("p", ParameterRange(-1, 1, 0)), ("p", ParameterRange(-1, 1, 0)))
    before = len(face_motion._prepared_catalogues)
    with pytest.raises(FaceMotionError):
        prepare_face_catalogue(Dishonest())
    assert len(face_motion._prepared_catalogues) == before
