"""Paint-gated selected motion commands; deterministic Core and GL fixtures."""

from copy import deepcopy
from dataclasses import replace
import math
from threading import Thread

import pytest

from amika.avatar import core_window as implementation
from amika.avatar.core_window import CoreFrameDriver
from amika.avatar.native_motion import MAX_ACTIVE_PER_TRACK, MotionValidationError
from test_avatar_core_window import app as app, window as window


def _document():
    return {
        "Version": 3,
        "Meta": {"Duration": .4, "Fps": 30, "Loop": False,
            "AreBeziersRestricted": False, "CurveCount": 1,
            "TotalSegmentCount": 1, "TotalPointCount": 2,
            "UserDataCount": 2, "TotalUserDataSize": 9},
        "FadeInTime": 0, "FadeOutTime": 0,
        "Curves": [{"Target": "Parameter", "Id": "p",
            "Segments": [0, .75, 0, .4, .75]}],
        "UserData": [{"Time": .05, "Value": "first"},
            {"Time": .3, "Value": "late"}],
    }


@pytest.fixture
def motion_window(window):
    value = window.window
    assets = value._assets
    assets.metadata = deepcopy(assets.metadata)
    assets.metadata["FileReferences"]["Motions"] = {
        "Diagnostic": [{"File": "fixture.motion3.json"}]}
    assets.animation_documents = {"fixture.motion3.json": _document()}
    value.initializeGL()
    value._timer.stop()
    assert value.render_error is None
    value.paintGL()
    value._driver.clock = lambda: value._driver._previous + .1
    window.batches = []
    value.animation_events.connect(window.batches.append)
    return window


def test_notifications_wait_for_exact_successful_paint(motion_window):
    value = motion_window.window
    token = value.start_motion("Diagnostic")
    value._tick()
    frame = value._driver.frame
    assert [item.kind for item in frame.motion_notifications] == ["began", "user"]
    assert not motion_window.batches and value._motion_event_count == 0
    assert not value._animation.controller.motions.last_dispatched_notifications
    evaluated = motion_window.model.generation
    value.paintGL()
    assert motion_window.model.generation == evaluated
    assert motion_window.batches == [{"model_session": 1,
        "frame_generation": evaluated, "sequence": 1,
        "events": [
            {"kind": "began", "track": "action", "generation": token.generation,
                "time": pytest.approx(.05), "value": None, "reason": None},
            {"kind": "user", "track": "action", "generation": token.generation,
                "time": pytest.approx(.05), "value": "first", "reason": None}]}]
    assert value.report()["motion_event_count"] == 2
    assert value.report()["motion_callback_error_count"] == 0


def test_duplicate_repaint_does_not_redeliver_or_advance(motion_window):
    value = motion_window.window
    value.start_motion("Diagnostic")
    value._tick()
    value.paintGL()
    before = value.report()
    for _ in range(3):
        value.paintGL()
    after = value.report()
    assert len(motion_window.batches) == 1
    assert after["motion_event_count"] == before["motion_event_count"] == 2
    assert after["unique_rendered_frames"] == before["unique_rendered_frames"]
    assert after["authored_evaluations"] == before["authored_evaluations"]


@pytest.mark.parametrize("failure", ["renderer", "gl"])
def test_failed_paint_never_dispatches_notifications(motion_window, monkeypatch, failure):
    value = motion_window.window
    value.start_motion("Diagnostic")
    value._tick()
    controller = value._animation.controller
    if failure == "renderer":
        def fail(*args, **kwargs):
            raise RuntimeError("fixture failed paint")
        monkeypatch.setattr(value.renderer, "draw", fail)
    else:
        monkeypatch.setattr(implementation.GL, "glGetError", lambda: 1)
    value.paintGL()
    assert value.render_error is not None
    assert not motion_window.batches
    assert not controller.motions.last_dispatched_notifications
    assert value._motion_event_count == 0
    value.paintGL()
    assert not motion_window.batches


@pytest.mark.parametrize("stage", ["snapshot", "renderer"])
def test_memory_exhaustion_fences_unpublished_events_and_allows_owned_cleanup(
        motion_window, monkeypatch, stage):
    value = motion_window.window
    controller = value._animation.controller
    driver = value._driver
    # Cleanup's wall clock must follow the fixture's advanced playback clock.
    monkeypatch.setattr(implementation.time, "monotonic", lambda: driver._origin + 1.)
    value.start_motion("Diagnostic")
    def fail(*args, **kwargs):
        raise MemoryError("fixture allocation failure")
    if stage == "snapshot":
        monkeypatch.setattr(motion_window.model, "drawables", fail)
        value._tick()
        assert controller._retired and driver.retired
    else:
        value._tick()
        assert value._motion_event_frame is not None
        monkeypatch.setattr(value.renderer, "draw", fail)
        value.paintGL()
    assert value.report()["error_type"] == "memory_exhausted"
    assert not controller.motions.last_dispatched_notifications
    assert not motion_window.batches
    assert value._motion_event_count == value._motion_callback_error_count == 0
    value._tick()
    value.paintGL()
    assert not motion_window.batches
    assert value.native_dispose()
    assert controller._retired and driver.retired
    assert value._motion_event_frame is None and not value._motion_tokens
    assert not value._owns_sdk and value.renderer_reference_clear
    assert value.resource_cleanup_error is None
    selected = [event for event in motion_window.events if isinstance(event, str) and
        event in {"renderer-close", "model-close", "shader-unpin", "core-unpin"}]
    assert selected == ["renderer-close", "model-close", "shader-unpin", "core-unpin"]


