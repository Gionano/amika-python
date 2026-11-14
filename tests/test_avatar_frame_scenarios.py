"""Deterministic report admission without native model or window creation."""

from copy import deepcopy
from dataclasses import FrozenInstanceError
from types import MappingProxyType
import math

import pytest

from amika.avatar.frame_scenarios import (
    FRAME_HZ, FRAME_STEPS, MAX_MISMATCHES, PAUSE_MS, SAMPLE_RATE, VOICE_FRAMES,
    FrameStep, compare_frame_reports,
)


def report():
    frames = []
    for index, step in enumerate(FRAME_STEPS):
        half = step.label == "half"
        frames.append({"label": step.label, "tick": step.tick, "generation": index + 1,
            "logical_size": [521, 713] if half else [420, 620],
            "speech_time": index / 60, "voice_position": min(index / 60, 1),
            "speaking": 5 <= index < 10, "parameter_sha256": "1" * 64,
            "part_sha256": "2" * 64, "drawable_sha256": "3" * 64,
            "projection": [1., 0., 0., 0., 0., 1., 0., 0., 0., 0., 1., 0., 0., 0., 0., 1.],
            "comic": {"symbol": None, "alpha": 0., "x": 210., "y": 50., "size": 0.},
            "rgba_sha256": "4" * 64, "eager_rgba_sha256": "4" * 64,
            "evaluation_unchanged": True, "capture_generation_unchanged": True,
            "framing": {"preset": "with-wings", "show_wings": True,
                "body_mode": "half" if half else "full", "has_body_rig": True,
                "wing_parameter_available": True, "hidden_part_count": 3 if half else 0,
                "rest_bounds": {"minX": -1., "maxX": 1., "minY": -2., "maxY": 2.},
                "fit_bounds": {"minX": -1.1, "maxX": 1.1, "minY": -2.1, "maxY": 2.1},
                "canvas_aspect": (521 / 713) if half else 420 / 620,
                "padding": .04, "scale_x": .6, "scale_y": .4,
                "translate_x": 0., "translate_y": .1}})
    return {"valid": True, "seed": 721, "model_sha256": "a" * 64,
        "core_sha256": "b" * 64, "bank_digest": "c" * 64,
        "logical_size": [420, 620], "frames": frames}


def test_scenario_has_fixed_playback_positions_and_immutable_steps():
    assert FRAME_HZ == 60
    assert (SAMPLE_RATE, VOICE_FRAMES, PAUSE_MS) == (16000, 16000, 200)
    assert [(s.tick, s.label, s.operation, s.frames) for s in FRAME_STEPS] == [
        (0, "neutral", "none", 0), (12, "expression", "expression", 0),
        (30, "expression-ready", "none", 0), (31, "pending", "begin", 0),
        (42, "leading", "position", 1600), (60, "voice", "position", 7200),
        (168, "stalled", "none", 0), (180, "resumed", "position", 12800),
        (192, "final-pause", "position", 19200), (204, "undrained", "position", 22400),
        (216, "drained", "drain", 22400), (252, "after-drain", "none", 0),
        (270, "cancel-pending", "begin", 0), (282, "cancel-voice", "position", 7200),
        (288, "muted", "cancel", 0), (318, "after-mute", "none", 0),
        (330, "half", "half", 0), (348, "full", "full", 0)]
    assert FrameStep(1, "test", "none").frames == 0
    with pytest.raises(FrozenInstanceError):
        FRAME_STEPS[0].tick = 2


def test_complete_independent_reports_match_without_mutation():
    left, right = report(), report()
    initial = deepcopy(left)
    assert compare_frame_reports(left, right) == {
        "valid": True, "matched_frames": 18, "mismatches": []}
    assert left == initial


def test_bounded_optional_fields_are_ignored_for_deterministic_comparison():
    left, right = report(), report()
    left["duration_seconds"], right["duration_seconds"] = 1.2, 5.6
    left["frames"][0]["timing"] = {"milliseconds": [1, 2, 3]}
    right["frames"][0]["timing"] = None
    assert compare_frame_reports(left, right)["valid"]


