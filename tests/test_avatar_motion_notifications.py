"""Reference motion event boundaries and owned post-frame observer delivery."""

from copy import deepcopy
from dataclasses import FrozenInstanceError, replace
import json
import struct

import pytest

from amika.avatar.native_motion import (
    MAX_NOTIFICATION_BYTES, MAX_USER_DATA_BYTES, MotionToken,
    MotionTracks, MotionUserEvent, MotionValidationError, ParameterRange, parse_motion,
)


REAL = {"Angle": ParameterRange(-10, 10, 0)}


def document(*, events=(), duration=1., fps=2., fade_out=0., parameter="Angle", target="Parameter", value=8.):
    return {"Version": 3, "FadeInTime": 0., "FadeOutTime": fade_out,
        "Meta": {"Duration": duration, "Fps": fps, "Loop": False,
            "CurveCount": 1, "TotalSegmentCount": 1, "TotalPointCount": 2,
            "UserDataCount": len(events), "TotalUserDataSize": 0},
        "Curves": [{"Target": target, "Id": parameter, "Segments": [0., value, 0, duration, value]}],
        "UserData": [{"Time": when, "Value": text} for when, text in events]}


def motion(**kwargs):
    return parse_motion(document(**kwargs), REAL)


def notices(frame):
    return tuple((item.kind, item.value, item.reason) for item in frame.notifications)


def emit(tracks, when):
    frame = tracks.compose({}, when)
    codes = tracks.dispatch_notifications(frame.notifications)
    return frame, codes


def test_event_count_matches_but_declared_size_is_independently_bounded():
    data = document(events=((.2, "魔女"),))
    assert parse_motion(data, REAL).events == (MotionUserEvent(.2, "魔女"),)
    data["Meta"]["TotalUserDataSize"] = 1
    assert parse_motion(data, REAL).events[0].value == "魔女"
    data["Meta"]["TotalUserDataSize"] = MAX_USER_DATA_BYTES + 1
    with pytest.raises(MotionValidationError):
        parse_motion(data, REAL)
    data["Meta"]["TotalUserDataSize"] = 0
    data["Meta"]["UserDataCount"] = 2
    with pytest.raises(MotionValidationError):
        parse_motion(data, REAL)


@pytest.mark.parametrize("row", [{"Time": .2}, {"Time": .2, "Value": "event", "extra": 0},
    {"Time": -.1, "Value": "event"}, {"Time": 1.1, "Value": "event"},
    {"Time": True, "Value": "event"}, {"Time": float("nan"), "Value": "event"},
    {"Time": .2, "Value": 1}, {"Time": .2, "Value": "nul\0"},
    {"Time": .2, "Value": "\ud800"}])
def test_malformed_user_data_is_rejected_before_tracks(row):
    data = document(events=((.2, "event"),))
    data["UserData"][0] = row
    with pytest.raises(MotionValidationError):
        parse_motion(data, REAL)


def test_event_payloads_are_detached_immutable_and_preserve_declaration_order():
    data = document(events=((.8, "later"), (.2, "first"), (.2, "equal"), (.3, "")))
    admitted = parse_motion(data, REAL)
    data["UserData"][0]["Value"] = "changed"
    assert [event.value for event in admitted.fired_events(0, 1)] == ["later", "first", "equal", ""]
    assert [event.value for event in admitted.fired_events(.2, .8)] == ["later", ""]
    with pytest.raises(FrozenInstanceError):
        admitted.events[0].value = "changed"


def test_default_math_api_does_not_accumulate_notification_work():
    tracks = MotionTracks(REAL, loop_behavior="v2")
    tracks.start_idle(motion(events=((.2, "event"),)), 0)
    for when in (0., .2, 1.5, 3., 100.):
        assert tracks.compose({}, when).notifications == ()
    assert tracks._issued_count == tracks._issued_bytes == 0 and not tracks._issued_batches
    with pytest.raises(MotionValidationError, match="explicit notification"):
        tracks.set_event_callback(lambda _: None)
    with pytest.raises(MotionValidationError):
        tracks.start_action(motion(), 100, on_began=lambda _: None)


