"""Authored idle continuity, speech suppression and frame-rate regressions."""

import math

import pytest

from amika.avatar.idle_motion import (
    IDLE_MOTION_BANK, POSE_KEYS, IdleClip, IdleMotionController, IdleMotionError,
    compose_idle_pose, zero_pose,
)


def run(controller, seconds, *, fps=120, **options):
    result = None
    for _ in range(round(seconds * fps)):
        result = controller.update(1 / fps, **options)
    return result


def clip(name="fixture", *, duration=1, weight=1, head_x=10, settled_x=2):
    return IdleClip(name, duration, weight, {"headX": head_x}, {"headX": settled_x})


def test_all_fifteen_authored_clips_keep_direction_gaze_and_ending_stance():
    assert [item.name for item in IDLE_MOTION_BANK] == [
        "lookLeft", "lookRight", "lookUp", "lookDown", "tiltLeft", "tiltRight",
        "postureLeft", "postureRight", "softNod", "listenTurn", "slowTurnLeft",
        "slowTurnRight", "settleCenter", "relaxShoulders", "curiousLean"]
    left, right = IDLE_MOTION_BANK[:2]
    assert left.peak["headX"] == -right.peak["headX"] == -9
    assert left.peak["eyeX"] == -right.peak["eyeX"] == -.27
    assert left.settled["bodyX"] == -right.settled["bodyX"] == -.12
    assert IDLE_MOTION_BANK[-2].peak["bodyY"] == -.55
    assert IDLE_MOTION_BANK[-1].settled["browL"] == .01
    with pytest.raises(TypeError):
        left.peak["headX"] = 0


@pytest.mark.parametrize("fps", [30, 60])
def test_local_120hz_integration_preserves_pose_and_clip_choice_at_renderer_rates(fps):
    fast = IdleMotionController(random_source=lambda: .2)
    rendered = IdleMotionController(random_source=lambda: .2)
    expected = run(fast, 12)
    actual = run(rendered, 12, fps=fps)
    assert actual["motion"] == expected["motion"]
    assert actual["active"] == expected["active"]
    for key in (*POSE_KEYS, "trackingWeight"):
        assert actual[key] == pytest.approx(expected[key], abs=1e-10)


def test_speaking_interrupts_clip_smoothly_then_resumes_after_point_four_seconds():
    controller = IdleMotionController(clips=[clip()], random_source=lambda: 0)
    before = run(controller, .4)
    first_speaking = controller.update(1 / 120, speaking=True)
    assert first_speaking["motion"] is None
    assert 0 < first_speaking["headX"] < before["headX"]
    after_speech = run(controller, .5, speaking=True)
    assert after_speech["headX"] < before["headX"] * .05
    waiting = run(controller, .39)
    assert waiting["motion"] is None
    assert controller.update(.01)["motion"] == "fixture"


def test_new_clips_start_from_visible_settled_pose_without_neutral_snap():
    controller = IdleMotionController(clips=[clip("left", head_x=-10, settled_x=-2),
                                             clip("right", head_x=10, settled_x=2)],
                                      random_source=lambda: 0)
    seen_names = []
    transition = None
    previous = controller.update(1 / 120)
    for _ in range(200):
        current = controller.update(1 / 120)
        if current["motion"] != previous["motion"]:
            transition = (previous, current)
            seen_names.append(current["motion"])
            break
        previous = current
    assert seen_names == ["right"]
    assert transition[0]["headX"] < -1
    assert transition[1]["headX"] == pytest.approx(transition[0]["headX"], abs=.02)


def test_weighted_choice_skips_zero_weight_and_does_not_repeat_previous_name():
    controller = IdleMotionController(clips=[clip("off", weight=0), clip("left"), clip("right")],
                                      random_source=lambda: 0)
    assert controller.update(.1)["motion"] == "left"
    assert run(controller, 1.2)["motion"] == "right"
    assert run(controller, 1.2)["motion"] == "left"


def test_single_clip_can_repeat_but_empty_or_zero_weight_bank_stays_neutral():
    controller = IdleMotionController(clips=[clip()], random_source=lambda: .5)
    assert run(controller, 3)["motion"] == "fixture"
    for clips in ([], [clip(weight=0)]):
        result = run(IdleMotionController(clips=clips), 1)
        assert result == {**zero_pose(), "motion": None, "active": False, "trackingWeight": 1}


def test_disable_fades_visible_pose_and_tuning_changes_preserve_continuity():
    controller = IdleMotionController(clips=[clip()], random_source=lambda: 0)
    before = run(controller, .4)
    changed = controller.update(1 / 120, strength=2)
    assert before["headX"] * .9 < changed["headX"] < before["headX"]
    disabled = controller.update(1 / 120, enabled=False)
    assert 0 < disabled["headX"] < changed["headX"]
    faded = run(controller, 2, enabled=False)
    assert not faded["active"]
    assert faded["trackingWeight"] > .9999
    assert abs(faded["headX"]) < 1e-4


