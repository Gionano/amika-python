"""Reference effect routing, explicit part routing, and V2 loop regressions."""

from dataclasses import replace
from types import MappingProxyType

import pytest

from amika.avatar.native_motion import (
    MotionTracks, MotionValidationError, ParameterRange, UnsupportedMotionError, parse_motion,
)


PARAMETERS = {"Eye": ParameterRange(0, 1, 1), "Mouth": ParameterRange(0, 1, 0),
              "Angle": ParameterRange(-30, 30, 0), "Shared": ParameterRange(-1, 2, 0)}


def curve(target, name, value, *, end=None, duration=1, kind=0):
    return {"Target": target, "Id": name,
            "Segments": [0, value, kind, duration, value if end is None else end]}


def document(*curves, fade_in=0, fade_out=0, duration=1, fps=2):
    return {"Version": 3, "FadeInTime": fade_in, "FadeOutTime": fade_out,
            "Meta": {"Duration": duration, "Fps": fps, "Loop": False,
                     "CurveCount": len(curves), "TotalSegmentCount": len(curves),
                     "TotalPointCount": len(curves) * 2}, "Curves": list(curves)}


def test_effects_transform_explicit_curve_targets_before_curve_fade_and_core_clamp():
    data = document(curve("Model", "EyeBlink", .5), curve("Model", "LipSync", .3),
                    curve("Parameter", "Eye", .8), curve("Parameter", "Mouth", .8),
                    fade_in=1)
    settings = {"eye_blink_ids": ("Eye",), "lip_sync_ids": ("Mouth",)}
    tracks = MotionTracks(PARAMETERS, **settings)
    tracks.start_action(parse_motion(data, PARAMETERS, **settings), 0)
    result = tracks.compose({"Eye": 1, "Mouth": 0}, .5)
    assert result.values["Eye"] == pytest.approx(.7)
    # 0 -> (.8 + .3) at .5 = .55; clamping before blending would give .5.
    assert result.values["Mouth"] == pytest.approx(.55)


def test_effect_only_targets_use_global_fade_and_set_not_multiply_or_add():
    data = document(curve("Model", "EyeBlink", .25), curve("Model", "LipSync", .4),
                    fade_in=1)
    settings = {"eye_blink_ids": ("Eye",), "lip_sync_ids": ("Mouth",)}
    tracks = MotionTracks(PARAMETERS, **settings)
    tracks.start_action(parse_motion(data, PARAMETERS, **settings), 0)
    result = tracks.compose({"Eye": .8, "Mouth": .2}, .5)
    assert result.values["Eye"] == pytest.approx(.525)
    assert result.values["Mouth"] == pytest.approx(.3)


def test_shared_effect_id_is_transformed_once_when_it_has_an_explicit_curve():
    settings = {"eye_blink_ids": ("Shared",), "lip_sync_ids": ("Shared",)}
    data = document(curve("Model", "EyeBlink", .5), curve("Model", "LipSync", .2),
                    curve("Parameter", "Shared", .8))
    tracks = MotionTracks(PARAMETERS, **settings)
    tracks.start_action(parse_motion(data, PARAMETERS, **settings), 0)
    assert tracks.compose({}, .5).values["Shared"] == pytest.approx(.6)


def test_model_opacity_ignores_fade_and_action_cancel_restores_idle_channel():
    idle = document(curve("Model", "Opacity", .7), duration=2)
    idle["Curves"][0]["Segments"][-2] = 2
    tracks = MotionTracks(PARAMETERS)
    owner = tracks.start_idle(parse_motion(idle, PARAMETERS), 0)
    token = tracks.start_action(parse_motion(document(curve("Model", "Opacity", .2),
                                                      fade_in=1), PARAMETERS), 0)
    result = tracks.compose({}, 0)
    assert result.idle_model_opacity == .7
    assert result.model_opacity == .2
    assert tracks.cancel(token, .5, fade_out=0)
    result = tracks.compose({}, .5)
    assert result.idle_token == owner
    assert result.model_opacity == .7