@pytest.mark.parametrize("started,expected", [(0., (("began", None, None),)),
    (10., (("began", None, None), ("user", "zero", None)))])
def test_first_update_begins_and_keeps_literal_absolute_event_check(started, expected):
    seen = []
    tracks = MotionTracks(REAL, emit_notifications=True)
    tracks.set_event_callback(seen.append)
    tracks.start_action(motion(events=((0., "zero"),)), started, on_began=seen.append)
    assert seen == []
    frame = tracks.compose({}, started)
    assert notices(frame) == expected and seen == []
    assert tracks.dispatch_notifications(frame.notifications) == ()
    assert tuple(item.kind for item in seen) == tuple(item[0] for item in expected)


def test_natural_end_and_endpoint_user_event_survive_pruning_in_reference_order():
    seen = []
    tracks = MotionTracks(REAL, emit_notifications=True)
    tracks.set_event_callback(seen.append)
    token = tracks.start_action(motion(events=((1., "end"),)), 0,
        on_began=seen.append, on_finished=seen.append)
    emit(tracks, 0)
    frame = tracks.compose({}, 1)
    assert frame.action_token is None and frame.values["Angle"] == 0
    assert notices(frame) == (("finished", None, "natural"), ("user", "end", None))
    assert all(item.token is token for item in frame.notifications)
    assert tracks.dispatch_notifications(frame.notifications) == ()
    assert tuple(item.kind for item in seen) == ("began", "finished", "user")
    assert emit(tracks, 2)[0].notifications == ()


def test_finished_observer_takeover_retains_completed_frame_endpoint_event():
    seen, new = [], []
    tracks = MotionTracks(REAL, emit_notifications=True)
    tracks.set_event_callback(seen.append)
    old = tracks.start_action(motion(events=((1., "completed-endpoint"),)), 0,
        on_finished=lambda item: new.append(tracks.start_action(motion(), item.time)))
    emit(tracks, 0)
    frame, codes = emit(tracks, 1)
    assert codes == () and notices(frame) == (("finished", None, "natural"), ("user", "completed-endpoint", None))
    assert seen[0].token is old and tracks.current_token("action", 1) is new[0]
    assert tuple(item.token for item in tracks.last_dispatched_notifications) == (old, old)
    assert notices(emit(tracks, 1.1)[0]) == (("began", None, None),)


def test_event_queries_and_repeated_same_time_compose_do_not_redeliver():
    tracks = MotionTracks(REAL, emit_notifications=True)
    admitted = motion(events=((.2, "once"),))
    token = tracks.start_action(admitted, 0)
    emit(tracks, 0)
    assert tracks.current_token("action", .2) is token
    assert tracks.owns_token(token, .2) and not tracks.is_finished("action", .2)
    assert admitted.fired_events(0, .2)
    frame, _ = emit(tracks, .2)
    assert notices(frame) == (("user", "once", None),)
    assert emit(tracks, .2)[0].notifications == ()


def test_v2_exact_endpoint_repeats_loop_callback_as_the_inspected_source_does():
    tracks = MotionTracks(REAL, loop_behavior="v2", emit_notifications=True)
    tracks.start_idle(motion(events=((0., "zero"), (.5, "middle"), (1., "end"))), 0)
    emit(tracks, 0)
    assert notices(emit(tracks, .5)[0]) == (("user", "middle", None),)
    assert notices(emit(tracks, 1.5)[0]) == (("finished", None, "loop"), ("user", "end", None))
    # The exact prior endpoint makes the next relative lower bound zero;
    # the inspected source therefore omits the zero-time user event here.
    assert notices(emit(tracks, 1.6)[0]) == (("finished", None, "loop"),)
    assert emit(tracks, 1.6)[0].notifications == ()


