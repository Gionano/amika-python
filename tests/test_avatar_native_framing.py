"""Reference native framing on deterministic copied drawable snapshots."""

from types import SimpleNamespace
import math

import pytest

from amika.avatar.authored_parameters import body_lean_transform
from amika.avatar.native_framing import (
    DEFAULT_BOUNDS, EMPTY_REST_BOUNDS, WITCH_HALF_BODY_PARTS, NativeFraming,
    NativeFramingError, multiply_matrices, visible_bounds,
)
from amika.avatar.native_motion import ParameterRange


def drawable(name="mesh", vertices=((-1., -2.), (3., 4.)), *, opacity=1., flags=1):
    return SimpleNamespace(id=name, vertices=vertices, opacity=opacity, dynamic_flags=flags)


def frame(*drawables, pose=None):
    return SimpleNamespace(drawables=drawables,
        authored_pose=None if pose is None else SimpleNamespace(render_body=pose))


def catalogue(*, rig=False, wing=False):
    result = {"ParamAngleX": ParameterRange(-30, 30, 0)}
    if rig:
        result["ParamBodyAngleX"] = ParameterRange(-30, 30, 0)
    if wing:
        result["Param41"] = ParameterRange(0, 1, 0)
    return result


def transform(matrix, point):
    x, y = point
    return matrix[0] * x + matrix[4] * y + matrix[12], matrix[1] * x + matrix[5] * y + matrix[13]


def test_visible_bounds_use_evaluated_visibility_threshold_and_first_extreme_identity():
    measured = visible_bounds(frame(drawable("first"), drawable("tie"),
        drawable("hidden", ((-100, -100), (100, 100)), flags=0),
        drawable("transparent", ((-200, -200), (200, 200)), opacity=.01)))
    assert {key: measured[key] for key in DEFAULT_BOUNDS} == {"minX": -1, "maxX": 3, "minY": -2, "maxY": 4}
    assert set(measured["extremes"].values()) == {"first"}
    with pytest.raises(TypeError):
        measured["extremes"]["minXMesh"] = "other"


def test_absent_or_degenerate_geometry_uses_explicit_reference_fallback():
    assert dict(visible_bounds(frame())["extremes"]) == {
        "minXMesh": "", "maxXMesh": "", "minYMesh": "", "maxYMesh": ""}
    assert all(visible_bounds(frame())[name] == value for name, value in DEFAULT_BOUNDS.items())
    assert visible_bounds(frame(drawable(vertices=((1, 2), (1, 2)))))["minX"] == DEFAULT_BOUNDS["minX"]
    chosen = {"minX": -4, "maxX": 2, "minY": -3, "maxY": 5}
    assert all(visible_bounds(frame(), fallback=chosen)[name] == value for name, value in chosen.items())


def test_rest_bounds_round_four_places_but_speech_bounds_retain_evaluated_precision():
    pose = frame(drawable(vertices=((-1.123456, -2.765432), (3.456789, 4.654321))))
    owner = NativeFraming(catalogue())
    rest = owner.capture_rest_bounds(pose)
    assert rest["minX"] == -1.1235
    assert rest["maxY"] == 4.6543
    assert owner.capture_speech_bounds(pose)["minX"] == -1.123456


def test_rest_bounds_match_reference_midpoint_rounding_away_from_zero():
    owner = NativeFraming(catalogue())
    rest = owner.capture_rest_bounds(frame(drawable(vertices=(
        (-.03125, -.09375), (.03125, .09375)))))
    assert {key: rest[key] for key in DEFAULT_BOUNDS} == {
        "minX": -.0313, "maxX": .0313, "minY": -.0938, "maxY": .0938}


def test_empty_rest_measurement_has_distinct_source_fallback_from_uncaptured_projection():
    owner = NativeFraming(catalogue())
    owner.matrix(frame(), 420, 620)
    assert owner.summary["rest_bounds"] == DEFAULT_BOUNDS
    captured = owner.capture_rest_bounds(frame())
    assert all(captured[name] == value for name, value in EMPTY_REST_BOUNDS.items())
    owner.matrix(frame(), 420, 620)
    assert owner.summary["rest_bounds"] == EMPTY_REST_BOUNDS


def test_empty_speech_frame_retains_previous_visible_bounds_for_comic_anchor():
    owner = NativeFraming(catalogue())
    measured = owner.capture_speech_bounds(frame(drawable()))
    assert owner.capture_speech_bounds(frame(drawable(opacity=0))) == measured
    assert owner.capture_speech_bounds(frame()) == measured


@pytest.mark.parametrize("mesh", [drawable(opacity=float("nan")), drawable(opacity=2),
    drawable(flags=True), drawable(flags=256), drawable(vertices=((0, 1, 2),)),
    drawable(vertices=((0, float("inf")),)), drawable(vertices="bad")])
def test_malformed_copy_cannot_become_rest_geometry(mesh):
    with pytest.raises(ValueError):
        visible_bounds(frame(mesh))