def test_part_opacity_defaults_to_reference_parameter_routing_after_parameter_curves():
    data = document(curve("Parameter", "Shared", .8), curve("PartOpacity", "Shared", .25),
                    fade_in=1)
    settings = {"parts": ("Shared",)}
    tracks = MotionTracks(PARAMETERS, **settings)
    tracks.start_action(parse_motion(data, PARAMETERS, **settings), 0)
    result = tracks.compose({}, 0, base_part_opacities={"Shared": .9})
    assert result.values["Shared"] == .25  # Reference PartOpacity also ignores fade.
    assert result.part_opacities["Shared"] == .9


def test_actual_part_routing_requires_explicit_selection_and_actual_part_catalogue():
    data = document(curve("PartOpacity", "Hair", .25), fade_in=1)
    with pytest.raises(UnsupportedMotionError, match="PartOpacity"):
        parse_motion(data, PARAMETERS, parts=("Hair",))
    settings = {"parts": ("Hair",), "part_opacity_behavior": "parts"}
    tracks = MotionTracks(PARAMETERS, **settings)
    token = tracks.start_action(parse_motion(data, PARAMETERS, **settings), 0)
    result = tracks.compose({}, 0, base_part_opacities={"Hair": .9})
    assert result.values == {name: bounds.default for name, bounds in PARAMETERS.items()}
    assert result.part_opacities["Hair"] == .25
    assert tracks.cancel(token, .5, fade_out=0)
    assert tracks.compose({}, .5, base_part_opacities={"Hair": .9}).part_opacities["Hair"] == .9


def test_action_part_channel_never_enters_saved_idle_snapshot():
    settings = {"parts": ("Hair",), "part_opacity_behavior": "parts"}
    tracks = MotionTracks(PARAMETERS, **settings)
    tracks.start_idle(parse_motion(document(curve("PartOpacity", "Hair", .8)),
                                   PARAMETERS, **settings), 0)
    tracks.start_action(parse_motion(document(curve("PartOpacity", "Hair", .2)),
                                     PARAMETERS, **settings), 0)
    result = tracks.compose({}, .5)
    assert result.idle_part_opacities["Hair"] == .8
    assert result.part_opacities["Hair"] == .2
    with pytest.raises(TypeError):
        result.part_opacities["Hair"] = 1
    with pytest.raises(TypeError):
        result.idle_part_opacities["Hair"] = 1


@pytest.mark.parametrize("kind, expected", [(0, 5), (1, 5), (2, 10), (3, 0)])
def test_v2_corrects_final_to_first_point_using_last_segment_kind(kind, expected):
    authored = curve("Parameter", "Angle", 0, end=10, kind=kind)
    if kind == 1:
        authored["Segments"] = [0, 0, 1, .3, 1, .7, 9, 1, 10]
    data = document(authored)
    if kind == 1:
        data["Meta"]["TotalPointCount"] = 4
    motion = parse_motion(data, PARAMETERS)
    assert motion.sample(1.25, loop=True, loop_behavior="v2")["Angle"] == expected
    assert motion.sample(1.5, loop=True, loop_behavior="v2")["Angle"] == 10
    assert motion.sample(1.75, loop=True, loop_behavior="v2")["Angle"] == pytest.approx(
        motion.sample(.25)["Angle"])


def test_v2_loop_phase_is_preserved_across_late_updates_instead_of_reset_to_now():
    motion = parse_motion(document(curve("Parameter", "Angle", 0, end=10)), PARAMETERS)
    tracks = MotionTracks(PARAMETERS, loop_behavior="v2", loop_fade_in=False)
    tracks.start_idle(motion, 0)
    assert tracks.compose({}, 1.25).values["Angle"] == 5
    assert tracks.compose({}, 6.25).values["Angle"] == pytest.approx(2.5)


def test_v2_loop_fade_restarts_after_wrap_and_can_be_explicitly_disabled():
    motion = parse_motion(document(curve("Parameter", "Angle", 10), fade_in=1), PARAMETERS)
    tracks = MotionTracks(PARAMETERS, loop_behavior="v2")
    tracks.start_idle(motion, 0)
    assert tracks.compose({}, .5).values["Angle"] == pytest.approx(5)
    assert tracks.compose({}, 2).values["Angle"] == 10
    assert tracks.compose({}, 2).values["Angle"] == pytest.approx(5)
    tracks = MotionTracks(PARAMETERS, loop_behavior="v2", loop_fade_in=False)
    tracks.start_idle(motion, 0)
    assert tracks.compose({}, 2).values["Angle"] == 10