@pytest.mark.parametrize("field,value", [
    ("seed", 29), ("model_sha256", "e" * 64), ("core_sha256", "f" * 64),
    ("bank_digest", "d" * 64), ("logical_size", [521, 713])])
def test_metadata_difference_keeps_independently_matching_frame_count(field, value):
    left, right = report(), report()
    right[field] = value
    result = compare_frame_reports(left, right)
    assert result == {"valid": False, "matched_frames": 18,
        "mismatches": [{"field": field, "reason": "different"}]}


@pytest.mark.parametrize("field,value", [
    ("valid", False), ("valid", 1), ("seed", True), ("seed", -1),
    ("seed", 2**32), ("seed", 1.), ("model_sha256", "A" * 64),
    ("core_sha256", "a" * 63), ("bank_digest", "../private/location"),
    ("logical_size", [True, 620]), ("logical_size", [420, 0]),
    ("logical_size", [8193, 620]), ("logical_size", [420., 620])])
def test_malformed_metadata_rejects_even_when_both_reports_are_equal(field, value):
    left = report()
    left[field] = value
    result = compare_frame_reports(left, deepcopy(left))
    assert not result["valid"]
    assert result["matched_frames"] == 18
    assert {"field": f"left.{field}", "reason": "invalid"} in result["mismatches"]


@pytest.mark.parametrize("field", ["valid", "seed", "model_sha256", "core_sha256",
    "bank_digest", "logical_size", "frames"])
def test_required_metadata_cannot_be_omitted(field):
    left = report()
    del left[field]
    result = compare_frame_reports(left, report())
    assert not result["valid"]
    assert {"field": f"left.{field}", "reason": "missing"} in result["mismatches"]


@pytest.mark.parametrize("field,value", [
    ("parameter_sha256", "5" * 64), ("part_sha256", "6" * 64),
    ("drawable_sha256", "7" * 64), ("speech_time", .25),
    ("voice_position", .3), ("speaking", True), ("generation", 30)])
def test_deterministic_frame_difference_is_reported_with_bounded_path(field, value):
    left, right = report(), report()
    right["frames"][-1][field] = value
    result = compare_frame_reports(left, right)
    assert result == {"valid": False, "matched_frames": 17,
        "mismatches": [{"field": f"frames[17].{field}", "reason": "different"}]}


def test_pixel_projection_comic_and_framing_differences_are_compared():
    left, right = report(), report()
    frame = right["frames"][5]
    frame["projection"][12] = .25
    frame["rgba_sha256"] = frame["eager_rgba_sha256"] = "8" * 64
    frame["comic"].update(symbol="happy", alpha=.8, x=211, y=51, size=30)
    frame["framing"]["fit_bounds"]["maxY"] = 2.3
    frame["framing"]["translate_y"] = .2
    result = compare_frame_reports(left, right)
    assert not result["valid"] and result["matched_frames"] == 17
    paths = {item["field"] for item in result["mismatches"]}
    assert paths == {f"frames[5].{field}" for field in (
        "projection", "rgba_sha256", "eager_rgba_sha256", "comic.symbol", "comic.alpha",
        "comic.x", "comic.y", "comic.size", "framing.fit_bounds.maxY", "framing.translate_y")}


def test_incomplete_extra_and_reordered_frame_lists_never_pass():
    left = report()
    left["frames"].pop()
    result = compare_frame_reports(left, report())
    assert not result["valid"] and result["matched_frames"] == 17
    assert {"field": "left.frames", "reason": "wrong_count"} in result["mismatches"]
    extra = report()
    extra["frames"].append(deepcopy(extra["frames"][-1]))
    assert not compare_frame_reports(extra, extra)["valid"]
    reordered = report()
    reordered["frames"][5], reordered["frames"][6] = reordered["frames"][6], reordered["frames"][5]
    result = compare_frame_reports(reordered, report())
    assert not result["valid"] and result["matched_frames"] == 16


@pytest.mark.parametrize("field", ["label", "tick", "generation", "logical_size",
    "speech_time", "voice_position", "speaking", "parameter_sha256", "part_sha256",
    "drawable_sha256", "projection", "comic", "rgba_sha256", "eager_rgba_sha256",
    "evaluation_unchanged", "capture_generation_unchanged", "framing"])