def test_pace_changes_duration_when_next_clip_starts_without_retiming_current_clip():
    controller = IdleMotionController(clips=[clip()], random_source=lambda: 0)
    controller.update(.1, pace=2)
    assert controller.current["duration"] == .5
    controller.update(.1, pace=.5)
    assert controller.current["duration"] == .5
    run(controller, .5, pace=.5)
    assert controller.current["duration"] == 2


def test_custom_clip_sampler_receives_paced_seconds_and_crossfades_origin():
    calls = []

    def sampler(elapsed):
        calls.append(elapsed)
        return {"headX": 8, "bodyZ": .5}

    controller = IdleMotionController(clips=[IdleClip("bank", 1, 1, sample=sampler)],
                                      random_source=lambda: 0)
    first = controller.update(1 / 120, pace=2)
    assert calls == [0]
    assert first["headX"] == 0
    result = run(controller, .4, pace=2)
    assert calls[-1] == pytest.approx(.8)
    assert 5 < result["headX"] < 8
    assert 0 < result["bodyZ"] < .5


def test_clip_admission_copies_mutable_pose_inputs():
    source = {"headX": 10}
    record = IdleClip("mutable", 1, 1, source, source)
    source["headX"] = 900
    assert record.peak["headX"] == 10
    controller = IdleMotionController(clips=[{
        "name": "mapping", "duration": 1, "weight": 1,
        "peak": {"headX": 3}, "settled": {"headX": 1}}])
    assert controller.bank[0].name == "mapping"


def test_output_cannot_mutate_controller_state_and_reset_restores_clock():
    controller = IdleMotionController(random_source=lambda: 0)
    result = run(controller, .5)
    result["headX"] = 1e5
    assert controller.pose["headX"] != 1e5
    controller.reset()
    assert controller.time == 0
    assert controller.last_name is None
    assert controller.current is None
    assert controller.update(0) == {**zero_pose(), "active": False, "motion": None, "trackingWeight": 1}


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf, True, "1", 10**400])
def test_malformed_delta_does_not_advance_controller(value):
    controller = IdleMotionController(random_source=lambda: 0)
    with pytest.raises(IdleMotionError):
        controller.update(value)
    assert controller.time == 0
    assert controller.current is None


@pytest.mark.parametrize("options", [{"speaking": 1}, {"enabled": None}, {"strength": math.nan},
                                     {"pace": "2"}])
def test_malformed_options_do_not_advance_controller(options):
    controller = IdleMotionController(random_source=lambda: 0)
    with pytest.raises(IdleMotionError):
        controller.update(.1, **options)
    assert controller.time == 0


def test_reference_delta_clamp_and_increasing_absolute_clock_adapter():
    first, second = IdleMotionController(random_source=lambda: 0), IdleMotionController(random_source=lambda: 0)
    assert first.update(100) == second.update(.1)
    assert first.time == pytest.approx(.1)
    before = first.time
    first.update(-.1)
    assert first.time == before
    absolute = IdleMotionController(random_source=lambda: 0)
    assert not absolute.update_at(12)["active"]
    assert absolute.update_at(12.1)["active"]
    with pytest.raises(IdleMotionError):
        absolute.update_at(12.1)


@pytest.mark.parametrize("random_value", [math.nan, "bad", -1, 1])
def test_reference_random_fallback_and_clamp_still_selects_valid_clip(random_value):
    controller = IdleMotionController(random_source=lambda: random_value)
    assert controller.update(.1)["motion"] in {item.name for item in IDLE_MOTION_BANK}


def test_pose_composition_reduces_tracking_to_quarter_at_full_bank_weight():
    result = compose_idle_pose({"headX": 4, "headZ": 2, "bodyX": .8},
                               {"headX": 9, "trackingWeight": .25})
    assert result["headX"] == 10
    assert result["headZ"] == .5
    assert result["bodyX"] == .2
    assert set(result) == set(POSE_KEYS)
    assert compose_idle_pose()["headX"] == 0


def test_pose_composition_keeps_reference_missing_and_nonfinite_fallbacks():
    assert compose_idle_pose({"headX": math.nan, "headY": 4},
                             {"headX": 2, "trackingWeight": math.nan})["headY"] == 4
    assert compose_idle_pose({"headX": 4}, {"trackingWeight": -1})["headX"] == 0
    assert compose_idle_pose({"headX": 4}, {"trackingWeight": 2})["headX"] == 4


@pytest.mark.parametrize("options", [
    {"name": "", "duration": 1, "weight": 1},
    {"name": "bad", "duration": 0, "weight": 1},
    {"name": "bad", "duration": 1, "weight": -1},
    {"name": "bad", "duration": 1, "weight": 1, "sample": 1},
])
def test_invalid_clip_records_reject(options):
    with pytest.raises(IdleMotionError):
        IdleClip(**options)
