from copy import deepcopy
from dataclasses import FrozenInstanceError, replace
import math
from types import SimpleNamespace

import pytest

from amika.avatar.native_motion import (
    MAX_ACTIVE_PER_TRACK, MAX_CURVES, MAX_POINTS, MAX_SECONDS, MAX_SEGMENTS,
    MotionCurve, MotionPoint, MotionSegment, MotionTracks, MotionValidationError,
    ParameterRange, UnsupportedMotionError, parse_motion,
)


CATALOGUE = {"Angle": ParameterRange(-30, 30, 0), "Nod": ParameterRange(0, 1, 0.5)}


def document(segments=None, *, duration=4, points=2, count=1, parameter="Angle",
             restricted=False, fade_in=0, fade_out=0):
    return {
        "Version": 3,
        "Meta": {"Duration": duration, "Fps": 30, "Loop": False,
                 "AreBeziersRestricted": restricted, "CurveCount": 1,
                 "TotalSegmentCount": count, "TotalPointCount": points,
                 "UserDataCount": 0, "TotalUserDataSize": 0},
        "FadeInTime": fade_in, "FadeOutTime": fade_out,
        "Curves": [{"Target": "Parameter", "Id": parameter,
                    "Segments": [0, 0, 0, 4, 8] if segments is None else segments}],
    }


def constant(value, *, duration=4, parameter="Angle", fade_in=0, fade_out=0):
    return parse_motion(document([0, value, 0, duration, value], duration=duration,
                                 parameter=parameter, fade_in=fade_in, fade_out=fade_out), CATALOGUE)


@pytest.mark.parametrize("override", [0, 1, "off", [], {}])
def test_invalid_per_motion_loop_fade_rejects_before_ownership_changes(override):
    tracks = MotionTracks(CATALOGUE)
    current = tracks.start_idle(constant(3), 0)
    with pytest.raises(MotionValidationError):
        tracks.start_idle(constant(6), .1, loop_fade_in=override)
    assert tracks.current_token("idle", 0) == current
    assert tracks._last_time == 0


def test_completion_query_counts_outgoing_fades_without_pruning_or_advancing():
    tracks = MotionTracks(CATALOGUE)
    token = tracks.start_action(constant(10), 0, loop=True)
    tracks.cancel(token, .1, fade_out=.4)
    entries = tuple(tracks._tracks["action"].entries)
    assert tracks.current_token("action", .1) is None
    assert not tracks.is_finished("action", .1)
    assert tracks.is_finished("action", .5)
    assert tuple(tracks._tracks["action"].entries) == entries
    assert tracks._last_time == .1


def test_linear_endpoints_and_hold_after_last_authored_point():
    motion = parse_motion(document([0, -8, 0, 2, 8]), CATALOGUE)
    assert [motion.sample(time)["Angle"] for time in (0, 0.5, 1, 2, 3, 400)] == [-8, -4, 0, 8, 8, 8]


def test_restricted_bezier_uses_normalized_time():
    motion = parse_motion(document([0, 0, 1, 0.1, 0, 0.3, 0, 1, 8],
                                   duration=1, points=4, restricted=True), CATALOGUE)
    assert motion.sample(0.25)["Angle"] == pytest.approx(0.125)
    assert motion.sample(0.5)["Angle"] == pytest.approx(1)
    assert motion.sample(1)["Angle"] == 8


def test_unrestricted_bezier_solves_control_time_instead_of_linear_time():
    data = document([0, 0, 1, 0.1, 0, 0.3, 0, 1, 8], duration=1, points=4)
    motion = parse_motion(data, CATALOGUE)
    # Independently calculated at u=1/2: x=.275 and y=8*u**3=1.
    assert motion.sample(0.275)["Angle"] == pytest.approx(1, abs=1e-10)
    assert motion.sample(0)["Angle"] == pytest.approx(0, abs=1e-10)
    data["Meta"]["AreBeziersRestricted"] = True
    assert parse_motion(data, CATALOGUE).sample(0.275)["Angle"] == pytest.approx(0.166375)


def test_crossed_bezier_handles_inside_endpoints_remain_admitted():
    motion = parse_motion(document([0, 0, 1, 0.8, 0, 0.2, 0, 1, 8],
                                   duration=1, points=4), CATALOGUE)
    assert motion.sample(0.5)["Angle"] == pytest.approx(1, abs=1e-10)