@pytest.mark.parametrize("fps", [1e-300, 5e-324])
def test_unbounded_source_frame_interval_cannot_enter_v2_evaluation(fps):
    with pytest.raises(MotionValidationError, match="frame duration"):
        parse_motion(document(curve("Parameter", "Angle", 1), fps=fps), PARAMETERS)


@pytest.mark.parametrize("configuration", [
    {"parts": ("A", "A")}, {"eye_blink_ids": ("Absent",)},
    {"lip_sync_ids": ("Mouth", "Mouth")}, {"parts": ("Hair",) * 16385},
    {"eye_blink_ids": ("Eye",) * 65}, {"part_opacity_behavior": "automatic"},
])
def test_invalid_channel_catalogues_reject_before_motion_admission(configuration):
    with pytest.raises(MotionValidationError):
        parse_motion(document(curve("Parameter", "Angle", 1)), PARAMETERS, **configuration)


def test_channel_catalogues_are_copied_and_configuration_mismatch_cannot_start():
    parts = {"Hair": .9}
    eyes = ["Eye"]
    data = document(curve("Model", "EyeBlink", .5), curve("PartOpacity", "Hair", .2))
    motion = parse_motion(data, PARAMETERS, parts=parts, eye_blink_ids=eyes,
                          part_opacity_behavior="parts")
    parts["Other"] = 1
    eyes.append("Mouth")
    assert motion.parts == ("Hair",)
    assert motion.eye_blink_ids == ("Eye",)
    with pytest.raises(MotionValidationError, match="configuration"):
        MotionTracks(PARAMETERS, parts=("Hair",)).start_action(motion, 0)


def test_motion_group_order_is_admitted_instead_of_silently_reordering():
    data = document(curve("Parameter", "Angle", 1), curve("Model", "Opacity", .5))
    with pytest.raises(MotionValidationError, match="ordered"):
        parse_motion(data, PARAMETERS)


def test_public_motion_replacement_cannot_bypass_channel_admission():
    motion = parse_motion(document(curve("Parameter", "Angle", 1)), PARAMETERS)
    with pytest.raises(UnsupportedMotionError, match="Model"):
        replace(motion, curves=(replace(motion.curves[0], target="Model"),))
    with pytest.raises(MotionValidationError):
        replace(motion, eye_blink_ids=("Absent",))


@pytest.mark.parametrize("effect, option, name", [
    ("EyeBlink", "eye_blink_ids", "Eye"), ("LipSync", "lip_sync_ids", "Mouth"),
])
def test_effect_only_motion_cannot_bypass_the_current_core_ranges(effect, option, name):
    foreign = dict(PARAMETERS)
    foreign[name] = ParameterRange(0, 100, PARAMETERS[name].default)
    settings = {option: (name,)}
    motion = parse_motion(document(curve("Model", effect, 50)), foreign, **settings)
    tracks = MotionTracks(PARAMETERS, **settings)
    with pytest.raises(MotionValidationError, match="ranges do not match"):
        tracks.start_action(motion, 1)
    assert tracks.compose({}, 0).action_token is None


@pytest.mark.parametrize("saved", [
    {"base_part_opacities": {"Absent": 1}}, {"base_part_opacities": {"Hair": float("nan")}},
    {"base_part_opacities": []}, {"base_model_opacity": float("inf")},
])
def test_invalid_saved_channels_preserve_clock_and_motion_ownership(saved):
    tracks = MotionTracks(PARAMETERS, parts=("Hair",))
    token = tracks.start_action(parse_motion(document(curve("Parameter", "Angle", 1)),
                                             PARAMETERS, parts=("Hair",)), 0)
    with pytest.raises(MotionValidationError):
        tracks.compose({}, .9, **saved)
    assert tracks.compose({}, .5).action_token == token


def test_frame_model_and_part_values_are_copied_clamped_and_action_free():
    tracks = MotionTracks(PARAMETERS, parts=("Hair",))
    saved = {"Hair": 2}
    frame = tracks.compose({}, 0, base_part_opacities=saved, base_model_opacity=-1)
    saved["Hair"] = 0
    assert isinstance(frame.part_opacities, MappingProxyType)
    assert frame.part_opacities == frame.idle_part_opacities == {"Hair": 1}
    assert frame.model_opacity == frame.idle_model_opacity == 0
