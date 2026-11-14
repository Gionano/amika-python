"""Catalogue fallback, pre-physics offset and unrigged framing regressions."""

from copy import deepcopy
import math

import pytest

from amika.avatar.authored_parameters import (
    AuthoredParameterError, apply_motion_offsets, body_lean_margin, body_lean_transform,
    resolve_model_capabilities, resolve_motion_parameters,
)
from amika.avatar.native_motion import MotionValidationError, ParameterRange


def catalogue():
    return {
        "ParamAngleX": ParameterRange(-30, 30, 0),
        "ParamAngleY": ParameterRange(-10, 20, 2),
        "ParamEyeBallX": ParameterRange(-1, 1, 0),
        "ParamBrowLAngle": ParameterRange(-2, 2, 0),
        "ParamBrowLY": ParameterRange(-1, 1, 0),
        "ParamBrowRY": ParameterRange(-1, 1, 0),
        "ParamBodyAngleX": ParameterRange(-30, 30, 0),
        "ParamBodyX": ParameterRange(-6, 6, 0),
        "ParamEyeLOpen": ParameterRange(0, 1, 1),
        "Param41": ParameterRange(0, 1, 0),
    }


def defaults(parameters):
    return {name: bounds.default for name, bounds in parameters.items()}


def test_physics_exclusion_falls_through_body_and_brow_candidates():
    controls = resolve_motion_parameters(catalogue(), ("ParamBodyAngleX", "ParamBrowLAngle"))
    assert controls["bodyX"] == "ParamBodyX"
    assert controls["browL"] == "ParamBrowLY"
    assert controls["headZ"] is None
    assert controls["eyeY"] is None
    assert set(controls) == {"headX", "headY", "headZ", "eyeX", "eyeY", "browL",
                             "browR", "bodyX", "bodyY", "bodyZ"}
    with pytest.raises(TypeError):
        controls["headX"] = None


def test_all_physics_driven_fallbacks_remain_missing():
    controls = resolve_motion_parameters(catalogue(), ("ParamBodyAngleX", "ParamBodyX"))
    assert controls["bodyX"] is None
    assert controls["headX"] == "ParamAngleX"


def test_no_parameter_catalogue_produces_only_explicit_missing_controls():
    assert all(value is None for value in resolve_motion_parameters({}).values())
    assert resolve_model_capabilities({}) == {
        "hasBodyRig": False, "blinkIds": (), "wingParameterId": None}


def test_declared_blinks_are_filtered_deduplicated_and_keep_order():
    parameters = catalogue()
    parameters["otherEye"] = ParameterRange(0, 1, 1)
    capabilities = resolve_model_capabilities(parameters,
        blink_ids=("missing", "otherEye", "ParamEyeLOpen", "otherEye"),
        wing_expression_registered=True)
    assert capabilities["blinkIds"] == ("otherEye", "ParamEyeLOpen")
    assert capabilities["hasBodyRig"] is True
    assert capabilities["wingParameterId"] == "Param41"


def test_no_valid_declared_blinks_use_scanned_fallback_and_wing_requires_registration():
    assert resolve_model_capabilities(catalogue(), blink_ids=("missing",)) == {
        "hasBodyRig": True, "blinkIds": ("ParamEyeLOpen",), "wingParameterId": None}
    only_wing = {"Param41": ParameterRange(0, 1, 0)}
    assert resolve_model_capabilities(only_wing, wing_expression_registered=True)["hasBodyRig"] is False


def test_original_span_divisors_apply_gained_speech_and_idle_once():
    parameters = catalogue()
    values = defaults(parameters)
    values["ParamAngleX"] = 5
    result = apply_motion_offsets(values, parameters,
        {"headX": 3.5, "headY": -2, "eyeX": .3, "browL": .2, "bodyX": 3},
        {"headX": 2, "eyeX": .1, "browL": .1, "bodyX": .5},
        physics_outputs=("ParamBodyAngleX",))
    assert result["ParamAngleX"] == pytest.approx(10.5)
    assert result["ParamAngleY"] == pytest.approx(1)
    assert result["ParamEyeBallX"] == pytest.approx(.4)
    assert result["ParamBrowLAngle"] == pytest.approx(.6)
    assert result["ParamBodyX"] == pytest.approx(6)  # 7 is clipped to the scanned bound.
    assert result["ParamBodyAngleX"] == 0
    assert result["Param41"] == 0
    assert values == {**defaults(parameters), "ParamAngleX": 5}


def test_offsets_compose_on_each_fresh_frame_without_accumulating():
    parameters = catalogue()
    values = defaults(parameters)
    first = apply_motion_offsets(values, parameters, {"headX": 3.5})
    second = apply_motion_offsets(values, parameters, {"headX": 3.5})
    assert first == second
    first["ParamAngleX"] = 25
    assert second["ParamAngleX"] == 3.5
    assert values["ParamAngleX"] == 0


def test_pose_metadata_does_not_become_parameter_state():
    parameters = catalogue()
    result = apply_motion_offsets(defaults(parameters), parameters,
        {"headX": 1, "active": True, "cue": {"speechId": "private"}, "emotion": "netral"})
    assert result["ParamAngleX"] == 1
    assert set(result) == set(parameters)