def test_v2_skipped_cycles_do_not_invent_catchup_callbacks_or_events():
    tracks = MotionTracks(REAL, loop_behavior="v2", emit_notifications=True)
    tracks.start_idle(motion(events=((0., "zero"), (.5, "middle"), (1., "end"))), 0)
    emit(tracks, 0)
    frame, _ = emit(tracks, 5.1)
    assert notices(frame) == (("finished", None, "loop"), ("user", "zero", None), ("user", "middle", None))


def test_repeat_profile_has_no_loop_finished_callback_and_resets_event_check():
    tracks = MotionTracks(REAL, loop_behavior="repeat", emit_notifications=True)
    tracks.start_idle(motion(events=((0., "zero"), (.5, "middle"))), 0)
    emit(tracks, 0)
    assert notices(emit(tracks, 1.2)[0]) == (("user", "zero", None),)


def test_outgoing_fade_keeps_future_events_but_fences_pre_action_batches():
    seen = []
    tracks = MotionTracks(REAL, emit_notifications=True)
    tracks.set_event_callback(seen.append)
    old = tracks.start_action(motion(events=((.2, "old-issued"), (.5, "old-future")), fade_out=.8), 0)
    emit(tracks, 0)
    issued = tracks.compose({}, .2)
    new = tracks.start_action(motion(), .3)
    assert tracks.owns_token(old, .3) and tracks.owns_token(new, .3)
    assert tracks.dispatch_notifications(issued.notifications) == ("motion_notification_stale",)
    assert tracks.last_dispatched_notifications == () and seen == []
    later, codes = emit(tracks, .5)
    assert codes == ()
    assert any(item.token is old and item.value == "old-future" for item in later.notifications)
    assert seen[0].value == "old-future"


def test_fade_expiry_preserves_last_user_interval_without_natural_finish():
    tracks = MotionTracks(REAL, emit_notifications=True)
    token = tracks.start_action(motion(events=((.4, "tail"),)), 0)
    emit(tracks, 0)
    assert tracks.cancel(token, .2, fade_out=.3)
    frame, _ = emit(tracks, .5)
    assert notices(frame) == (("user", "tail", None),)
    assert not tracks.owns_token(token, .5)


def test_immediate_stop_has_no_future_user_or_natural_finish_callback():
    seen = []
    tracks = MotionTracks(REAL, emit_notifications=True)
    tracks.set_event_callback(seen.append)
    tracks.start_action(motion(events=((.5, "not-played"),)), 0, on_finished=seen.append)
    emit(tracks, 0)
    assert tracks.stop_action(.2)
    assert emit(tracks, 2)[0].notifications == () and seen == []


def test_owns_token_authenticates_identity_and_includes_outgoing_without_mutation():
    tracks = MotionTracks(REAL)
    old = tracks.start_idle(motion(fade_out=1), 0)
    tracks.start_idle(motion(), .2)
    last = tracks._last_time
    assert tracks.owns_token(old, .5)
    forged = MotionToken(old.track, old.generation, old._owner)
    assert not tracks.owns_token(forged, .5)
    assert not tracks.owns_token(MotionToken("idle", old.generation, object()), .5)
    assert tracks._last_time == last


def test_dispatch_rejects_foreign_replayed_forged_and_out_of_order_batches():
    first, foreign = (MotionTracks(REAL, emit_notifications=True) for _ in range(2))
    first.start_action(motion(events=((.2, "event"),)), 0)
    foreign.start_action(motion(), 0)
    a = first.compose({}, 0).notifications
    b = first.compose({}, .2).notifications
    other = foreign.compose({}, 0).notifications
    for batch in (other, b, tuple(replace(item) for item in a)):
        with pytest.raises(MotionValidationError):
            first.dispatch_notifications(batch)
    assert first.dispatch_notifications(a) == ()
    with pytest.raises(MotionValidationError):
        first.dispatch_notifications(a)
    assert first.dispatch_notifications(b) == ()


@pytest.mark.parametrize("field,value", [("kind", "user"), ("time", False),
    ("value", "altered"), ("sequence", 1.0)])