def test_step_types_use_next_segment_at_exact_boundaries():
    motion = parse_motion(document([0, 0, 2, 1, 4, 3, 2, 8, 0, 3, 12],
                                   duration=3, points=4, count=3), CATALOGUE)
    assert [motion.sample(time)["Angle"] for time in (0, 0.999, 1, 1.999, 2, 2.5, 3)] == [
        0, 0, 8, 8, 8, 10, 12,
    ]


def test_inverse_step_takes_endpoint_value_at_segment_start():
    motion = parse_motion(document([0.25, 2, 3, 1, 8], duration=1), CATALOGUE)
    assert motion.sample(0)["Angle"] == 2
    assert motion.sample(0.25)["Angle"] == 8
    assert motion.sample(0.5)["Angle"] == 8


def test_core_bounds_clamp_the_evaluated_curve_not_bezier_handles():
    motion = parse_motion(document([0, 0, 1, 0.3, 2, 0.6, 2, 1, 0],
                                   duration=1, points=4, parameter="Nod", restricted=True), CATALOGUE)
    # Raw y=.5 is 1.5; clamping each handle prematurely would instead yield .75.
    assert motion.sample(0.5)["Nod"] == 1


def test_admission_copies_structural_core_ranges_and_mutable_document():
    parameters = {"Angle": SimpleNamespace(index=3, minimum=-30, maximum=30, default=0)}
    data = document()
    motion = parse_motion(data, parameters)
    parameters["Angle"].maximum = 1
    data["Curves"][0]["Segments"][-1] = 100
    assert motion.sample(4)["Angle"] == 8
    with pytest.raises(TypeError):
        motion.parameters["Angle"] = ParameterRange(-1, 1, 0)
    with pytest.raises(TypeError):
        motion.sample(0)["Angle"] = 5
    with pytest.raises(FrozenInstanceError):
        motion.curves[0].segments[0].points[0].value = 10


@pytest.mark.parametrize("target", ["Model", "PartOpacity"])
def test_unsupported_curve_semantics_fail_before_start(target):
    data = document()
    data["Curves"][0]["Target"] = target
    data["Curves"][0]["Id"] = "Unsupported"
    with pytest.raises(UnsupportedMotionError, match=target):
        parse_motion(data, CATALOGUE)


def test_user_events_cannot_be_silently_dropped():
    data = document()
    data["Meta"].update(UserDataCount=1, TotalUserDataSize=4)
    data["UserData"] = [{"Time": 0.5, "Value": "test"}]
    motion = parse_motion(data, CATALOGUE)
    assert tuple((event.time, event.value) for event in motion.fired_events(0, .5)) == ((.5, "test"),)


def test_duplicate_and_unknown_core_parameter_curves_are_rejected():
    data = document(parameter="NotInCore")
    with pytest.raises(MotionValidationError, match="absent from Core"):
        parse_motion(data, CATALOGUE)
    data = document()
    data["Curves"].append(deepcopy(data["Curves"][0]))
    data["Meta"].update(CurveCount=2, TotalSegmentCount=2, TotalPointCount=4)
    with pytest.raises(MotionValidationError, match="Duplicate"):
        parse_motion(data, CATALOGUE)


@pytest.mark.parametrize(("key", "value"), [
    ("Duration", 0), ("Duration", -1), ("Duration", math.nan), ("Duration", True),
    ("Duration", MAX_SECONDS + 1), ("Fps", 0), ("Fps", math.inf),
    ("Loop", 1), ("AreBeziersRestricted", "true"),
    ("CurveCount", 2), ("CurveCount", 1.0), ("CurveCount", MAX_CURVES + 1),
    ("TotalSegmentCount", 0), ("TotalSegmentCount", 2),
    ("TotalSegmentCount", MAX_SEGMENTS + 1),
    ("TotalPointCount", 1), ("TotalPointCount", 3), ("TotalPointCount", MAX_POINTS + 1),
    ("UserDataCount", 1), ("TotalUserDataSize", -1),
])
def test_invalid_metadata_and_declared_counts_are_rejected(key, value):
    data = document()
    data["Meta"][key] = value
    with pytest.raises(MotionValidationError):
        parse_motion(data, CATALOGUE)