def test_every_required_frame_field_is_admitted(field):
    left = report()
    del left["frames"][0][field]
    result = compare_frame_reports(left, report())
    assert not result["valid"] and result["matched_frames"] == 17
    assert {"field": f"left.frames[0].{field}", "reason": "missing"} in result["mismatches"]


@pytest.mark.parametrize("field,value", [
    ("tick", False), ("tick", .0), ("label", "private/model/path"),
    ("generation", True), ("generation", 0), ("speech_time", True),
    ("speech_time", -1), ("voice_position", False), ("voice_position", -1),
    ("speaking", 1), ("logical_size", [420, 620, 1]),
    ("logical_size", [521, 713]), ("projection", [1] * 15),
    ("projection", [True] * 16), ("parameter_sha256", "G" * 64),
    ("evaluation_unchanged", False), ("evaluation_unchanged", 1),
    ("capture_generation_unchanged", False), ("capture_generation_unchanged", 1)])
def test_identical_malformed_frames_are_not_matching_witnesses(field, value):
    left = report()
    left["frames"][0][field] = value
    result = compare_frame_reports(left, deepcopy(left))
    assert not result["valid"] and result["matched_frames"] == 17


def test_generations_must_increase_and_half_frame_must_use_resized_dimensions():
    left = report()
    left["frames"][5]["generation"] = left["frames"][4]["generation"]
    left["frames"][16]["logical_size"] = [420, 620]
    result = compare_frame_reports(left, left)
    assert not result["valid"] and result["matched_frames"] == 16
    assert {"field": "left.frames[5].generation", "reason": "out_of_order"} in result["mismatches"]
    assert {"field": "left.frames[16].logical_size", "reason": "unexpected_size"} in result["mismatches"]


def test_capture_hashes_must_agree_even_between_identical_reports():
    left = report()
    left["frames"][4]["eager_rgba_sha256"] = "9" * 64
    result = compare_frame_reports(left, left)
    assert not result["valid"] and result["matched_frames"] == 17
    assert {"field": "left.frames[4].eager_rgba_sha256", "reason": "capture_mismatch"} in result["mismatches"]


def test_generation_failure_does_not_lower_last_admitted_watermark():
    left = report()
    left["frames"][5]["generation"] = 100
    result = compare_frame_reports(left, left)
    assert not result["valid"] and result["matched_frames"] == 6
    for index in range(6, 18):
        assert {"field": f"left.frames[{index}].generation", "reason": "out_of_order"} in result["mismatches"]


@pytest.mark.parametrize("field,value", [
    ("symbol", "../private"), ("symbol", "x" * 65), ("alpha", True),
    ("alpha", -.1), ("alpha", 1.1), ("x", True), ("y", "10"), ("size", -1)])
def test_comic_admission_has_safe_symbols_and_finite_geometry(field, value):
    left = report()
    left["frames"][0]["comic"][field] = value
    assert not compare_frame_reports(left, left)["valid"]


@pytest.mark.parametrize("field", ["symbol", "alpha", "x", "y", "size"])
def test_comic_fields_are_required(field):
    left = report()
    del left["frames"][0]["comic"][field]
    result = compare_frame_reports(left, left)
    assert {"field": f"left.frames[0].comic.{field}", "reason": "missing"} in result["mismatches"]


@pytest.mark.parametrize("field", ["preset", "show_wings", "body_mode", "has_body_rig",
    "wing_parameter_available", "hidden_part_count", "rest_bounds", "fit_bounds",
    "canvas_aspect", "padding", "scale_x", "scale_y", "translate_x", "translate_y"])
def test_current_native_framing_report_fields_are_required(field):
    left = report()
    del left["frames"][0]["framing"][field]
    result = compare_frame_reports(left, left)
    assert {"field": f"left.frames[0].framing.{field}", "reason": "missing"} in result["mismatches"]