def test_cancel_between_evaluation_and_paint_fences_issued_events(motion_window):
    value = motion_window.window
    token = value.start_motion("Diagnostic")
    value._tick()
    assert value.cancel_motion(token.track, token.generation)
    value.paintGL()
    assert not motion_window.batches
    assert value.render_error is None
    assert value._motion_event_count == value._motion_callback_error_count == 0
    assert not value._animation.controller.motions.last_dispatched_notifications
    assert value._motion_event_frame is None


def test_replacement_before_paint_suppresses_retired_owner_events(motion_window):
    value = motion_window.window
    first = value.start_motion("Diagnostic")
    value._tick()
    current = value.start_motion("Diagnostic")
    value.paintGL()
    assert not motion_window.batches
    assert value.render_error is None
    assert not value.cancel_motion(first.track, first.generation)
    value._tick()
    value.paintGL()
    assert len(motion_window.batches) == 1
    assert {item["generation"] for item in motion_window.batches[0]["events"]} == {
        current.generation}
    assert motion_window.batches[0]["sequence"] == 1


def test_cancel_stops_future_events_without_natural_finish(motion_window):
    value = motion_window.window
    token = value.start_motion("Diagnostic")
    value._tick()
    value.paintGL()
    assert value.cancel_motion(token.track, token.generation)
    for _ in range(6):
        value._tick()
        value.paintGL()
    assert len(motion_window.batches) == 1
    assert [item["value"] for item in motion_window.batches[0]["events"]] == [None, "first"]
    assert value.render_error is None
    assert not value._motion_tokens


def test_disposal_retires_pending_callbacks_before_native_cleanup(motion_window):
    value = motion_window.window
    value.start_motion("Diagnostic")
    value._tick()
    controller = value._animation.controller
    assert value._motion_event_frame is not None
    assert value.native_dispose()
    assert controller._retired
    assert value._motion_event_frame is None and not value._motion_tokens
    value.paintGL()
    assert not motion_window.batches
    assert not controller.motions.last_dispatched_notifications


def test_callback_failures_are_counted_after_paint_and_remain_opaque(motion_window):
    value = motion_window.window
    observed = []
    def callback(item):
        observed.append(item.value)
        raise RuntimeError("fixture callback failure")
    value._animation.controller.motions.set_event_callback(callback)
    value.start_motion("Diagnostic")
    value._tick()
    assert not observed and value._motion_callback_error_count == 0
    value.paintGL()
    assert observed == ["first"]
    assert value._motion_callback_error_count == 1
    assert value.render_error is None
    assert motion_window.batches[0]["events"][1]["value"] == "first"
    value.paintGL()
    assert value._motion_callback_error_count == 1


def test_callback_can_dispose_owner_without_render_failure_or_event_publication(motion_window):
    value = motion_window.window
    controller = value._animation.controller
    disposed = []
    controller.motions.set_event_callback(lambda item: disposed.append(value.native_dispose()))
    value.start_motion("Diagnostic")
    value._tick()
    value.paintGL()
    assert disposed == [True]
    assert controller._retired
    assert value.render_error is None and value.resource_cleanup_error is None
    assert not value._owns_sdk and value._animation is None
    assert not motion_window.batches
    assert value._motion_event_count == value._motion_callback_error_count == 0


@pytest.mark.parametrize("owner", ["animation", "driver"])
def test_callback_owner_replacement_fences_completed_batch(motion_window, owner):
    value = motion_window.window
    controller = value._animation.controller
    original = value._animation if owner == "animation" else value._driver
    # Replace the owner shell while keeping its deterministic controller intact;
    # equality of content cannot authenticate a different presentation owner.
    replacement = replace(original) if owner == "animation" else CoreFrameDriver(controller)
    controller.motions.set_event_callback(lambda item: setattr(value, "_" + owner, replacement))
    value.start_motion("Diagnostic")
    value._tick()
    value.paintGL()
    assert getattr(value, "_" + owner) is replacement
    assert controller.motions.last_dispatched_notifications
    assert value.render_error is None
    assert not motion_window.batches
    assert value._motion_event_count == value._motion_callback_error_count == 0