@pytest.mark.parametrize("segments", [
    [0, 0], [0, 0, 0, 1], [0, 0, 0, 1, 1, 0],
    [0, 0, 0, 0, 1], [1, 0, 0, 0.5, 1], [0, 0, 0, 5, 1],
    [-0.1, 0, 0, 1, 1], [0, math.nan, 0, 1, 1], [0, 0, 0, math.inf, 1],
    [0, 0, True, 1, 1], [0, 0, -1, 1, 1], [0, 0, 4, 1, 1],
    [0, 0, 0.5, 1, 1], [0, 0, 0, 1, "1"], [0, 0, 0, 1, 10**500],
])
def test_malformed_segments_do_not_reach_a_track(segments):
    with pytest.raises(MotionValidationError):
        parse_motion(document(segments), CATALOGUE)


@pytest.mark.parametrize("segments", [
    [0, 0, 1, 0.2, 1, 0.5, 2],
    [0, 0, 1, 1.1, 1, 0.5, 2, 1, 3],
    [0.2, 0, 1, 0.1, 1, 0.5, 2, 1, 3],
    [0, 0, 1, 0.2, math.nan, 0.5, 2, 1, 3],
])
def test_invalid_bezier_handles_are_rejected(segments):
    with pytest.raises(MotionValidationError):
        parse_motion(document(segments, duration=1, points=4), CATALOGUE)


@pytest.mark.parametrize("data", [
    [], {"Version": True}, {"Version": 3.0}, {"Version": 2},
    {"Version": 3, "Meta": []},
])
def test_invalid_document_shape_is_rejected(data):
    with pytest.raises(MotionValidationError):
        parse_motion(data, CATALOGUE)


@pytest.mark.parametrize("bounds", [
    SimpleNamespace(minimum=math.nan, maximum=1, default=0),
    SimpleNamespace(minimum=0, maximum=True, default=0),
    SimpleNamespace(minimum=1, maximum=0, default=0),
    SimpleNamespace(minimum=0, maximum=1, default=2),
    SimpleNamespace(minimum=0, maximum=1),
])
def test_invalid_core_ranges_are_rejected(bounds):
    with pytest.raises(MotionValidationError):
        parse_motion(document(), {"Angle": bounds})


@pytest.mark.parametrize("name", ["", "Angle\x00", "A" * 257, "\ud800"])
def test_invalid_parameter_ids_are_rejected(name):
    with pytest.raises(MotionValidationError):
        parse_motion(document(parameter=name), CATALOGUE)


@pytest.mark.parametrize("value", [None, math.nan, math.inf, True, "1", MAX_SECONDS + 1])
def test_invalid_global_and_curve_fades_are_rejected(value):
    data = document(fade_in=value)
    with pytest.raises(MotionValidationError):
        parse_motion(data, CATALOGUE)
    data = document()
    data["Curves"][0]["FadeOutTime"] = value
    with pytest.raises(MotionValidationError):
        parse_motion(data, CATALOGUE)


def test_missing_and_negative_fades_use_framework_defaults_and_inheritance():
    data = document()
    del data["FadeInTime"]
    data["FadeOutTime"] = -3
    data["Curves"][0]["FadeInTime"] = -2
    motion = parse_motion(data, CATALOGUE)
    assert motion.fade_in == motion.fade_out == 1
    assert motion.curves[0].fade_in is motion.curves[0].fade_out is None


def test_metadata_loop_does_not_implicitly_select_runtime_looping():
    data = document([0, 0, 0, 1, 8], duration=1)
    data["Meta"]["Loop"] = True
    motion = parse_motion(data, CATALOGUE)
    assert motion.loop_metadata
    assert motion.sample(1.5)["Angle"] == 8
    assert motion.sample(1.5, loop=True)["Angle"] == 4
    assert motion.sample(1, loop=True)["Angle"] == 0


def test_action_composes_after_idle_and_stopping_preserves_idle_ownership():
    tracks = MotionTracks(CATALOGUE)
    idle = tracks.start_idle(parse_motion(document(), CATALOGUE), 0)
    tracks.start_action(constant(20), 0)
    frame = tracks.compose({}, 0.5)
    assert frame.idle_values["Angle"] == 1
    assert frame.values["Angle"] == 20
    assert tracks.stop_action(0.5)
    frame = tracks.compose(frame.idle_values, 0.75)
    assert frame.idle_token == idle
    assert frame.action_token is None
    assert frame.values["Angle"] == frame.idle_values["Angle"] == 1.5