@pytest.mark.parametrize("pose", [{"headX": float("nan")}, {"headX": float("inf")},
    {"headX": True}, {"bodyX": 10**1000}, {"eyeX": "0"}, []])
def test_invalid_pose_rejects_without_changing_caller(pose):
    parameters = catalogue()
    values = defaults(parameters)
    before = deepcopy(values)
    with pytest.raises(AuthoredParameterError):
        apply_motion_offsets(values, parameters, pose)
    assert values == before


@pytest.mark.parametrize("edit", ["missing", "unknown", "nonfinite"])
def test_invalid_complete_frames_reject(edit):
    parameters = catalogue()
    values = defaults(parameters)
    if edit == "missing":
        del values["ParamAngleX"]
    elif edit == "unknown":
        values["notCore"] = 0
    else:
        values["Param41"] = float("nan")
    with pytest.raises(AuthoredParameterError):
        apply_motion_offsets(values, parameters, {})


@pytest.mark.parametrize("edit", ["missing", "unknown", "duplicate", "mismatched", "nonhashable"])
def test_invalid_cached_motion_selection_rejects(edit):
    parameters = catalogue()
    controls = dict(resolve_motion_parameters(parameters))
    if edit == "missing":
        del controls["headX"]
    elif edit == "unknown":
        controls["headX"] = "notCore"
    elif edit == "duplicate":
        controls["headY"] = controls["headX"]
    elif edit == "mismatched":
        controls["headX"] = "Param41"
    else:
        controls["headX"] = []
    with pytest.raises(AuthoredParameterError):
        apply_motion_offsets(defaults(parameters), parameters, {}, parameters=controls)


@pytest.mark.parametrize("ids", ["ParamAngleX", [""], ["p"] * 8193])
def test_unbounded_or_malformed_discovery_collections_reject(ids):
    with pytest.raises((AuthoredParameterError, MotionValidationError)):
        resolve_motion_parameters(catalogue(), ids)


def test_zero_strength_unrigged_lean_is_identity():
    bounds = {"minX": -1, "maxX": 1, "minY": -2, "maxY": 2}
    assert body_lean_transform(bounds, {"bodyX": 1, "bodyY": 1, "bodyZ": 1}, 0) == (
        1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)


def test_unrigged_lean_uses_float32_local_rotation_and_low_pivot():
    bounds = {"minX": -1, "maxX": 1, "minY": -2, "maxY": 2}
    matrix = body_lean_transform(bounds, {"bodyX": 1, "bodyY": 1, "bodyZ": 1})
    assert isinstance(matrix, tuple) and len(matrix) == 16
    assert matrix[0] == 0.9996573328971863
    assert matrix[1] == 0.026176948100328445
    assert matrix[4] == -matrix[1]
    assert matrix[5] == matrix[0]
    pivot_x, pivot_y = 0, -1.52
    transformed = (matrix[0] * pivot_x + matrix[4] * pivot_y + matrix[12],
                   matrix[1] * pivot_x + matrix[5] * pivot_y + matrix[13])
    assert transformed == pytest.approx((.02, -1.504), abs=1e-7)
    assert matrix[2:4] == (0, 0) and matrix[14:] == (0, 1)


def test_unrigged_lean_clamps_pose_and_strength():
    bounds = {"minX": 4, "maxX": 6, "minY": 2, "maxY": 6}
    assert body_lean_transform(bounds, {"bodyX": 5, "bodyY": -5, "bodyZ": 5}, 5) == (
        body_lean_transform(bounds, {"bodyX": 1, "bodyY": -1, "bodyZ": 1}, 1))


def test_lean_margin_contains_each_extreme_pose_corner():
    bounds = {"minX": -1, "maxX": 1, "minY": -2, "maxY": 2}
    margin = body_lean_margin(bounds)
    assert margin["x"] > .11 and margin["y"] > .043
    for sign in (-1, 1):
        matrix = body_lean_transform(bounds, {"bodyX": sign, "bodyY": sign, "bodyZ": sign})
        for x in (-1, 1):
            for y in (-2, 2):
                out_x = matrix[0] * x + matrix[4] * y + matrix[12]
                out_y = matrix[1] * x + matrix[5] * y + matrix[13]
                assert abs(out_x - x) <= margin["x"]
                assert abs(out_y - y) <= margin["y"]
    with pytest.raises(TypeError):
        margin["x"] = 0


@pytest.mark.parametrize("bounds", [{}, [], {"minX": 1, "maxX": 1, "minY": 0, "maxY": 2},
    {"minX": 1, "maxX": 2, "minY": 2, "maxY": 0},
    {"minX": math.nan, "maxX": 2, "minY": 0, "maxY": 2}])
def test_invalid_lean_bounds_reject(bounds):
    with pytest.raises(AuthoredParameterError):
        body_lean_transform(bounds, {})
    with pytest.raises(AuthoredParameterError):
        body_lean_margin(bounds)