def test_batches_advance_sequence_and_require_later_painted_generation(motion_window):
    value = motion_window.window
    token = value.start_motion("Diagnostic")
    for _ in range(12):
        value._tick()
        value.paintGL()
    batches = motion_window.batches
    assert [batch["sequence"] for batch in batches] == list(range(1, len(batches) + 1))
    assert all(next_["frame_generation"] > previous["frame_generation"]
        for previous, next_ in zip(batches, batches[1:]))
    events = [item for batch in batches for item in batch["events"]]
    assert [item["value"] for item in events if item["kind"] == "user"] == ["first", "late"]
    assert any(item["kind"] == "finished" and item["reason"] == "natural" for item in events)
    assert {item["generation"] for item in events} == {token.generation}


@pytest.mark.parametrize("options", [
    {"group": "unknown"}, {"group": "Diagnostic", "index": True},
    {"group": "Diagnostic", "index": -1}, {"group": "Diagnostic", "index": 1},
    {"group": "Diagnostic", "track": "invalid"},
    {"group": "Diagnostic", "loop": 1},
])
def test_invalid_selected_motion_cannot_change_owner(motion_window, options):
    value = motion_window.window
    token = value.start_motion("Diagnostic")
    with pytest.raises(ValueError):
        value.start_motion(**options)
    assert value._animation.controller.motions.current_token("action", 0) is token
    assert list(value._motion_tokens.values()) == [token]


@pytest.mark.parametrize("weight", [True, -1, 1.01, None, math.nan, math.inf, "1"])
def test_invalid_motion_weight_cannot_change_owner(motion_window, weight):
    value = motion_window.window
    token = value.start_motion("Diagnostic")
    with pytest.raises((ValueError, MotionValidationError)):
        value.start_motion("Diagnostic", weight=weight)
    assert value._animation.controller.motions.current_token("action", 0) is token
    assert list(value._motion_tokens.values()) == [token]


def test_motion_index_wire_limit_also_applies_to_local_window(motion_window):
    value = motion_window.window
    motion = value._animation.motion_groups["Diagnostic"][0]
    value._animation = replace(value._animation, motion_groups={"Diagnostic": (motion,) * 65})
    assert value.start_motion("Diagnostic", index=63)
    with pytest.raises(ValueError):
        value.start_motion("Diagnostic", index=64)


@pytest.mark.parametrize("known", [False, True])
@pytest.mark.parametrize("fade", [None, True, -1, 3600.01, math.nan, math.inf, "0"])
def test_cancel_admits_explicit_fade_before_handle_lookup(motion_window, known, fade):
    value = motion_window.window
    token = value.start_motion("Diagnostic")
    generation = token.generation if known else token.generation + 100
    with pytest.raises((ValueError, MotionValidationError)):
        value.cancel_motion("action", generation, fade_out=fade)
    assert value._animation.controller.motions.current_token("action", 0) is token
    assert list(value._motion_tokens.values()) == [token]


@pytest.mark.parametrize("method", ["start", "cancel"])
def test_motion_commands_reject_other_threads_without_touching_owner(motion_window, method):
    value = motion_window.window
    token = value.start_motion("Diagnostic")
    failures = []
    def run():
        try:
            if method == "start":
                value.start_motion("Diagnostic")
            else:
                value.cancel_motion(token.track, token.generation)
        except RuntimeError as error:
            failures.append(error)
    thread = Thread(target=run)
    thread.start()
    thread.join(1)
    assert not thread.is_alive()
    assert len(failures) == 1
    assert value._animation.controller.motions.current_token("action", 0) is token
    assert list(value._motion_tokens.values()) == [token]


def test_replacement_prunes_external_token_registry(motion_window):
    value = motion_window.window
    first = value.start_motion("Diagnostic")
    for _ in range(100):
        current = value.start_motion("Diagnostic")
        assert list(value._motion_tokens.values()) == [current]
    assert not value.cancel_motion(first.track, first.generation)
    assert value.cancel_motion(current.track, current.generation)
    assert not value._motion_tokens


def test_outgoing_fade_registry_is_bounded_and_failed_start_keeps_owner(motion_window):
    value = motion_window.window
    motion = replace(value._animation.motion_groups["Diagnostic"][0], fade_out=.3)
    value._animation = replace(value._animation, motion_groups={"Diagnostic": (motion,)})
    tokens = [value.start_motion("Diagnostic") for _ in range(MAX_ACTIVE_PER_TRACK)]
    assert len(value._motion_tokens) == MAX_ACTIVE_PER_TRACK
    with pytest.raises(MotionValidationError, match="Too many"):
        value.start_motion("Diagnostic")
    assert value._animation.controller.motions.current_token("action", 0) is tokens[-1]
    assert list(value._motion_tokens.values()) == tokens
    for token in tokens:
        assert value.cancel_motion(token.track, token.generation)
    assert not value._motion_tokens


def test_idle_and_action_keep_distinct_owned_handles(motion_window):
    value = motion_window.window
    idle = value.start_motion("Diagnostic", track="idle")
    action = value.start_motion("Diagnostic")
    assert idle.track == "idle" and action.track == "action"
    assert value.cancel_motion(action.track, action.generation)
    assert value._animation.controller.motions.current_token("idle", 0) is idle
    assert not value.cancel_motion("idle", action.generation)
    assert value.cancel_motion(idle.track, idle.generation)
