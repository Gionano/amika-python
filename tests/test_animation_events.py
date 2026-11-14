"""Motion wire admission fixtures; no native model, callback, or GUI work."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from amika.avatar.animation_events import (
    ActiveAnimationRelay, AnimationWireError, MAX_BATCH_BYTES, MAX_STATE_VALUE, MotionHandle,
    animation_batch, animation_event, motion_ack, motion_cancel_options, motion_handle,
    motion_handle_to_wire, motion_start_options, notifications_to_batch, virtual_state_sample,
)


def event(**changes):
    return {"kind": "user", "track": "action", "generation": 2, "time": .25,
            "value": "opaque:model-event", "reason": None} | changes


def batch(**changes):
    return {"model_session": 7, "frame_generation": 4, "sequence": 1,
            "events": [event()]} | changes


def start(**changes):
    return {"model_session": 7, "group": "Probe", "index": 0, "track": "action",
            "loop": None, "weight": .5} | changes


@pytest.mark.parametrize("changed", [{"model_session": True}, {"model_session": 0},
    {"index": True}, {"index": 64}, {"index": -1}, {"loop": 1}, {"track": "foreign"},
    {"weight": True}, {"weight": float("nan")}, {"weight": float("inf")},
    {"weight": 1.01}, {"group": ""}, {"group": "\0"}, {"group": "\ud800"},
    {"group": "\u00e9" * 129}, {"extra": None}])
def test_start_admits_only_exact_bounded_scalars(changed):
    with pytest.raises(AnimationWireError):
        motion_start_options(start(**changed))


def test_utf8_limits_and_private_handle_proof_never_enter_wire():
    assert motion_start_options(start(group="\u00e9" * 128))["group"] == "\u00e9" * 128
    owner = object()
    handle = MotionHandle(7, "idle", 3, owner)
    wire = motion_handle_to_wire(handle)
    assert wire == {"model_session": 7, "track": "idle", "generation": 3}
    assert motion_handle(handle)._owner is owner
    assert motion_handle(wire)._owner is None
    assert "_owner" not in repr(handle)
    assert MotionHandle(7, "idle", 3) == handle


@pytest.mark.parametrize("changed", [{"generation": False}, {"generation": 0},
    {"generation": 0x80000000}, {"fade_out": -1}, {"fade_out": True},
    {"fade_out": float("nan")}, {"fade_out": 3601}, {"extra": None}])
def test_cancel_exact_handle_and_fade_bounds(changed):
    with pytest.raises(AnimationWireError):
        motion_cancel_options({"model_session": 7, "track": "action", "generation": 2,
                               "fade_out": .25} | changed)


def test_rejected_start_has_no_generation_but_cancel_retains_owned_generation():
    value = {"id": "start-1", "accepted": False, "model_session": 7,
             "track": "action", "generation": None}
    assert motion_ack(value, start=True) == value
    with pytest.raises(AnimationWireError):
        motion_ack(value | {"generation": 2}, start=True)
    with pytest.raises(AnimationWireError):
        motion_ack(value, start=False)
    assert motion_ack(value | {"generation": 2}, start=False)["generation"] == 2


@pytest.mark.parametrize("changed", [{"accepted": 1}, {"id": "x\n"}, {"id": "a" * 65},
    {"generation": True}, {"model_session": 1.0}, {"extra": None}])
def test_ack_exact_fields_and_identity_bounds(changed):
    with pytest.raises(AnimationWireError):
        motion_ack({"id": "start-1", "accepted": True, "model_session": 7,
                    "track": "idle", "generation": 2} | changed, start=True)


@pytest.mark.parametrize("changed", [{"kind": "cancelled"}, {"track": "eyes"},
    {"generation": True}, {"generation": 0}, {"time": True}, {"time": float("nan")},
    {"time": float("inf")}, {"time": -1}, {"time": 1e9 + 1}, {"value": None},
    {"value": "\udfff"}, {"value": "\0"}, {"reason": "loop"}, {"extra": None},
    {"kind": "began"}, {"kind": "finished", "value": None, "reason": "replaced"}])
def test_event_kind_controls_opaque_value_and_finish_reason(changed):
    with pytest.raises(AnimationWireError):
        animation_event(event(**changed))


def test_event_strings_remain_opaque_and_empty_user_values_are_preserved():
    for value in ("", "C:/not/a/file", "$(opaque)", "\u7b11\u9854"):
        assert animation_event(event(value=value))["value"] == value
    assert animation_event(event(kind="began", value=None))["reason"] is None
    assert animation_event(event(kind="finished", value=None, reason="loop"))["reason"] == "loop"


@pytest.mark.parametrize("changed", [{"events": []}, {"events": [event()] * 257},
    {"model_session": 0}, {"frame_generation": True}, {"sequence": 0x80000000},
    {"extra": None}, {"events": [event(value="x" * MAX_BATCH_BYTES)]},
    {"events": [event(value="\u00e9" * (MAX_BATCH_BYTES // 2))]}])
def test_batch_has_bounded_event_count_and_canonical_utf8_budget(changed):
    with pytest.raises(AnimationWireError):
        animation_batch(batch(**changed))


def test_notification_conversion_drops_every_private_proof_and_copies_values():
    notification = SimpleNamespace(kind="user", token=SimpleNamespace(track="action",
        generation=2, owner=object()), time=.25, value="opaque:model-event", reason=None,
        sequence=999, _owner=object(), _dispatch=object())
    value = notifications_to_batch((notification,), model_session=7, frame_generation=4, sequence=1)
    assert value == batch()
    notification.value = "mutated"
    assert value["events"][0]["value"] == "opaque:model-event"


def test_hidden_painted_batches_rebase_only_after_activation():
    relay = ActiveAnimationRelay(7)
    assert relay.forward(batch(), active=False) is None
    assert relay.forward(batch(sequence=2, frame_generation=8), active=False) is None
    public = relay.forward(batch(sequence=3, frame_generation=9), active=True)
    assert public["sequence"] == 1 and public["frame_generation"] == 9
    assert relay.forward(batch(sequence=4, frame_generation=12), active=True)["sequence"] == 2


@pytest.mark.parametrize("changed", [{"sequence": 1}, {"sequence": 3},
    {"frame_generation": 4}, {"model_session": 8}, {"events": [event(time=-1)]}])
def test_relay_gap_replay_frame_and_session_rejection_never_commit_partial_state(changed):
    relay = ActiveAnimationRelay(7)
    relay.forward(batch(), active=False)
    with pytest.raises(AnimationWireError):
        relay.forward(batch(sequence=2, frame_generation=5) | changed, active=True)
    assert relay.forward(batch(sequence=2, frame_generation=5), active=True)["sequence"] == 1


def test_admitted_batch_does_not_share_mutable_input_events():
    value = batch()
    original = deepcopy(value)
    admitted = animation_batch(value)
    value["events"][0]["value"] = "changed"
    assert admitted == original


@pytest.mark.parametrize("changed", [{"parameters": {"a": True}},
    {"parameters": {"a": float("inf")}}, {"parts": {"a": float("nan")}},
    {"parts": {"a": float("-inf")}}, {"parameters": {"a": MAX_STATE_VALUE * 1.01}},
    {"parts": {"a": -MAX_STATE_VALUE * 1.01}},
    {"parameters": {str(i): 0 for i in range(33)}}, {"parts": {"": 0}},
    {"parts": {"\ud800": 0}}, {"extra": None}])
def test_virtual_state_sample_is_small_finite_exact_and_separate_from_paths(changed):
    with pytest.raises(AnimationWireError):
        virtual_state_sample({"parameters": {}, "parts": {}} | changed)


def test_virtual_state_ids_are_opaque_model_ids():
    value = {"parameters": {"Param/a": -12}, "parts": {"\u90e8\u5206": .5}}
    assert virtual_state_sample(value) == value


@pytest.mark.parametrize("large", [1e9 + 1, 1e12, MAX_STATE_VALUE])
def test_virtual_state_samples_preserve_full_finite_float32_range_without_clamping(large):
    value = {"parameters": {"VirtualLarge": large}, "parts": {"VirtualNegative": -large}}
    assert virtual_state_sample(value) == value