def test_aggregate_geometry_budget_rejects_before_inspecting_excess_vertices(monkeypatch):
    monkeypatch.setattr("amika.avatar.native_framing.MAX_VERTICES", 3)
    with pytest.raises(NativeFramingError, match="aggregate"):
        visible_bounds(frame(drawable(), drawable("second")))


def test_model_specific_half_body_requires_explicit_profile_and_existing_part_ids():
    parts = tuple(SimpleNamespace(id=name) for name in ("Part29", "Part74", "PartBody"))
    generic = NativeFraming(catalogue(), parts, body_mode="half")
    assert not generic.part_overrides
    witch = NativeFraming(catalogue(), parts, profile="witch", body_mode="half")
    assert witch.part_overrides == {"Part29": 0, "Part74": 0}
    witch.configure(body_mode="full")
    assert not witch.part_overrides


@pytest.mark.parametrize("expressions,wing,available", [((), True, False),
    (("other",), True, False), (("翅膀",), False, False), (("翅膀",), True, True)])
def test_wing_parameter_requires_exact_registered_expression_and_actual_catalogue(expressions, wing, available):
    owner = NativeFraming(catalogue(wing=wing), expression_names=expressions)
    assert bool(owner.parameter_overrides) is available
    owner.configure(show_wings=False)
    assert owner.parameter_overrides == ({"Param41": 1} if available else {})


def test_valid_wing_control_clamps_to_selected_model_parameter_range():
    owner = NativeFraming({"Param41": ParameterRange(0, .8, .4)},
        expression_names=("翅膀",), show_wings=False)
    assert owner.parameter_overrides == {"Param41": .8}


def test_witch_bank_face_expression_names_cannot_register_wing_control():
    names = ("bright-smile", "cheek-puff", "furrowed-brows", "heart-eyes",
        "hesitant-smile", "neutral", "sad-eyes", "shy-glance", "shy-pout",
        "side-smile", "small-frown", "small-gasp", "smiling-eyes", "soft-smile",
        "star-eyes", "tongue-tease", "wide-eyes", "wink")
    owner = NativeFraming(catalogue(wing=True), WITCH_HALF_BODY_PARTS,
        expression_names=names, profile="witch", show_wings=False, body_mode="half")
    assert owner.parameter_overrides == {}
    assert owner.part_overrides == {name: 0. for name in WITCH_HALF_BODY_PARTS}
    pose = frame(drawable())
    owner.capture_rest_bounds(pose)
    owner.matrix(pose, 420, 620)
    assert owner.report()["wing_parameter_available"] is False
    assert owner.report()["hidden_part_count"] == 3


@pytest.mark.parametrize("width,height", [(420, 620), (840, 1240), (1200, 400), (256, 768)])
def test_fit_keeps_aspect_and_reference_padding_for_all_viewport_shapes(width, height):
    owner = NativeFraming(catalogue(rig=True))
    pose = frame(drawable())
    owner.capture_rest_bounds(pose)
    matrix = owner.matrix(pose, width, height)
    assert matrix[0] * width == pytest.approx(matrix[5] * height, rel=1e-7)
    for vertex in pose.drawables[0].vertices:
        x, y = transform(matrix, vertex)
        assert abs(x) <= .92 and abs(y) <= .92
    assert owner.summary["rest_bounds"]["minX"] == -1
    assert owner.report()["canvas_aspect"] == width / height


def test_dpr_scaling_retains_identical_ndc_projection():
    owner = NativeFraming(catalogue(rig=True))
    pose = frame(drawable())
    owner.capture_rest_bounds(pose)
    assert owner.matrix(pose, 420, 620) == owner.matrix(pose, 1260, 1860)


def test_repaints_and_animated_frames_do_not_shift_captured_camera_bounds():
    owner = NativeFraming(catalogue(rig=True))
    rest = frame(drawable())
    owner.capture_rest_bounds(rest)
    first = owner.matrix(rest, 420, 620)
    animated = frame(drawable(vertices=((-10, -20), (30, 40))))
    assert owner.matrix(animated, 420, 620) == first
    assert owner.matrix(animated, 420, 620) == first
    assert owner.capture_rest_bounds(animated)["minX"] == -1
    owner.capture_rest_bounds(animated, replace=True)
    assert owner.matrix(animated, 420, 620) != first


def test_wing_and_body_presets_keep_independent_stable_rest_catalogues():
    owner = NativeFraming(catalogue(rig=True, wing=True), ("Part29",),
        profile="witch", expression_names=("翅膀",))
    wide = frame(drawable(vertices=((-2, -1), (2, 1))))
    narrow = frame(drawable(vertices=((-1, -1), (1, 1))))
    owner.capture_rest_bounds(wide)
    full_matrix = owner.matrix(wide, 420, 620)
    owner.configure(show_wings=False)
    owner.capture_rest_bounds(narrow)
    narrow_matrix = owner.matrix(narrow, 420, 620)
    assert narrow_matrix != full_matrix
    owner.configure(show_wings=True)
    assert owner.matrix(narrow, 420, 620) == full_matrix
    owner.configure(body_mode="half")
    owner.capture_rest_bounds(narrow)
    assert owner.matrix(narrow, 420, 620) != full_matrix
    owner.configure(body_mode="full")
    assert owner.matrix(narrow, 420, 620) == full_matrix