@pytest.mark.parametrize("field,value", [
    ("preset", "secret/path"), ("preset", "without-wings"), ("body_mode", "head"),
    ("show_wings", 1), ("has_body_rig", 1), ("wing_parameter_available", 0),
    ("hidden_part_count", True), ("hidden_part_count", -1), ("hidden_part_count", 16385),
    ("canvas_aspect", 0), ("padding", .5), ("scale_x", 0), ("scale_y", -1),
    ("translate_x", True), ("translate_y", "0")])
def test_malformed_framing_cannot_be_admitted(field, value):
    left = report()
    left["frames"][0]["framing"][field] = value
    assert not compare_frame_reports(left, left)["valid"]


@pytest.mark.parametrize("name", ["rest_bounds", "fit_bounds"])
def test_bounds_require_both_finite_positive_extents_and_all_axes(name):
    left = report()
    bounds = left["frames"][0]["framing"][name]
    bounds["maxX"] = bounds["minX"]
    result = compare_frame_reports(left, left)
    assert {"field": f"left.frames[0].framing.{name}", "reason": "degenerate"} in result["mismatches"]
    del left["frames"][0]["framing"][name]["minY"]
    result = compare_frame_reports(left, left)
    assert {"field": f"left.frames[0].framing.{name}.minY", "reason": "missing"} in result["mismatches"]


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf, 10**10000],
    ids=["nan", "infinity", "negative_infinity", "huge_integer"])
def test_nonfinite_or_huge_numbers_reject_without_conversion_error(value):
    left = report()
    left["frames"][0]["speech_time"] = value
    result = compare_frame_reports(left, report())
    assert result == {"valid": False, "matched_frames": 0,
        "mismatches": [{"field": "left", "reason": "invalid_json"}]}


def test_custom_containers_and_equality_hooks_are_never_invoked():
    class Dangerous:
        __hash__ = object.__hash__

        def __eq__(self, other):
            raise AssertionError("Do not compare supplied objects.")

    class Dictionary(dict):
        def values(self):
            raise AssertionError("Do not traverse custom mappings.")

    for value in (MappingProxyType(report()), Dictionary(report()), Dangerous(), [], None):
        assert not compare_frame_reports(value, report())["valid"]
    left = report()
    left["extra"] = Dangerous()
    assert not compare_frame_reports(left, report())["valid"]
    left = report()
    left[Dangerous()] = "invalid key"
    assert not compare_frame_reports(left, report())["valid"]


def test_input_tree_is_bounded_before_traversal_or_comparison():
    reports = []
    too_many_frames = report()
    too_many_frames["frames"] = [{}] * 65
    reports.append(too_many_frames)
    too_many_keys = report()
    too_many_keys.update({f"extra_{index}": 0 for index in range(64)})
    reports.append(too_many_keys)
    too_long_string = report()
    too_long_string["extra"] = "x" * 4097
    reports.append(too_long_string)
    too_long_key = report()
    too_long_key["x" * 129] = 0
    reports.append(too_long_key)
    too_deep = report()
    value = 0
    for _ in range(9):
        value = [value]
    too_deep["extra"] = value
    reports.append(too_deep)
    too_many_nodes = report()
    too_many_nodes["extra_a"] = [[0] * 64 for _ in range(64)]
    too_many_nodes["extra_b"] = [[0] * 64 for _ in range(64)]
    reports.append(too_many_nodes)
    for left in reports:
        result = compare_frame_reports(left, report())
        assert result == {"valid": False, "matched_frames": 0,
            "mismatches": [{"field": "left", "reason": "invalid_json"}]}


def test_mismatch_output_is_bounded_and_never_echoes_values_or_supplied_keys():
    left, right = report(), report()
    secret = "C:/private/customer/location"
    for frame in right["frames"]:
        frame["label"] = secret
        frame["tick"] = True
        frame["generation"] = 0
    result = compare_frame_reports(left, right)
    assert not result["valid"] and result["matched_frames"] == 0
    assert len(result["mismatches"]) == MAX_MISMATCHES == 32
    assert secret not in str(result)
    assert all(set(item) == {"field", "reason"} for item in result["mismatches"])
    assert all(len(item["field"]) < 100 for item in result["mismatches"])