def test_saved_idle_snapshot_excludes_action_changes_to_unanimated_parameters():
    tracks = MotionTracks(CATALOGUE)
    tracks.start_idle(constant(0.75, parameter="Nod"), 0)
    tracks.start_action(constant(20), 0)
    frame = tracks.compose({"Angle": 2}, 0.5)
    assert frame.idle_values == {"Angle": 2, "Nod": 0.75}
    assert frame.values == {"Angle": 20, "Nod": 0.75}
    tracks.stop_action(0.5)
    restored = tracks.compose(frame.idle_values, 0.6)
    assert restored.values == {"Angle": 2, "Nod": 0.75}


def test_global_fades_and_natural_finish_return_to_saved_values():
    tracks = MotionTracks(CATALOGUE)
    tracks.start_action(constant(10, fade_in=1, fade_out=1), 0)
    assert [tracks.compose({}, time).values["Angle"] for time in (0, 0.5, 1, 3, 3.5, 4)] == [
        0, pytest.approx(5), 10, 10, pytest.approx(5), 0,
    ]
    assert tracks.compose({}, 4).action_token is None


def test_curve_fades_override_only_their_own_parameter():
    data = document([0, 10, 0, 4, 10], fade_in=1, fade_out=1)
    data["Curves"][0].update(FadeInTime=2, FadeOutTime=0)
    data["Curves"].append({"Target": "Parameter", "Id": "Nod", "Segments": [0, 1, 0, 4, 1]})
    data["Meta"].update(CurveCount=2, TotalSegmentCount=2, TotalPointCount=4)
    tracks = MotionTracks(CATALOGUE)
    tracks.start_action(parse_motion(data, CATALOGUE), 0)
    assert tracks.compose({}, 1).values == {"Angle": pytest.approx(5), "Nod": 1}
    assert tracks.compose({}, 3.5).values == {"Angle": 10, "Nod": pytest.approx(0.75)}


def test_idle_loop_fades_only_on_startup_and_ignores_nonloop_fade_out():
    tracks = MotionTracks(CATALOGUE)
    idle = tracks.start_idle(constant(10, duration=1, fade_in=1, fade_out=1), 0)
    assert tracks.compose({}, 0.5).values["Angle"] == pytest.approx(5)
    frame = tracks.compose({}, 1.5)
    assert frame.idle_token == idle
    assert frame.values["Angle"] == 10


def test_default_action_finishes_even_when_metadata_claims_loop():
    data = document([0, 10, 0, 1, 10], duration=1)
    data["Meta"]["Loop"] = True
    tracks = MotionTracks(CATALOGUE)
    tracks.start_action(parse_motion(data, CATALOGUE), 0)
    frame = tracks.compose({}, 1)
    assert frame.action_token is None
    assert frame.values["Angle"] == 0


def test_replacement_crossfades_in_order_without_touching_idle():
    tracks = MotionTracks(CATALOGUE)
    idle = tracks.start_idle(constant(0.75, parameter="Nod"), 0)
    old = tracks.start_action(constant(10, fade_out=1), 0)
    assert tracks.compose({}, 0.5).values["Angle"] == 10
    new = tracks.start_action(constant(20, fade_in=1), 0.5)
    assert old != new
    assert tracks.compose({}, 0.5).values["Angle"] == 10
    frame = tracks.compose({}, 1)
    # Outgoing contribution: 0 -> 10 at .5 = 5; incoming: 5 -> 20 at .5 = 12.5.
    assert frame.values == {"Angle": pytest.approx(12.5), "Nod": 0.75}
    assert frame.idle_token == idle
    assert frame.action_token == new
    assert tracks.compose({}, 1.5).values["Angle"] == 20


def test_late_cancel_of_replaced_token_never_cancels_new_owner():
    tracks = MotionTracks(CATALOGUE)
    old = tracks.start_action(constant(10, fade_out=1), 0)
    new = tracks.start_action(constant(20, fade_in=1), 0.5)
    assert tracks.cancel(old, 0.5, fade_out=0)
    frame = tracks.compose({}, 1)
    assert frame.action_token == new
    assert frame.values["Angle"] == pytest.approx(10)
    assert not tracks.cancel(old, 1, fade_out=0)