@pytest.mark.parametrize("selection", [{"show_wings": False}, {"body_mode": "half"}])
def test_repaint_after_preset_change_cannot_capture_previous_evaluated_geometry(selection):
    owner = NativeFraming(catalogue(rig=True, wing=True), ("Part29",),
        profile="witch", expression_names=("翅膀",))
    previous = frame(drawable(vertices=((-2, -1), (2, 1))))
    evaluated = frame(drawable(vertices=((-1, -.5), (1, .5))))
    owner.capture_rest_bounds(previous)
    owner.configure(**selection)
    owner.matrix(previous, 420, 620)
    captured = owner.capture_rest_bounds(evaluated)
    assert captured["minX"] == -1 and captured["maxY"] == .5
    owner.matrix(evaluated, 420, 620)
    assert owner.summary["rest_bounds"]["minX"] == -1


def test_projection_before_first_capture_uses_source_fallback_without_scanning_frame():
    owner = NativeFraming(catalogue(rig=True))
    owner.matrix(SimpleNamespace(drawables=object()), 420, 620)
    assert owner.summary["rest_bounds"] == DEFAULT_BOUNDS
    assert not owner._rest_bounds


def test_unrigged_body_lean_is_applied_before_projection_and_rigged_body_ignores_it():
    pose = frame(drawable(), pose={"bodyX": 1, "bodyY": -.5, "bodyZ": 1})
    unrigged = NativeFraming(catalogue())
    unrigged.capture_rest_bounds(pose)
    base = unrigged.matrix(pose, 420, 620, lean_strength=0)
    moving = unrigged.matrix(pose, 420, 620)
    lean = body_lean_transform(unrigged.summary["rest_bounds"], pose.authored_pose.render_body)
    assert moving == multiply_matrices(base, lean)
    assert moving[1] != 0 and moving[4] != 0
    rigged = NativeFraming(catalogue(rig=True))
    rigged.capture_rest_bounds(pose)
    assert rigged.matrix(pose, 420, 620) == rigged.matrix(pose, 420, 620, lean_strength=0)


def test_missing_margin_fields_are_zero_and_explicit_offsets_are_ndc_units():
    owner = NativeFraming(catalogue(rig=True), config={"motionMargin": {},
        "padding": 0, "offsetX": .2, "offsetY": -.1, "scaleMultiplier": 1})
    pose = frame(drawable(vertices=((-1, -1), (1, 1))))
    owner.capture_rest_bounds(pose)
    matrix = owner.matrix(pose, 400, 400)
    assert matrix[0] == matrix[5] == 1
    assert transform(matrix, (0, 0)) == pytest.approx((.2, -.1), abs=1e-7)


@pytest.mark.parametrize("options", [{"show_wings": 1}, {"body_mode": "quarter"},
    {"config": {"unknown": 1}}, {"config": {"padding": .5}},
    {"config": {"scaleMultiplier": 0}}, {"config": {"offsetX": math.nan}},
    {"config": {"motionMargin": {"left": -1}}}])
def test_invalid_controls_preserve_current_selection_and_rest_projection(options):
    owner = NativeFraming(catalogue(rig=True))
    pose = frame(drawable())
    owner.capture_rest_bounds(pose)
    original = owner.matrix(pose, 420, 620)
    with pytest.raises(ValueError):
        owner.configure(**options)
    assert owner.show_wings and owner.body_mode == "full"
    assert owner.matrix(pose, 420, 620) == original


@pytest.mark.parametrize("width,height", [(0, 100), (100, 8193), (True, 100), (1.5, 100)])
def test_invalid_framebuffer_cannot_capture_a_rest_pose(width, height):
    owner = NativeFraming(catalogue())
    with pytest.raises(NativeFramingError):
        owner.matrix(frame(drawable()), width, height)
    assert not owner._rest_bounds


def test_matrix_composition_preserves_column_major_rotation_translation_order():
    projection = (2, 0, 0, 0, 0, 3, 0, 0, 0, 0, 1, 0, 4, 5, 0, 1)
    local = (0, 1, 0, 0, -1, 0, 0, 0, 0, 0, 1, 0, 6, 7, 0, 1)
    composed = multiply_matrices(projection, local)
    assert transform(composed, (1, 2)) == (12, 29)


@pytest.mark.parametrize("matrix", [(1,) * 15, (float("inf"),) * 16, "bad"])
def test_invalid_projection_composition_rejects(matrix):
    with pytest.raises(NativeFramingError):
        multiply_matrices(matrix, (1,) * 16)