def test_mutated_issued_notification_is_not_authenticated(field, value):
    tracks = MotionTracks(REAL, emit_notifications=True)
    tracks.start_action(motion(), 0)
    batch = tracks.compose({}, 0).notifications
    object.__setattr__(batch[0], field, value)
    with pytest.raises(MotionValidationError):
        tracks.dispatch_notifications(batch)
    assert tracks._issued_count == 1


def test_reentrant_cancellation_and_clear_cannot_publish_late_stale_events():
    seen = []
    tracks = MotionTracks(REAL, emit_notifications=True)
    tracks.set_event_callback(seen.append)
    token = tracks.start_action(motion(events=((0., "stale"),)), 10,
        on_began=lambda item: tracks.cancel(item.token, item.time, fade_out=.5))
    frame = tracks.compose({}, 10)
    assert tracks.dispatch_notifications(frame.notifications) == ("motion_notification_stale",)
    assert tracks.last_dispatched_notifications == () and seen == []
    assert tracks.owns_token(token, 10.1)
    fresh, _ = emit(tracks, 10.2)
    assert fresh.notifications == ()


def test_reentrant_retirement_clears_publication_and_observers_fail_with_bounded_codes():
    tracks = MotionTracks(REAL, emit_notifications=True)
    tracks.start_action(motion(events=((0., "stale"),)), 10,
        on_began=lambda _: tracks.discard_notifications())
    batch = tracks.compose({}, 10).notifications
    assert tracks.dispatch_notifications(batch) == ("motion_notification_stale",)
    assert tracks.last_dispatched_notifications == ()
    with pytest.raises(MotionValidationError):
        tracks.dispatch_notifications(batch)
    other = MotionTracks(REAL, emit_notifications=True)
    def fail(_):
        raise RuntimeError("private observer detail")
    other.start_action(motion(), 0, on_began=fail)
    result = other.compose({}, 0)
    assert other.dispatch_notifications(result.notifications) == ("motion_callback_failed",)
    assert other.last_dispatched_notifications == result.notifications


@pytest.mark.parametrize("changed", ["future", "accepted"])
def test_reentrant_changed_metadata_never_reaches_later_callback_or_publication(changed):
    seen = []
    tracks = MotionTracks(REAL, emit_notifications=True)
    batch = ()
    def began(_):
        if changed == "future":
            object.__setattr__(batch[1], "value", "modified after admission")
    def user(item):
        seen.append(item.value)
        if changed == "accepted":
            object.__setattr__(batch[0], "value", "modified after callback")
    tracks.set_event_callback(user)
    tracks.start_action(motion(events=((0., "original"),)), 10, on_began=began)
    batch = tracks.compose({}, 10).notifications
    assert tracks.dispatch_notifications(batch) == ("motion_notification_changed",)
    assert seen == ([] if changed == "future" else ["original"])
    published = tracks.last_dispatched_notifications
    assert tuple(item.kind for item in published) == (("began",) if changed == "future" else ("user",))
    assert not any("modified" in (item.value or "") for item in published)
    assert all(item is not original for item in published for original in batch)


def test_notification_count_and_wire_byte_limits_reject_before_state_mutation():
    for events in (tuple((.2, "many") for _ in range(256)), ((.2, "\x01" * 12000),)):
        tracks = MotionTracks(REAL, emit_notifications=True)
        tracks.start_action(motion(events=events), 0)
        before = deepcopy((tracks._last_time, tracks._tracks["action"].entries[0].event_checked,
                           tracks._tracks["action"].entries[0].notification_began))
        with pytest.raises(MotionValidationError, match="limit"):
            tracks.compose({}, .2)
        after = (tracks._last_time, tracks._tracks["action"].entries[0].event_checked,
                 tracks._tracks["action"].entries[0].notification_began)
        assert after == before and tracks._issued_count == 0
    tracks = MotionTracks(REAL, emit_notifications=True)
    tracks.start_action(motion(events=((.2, "x" * 64000),)), 0)
    frame = tracks.compose({}, .2)
    docs = [{"kind": item.kind, "track": item.token.track, "generation": item.token.generation,
        "time": item.time, "value": item.value, "reason": item.reason} for item in frame.notifications]
    assert len(json.dumps(docs, ensure_ascii=False, separators=(",", ":")).encode()) <= MAX_NOTIFICATION_BYTES