def test_motion_token_from_another_controller_cannot_cancel_matching_generation():
    first, second = MotionTracks(CATALOGUE), MotionTracks(CATALOGUE)
    token = first.start_action(constant(10), 0)
    own_token = second.start_action(constant(20), 0)
    assert token.generation == own_token.generation
    assert not second.cancel(token, 0, fade_out=0)
    assert second.compose({}, 0).action_token == own_token


def test_repeated_cancel_can_shorten_fade_without_gain_or_deadline_extension():
    tracks = MotionTracks(CATALOGUE)
    token = tracks.start_action(constant(20), 0, loop=True)
    assert tracks.cancel(token, 1, fade_out=2)
    assert tracks.compose({}, 1).values["Angle"] == 20
    assert tracks.compose({}, 2).values["Angle"] == pytest.approx(10)
    assert not tracks.cancel(token, 2, fade_out=10)
    assert tracks.cancel(token, 2, fade_out=0.5)
    assert tracks.compose({}, 2).values["Angle"] == pytest.approx(10)
    assert tracks.compose({}, 2.25).values["Angle"] == pytest.approx(5)
    assert tracks.compose({}, 2.5).values["Angle"] == 0


def test_stop_action_removes_outgoing_entries_as_well_as_current_owner():
    tracks = MotionTracks(CATALOGUE)
    idle = tracks.start_idle(constant(2), 0)
    tracks.start_action(constant(10, fade_out=2), 0)
    tracks.start_action(constant(20, fade_in=2), 0.5)
    assert tracks.stop_action(0.75)
    frame = tracks.compose({}, 1)
    assert frame.values["Angle"] == 2
    assert frame.idle_token == idle
    assert frame.action_token is None


def test_idle_replacement_and_cancellation_do_not_change_action_ownership():
    tracks = MotionTracks(CATALOGUE)
    old_idle = tracks.start_idle(constant(2, fade_out=1), 0)
    action = tracks.start_action(constant(0.75, parameter="Nod"), 0)
    new_idle = tracks.start_idle(constant(4), 0.5)
    tracks.cancel(old_idle, 0.5, fade_out=0)
    frame = tracks.compose({}, 0.5)
    assert frame.idle_token == new_idle
    assert frame.action_token == action
    assert frame.values == {"Angle": 4, "Nod": 0.75}


def test_outgoing_queue_is_bounded_and_overflow_preserves_the_current_owner():
    tracks = MotionTracks(CATALOGUE)
    motion = constant(10, fade_out=10)
    for _ in range(MAX_ACTIVE_PER_TRACK):
        last = tracks.start_action(motion, 0)
    with pytest.raises(MotionValidationError, match="Too many"):
        tracks.start_action(motion, 0)
    assert tracks.compose({}, 0).action_token == last
    # Idle has a separate queue budget. Stopping actions frees their queue.
    idle = tracks.start_idle(motion, 0)
    tracks.stop_action(0)
    new = tracks.start_action(motion, 0)
    frame = tracks.compose({}, 0)
    assert frame.idle_token == idle
    assert frame.action_token == new


def test_expired_fades_are_pruned_before_new_motion_admission():
    tracks = MotionTracks(CATALOGUE)
    motion = constant(10, duration=20, fade_out=1)
    for _ in range(MAX_ACTIVE_PER_TRACK):
        tracks.start_action(motion, 0)
    new = tracks.start_action(motion, 2)
    assert tracks.compose({}, 2).action_token == new


def test_core_defaults_weight_and_saved_values_are_clamped():
    tracks = MotionTracks(CATALOGUE)
    tracks.start_action(constant(100), 0, weight=0.5)
    # Core clamps the raw weighted curve (100*.5=50), rather than the target first.
    assert tracks.compose({}, 0).values == {"Angle": 30, "Nod": 0.5}
    assert tracks.compose({"Angle": 100, "Nod": -5}, 0).idle_values == {"Angle": 30, "Nod": 0}


def test_bezier_overshoot_is_blended_before_final_core_clamping():
    data = document([0, 0, 1, 0.3, 2, 0.6, 2, 1, 0],
                    duration=1, points=4, parameter="Nod", restricted=True)
    tracks = MotionTracks(CATALOGUE)
    tracks.start_action(parse_motion(data, CATALOGUE), 0, weight=0.5)
    # Raw y=1.5, saved value=.5. Blend=.5+(1.5-.5)*.5=1.
    assert tracks.compose({}, 0.5).values["Nod"] == 1


def test_unrestricted_bezier_start_is_exact_even_with_large_control_values():
    motion = parse_motion(document([0, 0, 1, 0.1, 1_000_000_000, 0.3, 0, 1, 0],
                                   duration=1, points=4), CATALOGUE)
    assert motion.sample(0)["Angle"] == 0


@pytest.mark.parametrize(("key", "value"), [
    ("duration", 0), ("duration", math.nan), ("fade_in", None), ("fade_out", -1),
    ("fps", 0), ("loop_metadata", 1), ("restricted_beziers", None), ("curves", []),
    ("parameters", {"Missing": ParameterRange(-1, 1, 0)}),
])
def test_public_motion_replacement_cannot_bypass_admission(key, value):
    motion = constant(10)
    with pytest.raises(MotionValidationError):
        replace(motion, **{key: value})


def test_public_motion_components_require_validated_immutable_points_and_continuity():
    with pytest.raises(MotionValidationError):
        MotionPoint(-1, 0)
    with pytest.raises(MotionValidationError):
        MotionPoint(0, math.nan)
    with pytest.raises(MotionValidationError):
        MotionSegment(0, [MotionPoint(0, 0), MotionPoint(1, 1)])
    with pytest.raises(MotionValidationError):
        MotionSegment(True, (MotionPoint(0, 0), MotionPoint(1, 1)))
    with pytest.raises(MotionValidationError):
        MotionSegment(0, (MotionPoint(0, 0), MotionPoint(0, 1)))
    first = MotionSegment(0, (MotionPoint(0, 0), MotionPoint(1, 1)))
    disconnected = MotionSegment(0, (MotionPoint(1, 2), MotionPoint(2, 3)))
    with pytest.raises(MotionValidationError, match="share their endpoint"):
        MotionCurve("Angle", (first, disconnected), None, None)


def test_public_motion_replacement_copies_parameter_catalogue():
    motion = constant(10)
    catalogue = dict(CATALOGUE)
    changed = replace(motion, parameters=catalogue)
    catalogue["Angle"] = ParameterRange(-1, 1, 0)
    assert changed.sample(0)["Angle"] == 10


def test_ranges_from_a_different_core_cannot_be_started():
    motion = parse_motion(document(), {"Angle": ParameterRange(-10, 10, 0)})
    tracks = MotionTracks(CATALOGUE)
    with pytest.raises(MotionValidationError, match="ranges do not match"):
        tracks.start_action(motion, 0)


@pytest.mark.parametrize("time", [math.nan, math.inf, -1, True])
def test_invalid_clocks_never_advance_tracks(time):
    tracks = MotionTracks(CATALOGUE)
    motion = constant(10)
    token = tracks.start_action(motion, 1)
    with pytest.raises(MotionValidationError):
        tracks.compose({}, time)
    with pytest.raises(MotionValidationError):
        motion.sample(time)
    assert tracks.compose({}, 1).action_token == token


def test_backward_clock_and_invalid_updates_preserve_motion_and_clock_state():
    tracks = MotionTracks(CATALOGUE)
    motion = constant(10)
    token = tracks.start_action(motion, 1)
    tracks.compose({}, 2)
    for operation in (
        lambda: tracks.compose({}, 1.5),
        lambda: tracks.start_action(motion, 100, weight=1.1),
        lambda: tracks.compose({"Angle": math.nan}, 100),
        lambda: tracks.compose({"NotInCore": 0}, 100),
        lambda: tracks.cancel(token, 100, fade_out=-1),
        lambda: tracks.stop_action(100, fade_out=-1),
    ):
        with pytest.raises(MotionValidationError):
            operation()
    frame = tracks.compose({}, 2)
    assert frame.action_token == token
    assert frame.values["Angle"] == 10


def test_frame_snapshots_are_immutable_and_not_reused_for_later_output():
    tracks = MotionTracks(CATALOGUE)
    tracks.start_idle(parse_motion(document(), CATALOGUE), 0)
    first = tracks.compose({}, 1)
    second = tracks.compose(first.idle_values, 2)
    assert first.values["Angle"] == 2
    assert second.values["Angle"] == 4
    with pytest.raises(TypeError):
        first.idle_values["Angle"] = 10
    with pytest.raises(TypeError):
        second.values["Angle"] = 10