def test_virtual_motion_parameters_are_explicit_unclamped_float32_and_default_zero():
    data = document(parameter="Virtual", value=40.1)
    with pytest.raises(MotionValidationError):
        parse_motion(data, REAL)
    admitted = parse_motion(data, REAL, missing_parameters="virtual", virtual_parameters=("Virtual",))
    assert tuple(admitted.parameters) == ("Angle",)
    expected = struct.unpack("<f", struct.pack("<f", 40.1))[0]
    assert admitted.sample(0)["Virtual"] == expected
    tracks = MotionTracks(REAL, virtual_parameters=("Virtual", "Other"))
    tracks.start_action(admitted, 0)
    frame = tracks.compose({}, 0)
    assert frame.values["Virtual"] == expected and frame.values["Other"] == 0
    assert frame.values["Angle"] == 0


def test_virtual_part_opacity_parameter_route_and_explicit_part_route_remain_distinct():
    data = document(parameter="Ghost", target="PartOpacity", value=-2.1)
    parameter_motion = parse_motion(data, REAL, missing_parameters="virtual", virtual_parameters=("Ghost",))
    param_tracks = MotionTracks(REAL, virtual_parameters=("Ghost",))
    param_tracks.start_action(parameter_motion, 0)
    assert param_tracks.compose({}, 0).values["Ghost"] == struct.unpack("<f", struct.pack("<f", -2.1))[0]
    part_motion = parse_motion(data, REAL, missing_parameters="virtual", virtual_parts=("Ghost",),
        part_opacity_behavior="parts")
    part_tracks = MotionTracks(REAL, virtual_parts=("Ghost",), part_opacity_behavior="parts")
    part_tracks.start_action(part_motion, 0)
    assert part_tracks.compose({}, 0).part_opacities["Ghost"] < -2


@pytest.mark.parametrize("options", [{"virtual_parameters": ("Angle",)},
    {"virtual_parameters": ("Ghost", "Ghost")}, {"virtual_parameters": ("Ghost",)},
    {"missing_parameters": "virtual", "virtual_parameters": ("Other",)}])
def test_unregistered_or_colliding_virtual_motion_ids_reject(options):
    with pytest.raises(MotionValidationError):
        parse_motion(document(parameter="Ghost"), REAL, **options)


def test_virtual_controller_does_not_admit_foreign_ids_or_real_virtual_substitution():
    admitted = parse_motion(document(parameter="Virtual"), {}, missing_parameters="virtual",
        virtual_parameters=("Virtual",))
    tracks = MotionTracks({"Virtual": ParameterRange(-10, 10, 0)})
    with pytest.raises(MotionValidationError):
        tracks.start_action(admitted, 0)
    owned = MotionTracks(REAL, virtual_parameters=("Virtual",), virtual_parts=("Ghost",))
    with pytest.raises(MotionValidationError):
        owned.compose({"Unknown": 1}, 0)
    with pytest.raises(MotionValidationError):
        owned.compose({}, 0, base_part_opacities={"Unknown": 1})
    with pytest.raises(MotionValidationError):
        owned.compose({"Virtual": float("nan")}, 0)


def test_virtual_effect_only_curves_write_registered_virtual_ids():
    admitted = parse_motion(document(parameter="EyeBlink", target="Model", value=.2), REAL,
        missing_parameters="virtual", virtual_parameters=("GhostEye",), eye_blink_ids=("GhostEye",))
    tracks = MotionTracks(REAL, virtual_parameters=("GhostEye",), eye_blink_ids=("GhostEye",))
    tracks.start_action(admitted, 0)
    assert tracks.compose({}, 0).values["GhostEye"] == struct.unpack("<f", struct.pack("<f", .2))[0]
