"""Deterministic speech-clock, authored gesture and cue ownership regressions."""

import math
from types import MappingProxyType

import pytest

import amika.avatar.speech_motion as speech_module

from amika.avatar.speech_motion import (
    BODY_KEYS,
    FACE_KEYS,
    GESTURES,
    MAX_CUES,
    MAX_ENVELOPE,
    MAX_EVENTS,
    MAX_TOTAL_ENVELOPE,
    MOTION_PROFILES,
    POSE_KEYS,
    SpeechMotionController,
    SpeechMotionError,
    analyze_speech_rhythm,
    baseline_pose,
    energy_at,
    validate_speech_cue,
)


def cue(speech_id="a", start=0, end=3, *, emotion="netral", envelope=None, events=None, **metadata):
    return {"speechId": speech_id, "startAt": start, "endAt": end, "emotion": emotion,
        "rhythm": {"step": .02, "envelope": [1] * math.ceil((end - start) / .02) if envelope is None else envelope,
            "events": [{"time": 0, "kind": "onset", "strength": 1}] if events is None else events}, **metadata}


def controller(**options):
    return SpeechMotionController(random_source=lambda: .1, **options)


def render_until(motion, end, rate=120):
    frame = motion.update(0, 0)
    for index in range(1, round(end * rate) + 1):
        frame = motion.update(index / rate, 1 / rate)
    return frame


def test_authored_neutral_single_nod_uses_delayed_body_and_leading_gaze():
    motion = controller()
    assert motion.queue(cue(end=1))
    gesture = motion.cues[0]["gestures"][0]
    assert (gesture.kind, gesture.start, gesture.side) == ("singleNod", 0, -1)
    assert gesture.duration == pytest.approx(1.01)
    face_peak = gesture.sample(.48 * 1.01)
    assert [face_peak[key] for key in FACE_KEYS[:3]] == pytest.approx([-3, -9, -2])
    body_peak = gesture.sample(.12 + .48 * (.89))
    assert [body_peak[key] for key in BODY_KEYS] == pytest.approx([-.6, -.8, -.2])
    gaze_peak = gesture.sample(.48 * 1.01 - .08)
    assert [gaze_peak[key] for key in ("eyeX", "eyeY")] == pytest.approx([-.06, -.18])


def test_gains_are_speech_specific_and_applied_before_smoothing():
    motion = controller(smoothing_ms=40)
    motion.queue(cue(end=1))
    frame = render_until(motion, .5)
    assert frame["headY"] < -25  # Authored -9 peak, gain 3.5.
    assert frame["bodyY"] < -1.8  # Authored -.8 peak, gain 3.
    assert -.2 < frame["eyeY"] < -.1
    assert 0 < frame["browL"] < .11


@pytest.mark.parametrize("rate", [30, 60])
def test_120_hz_midpoint_smoothing_preserves_regular_frame_rate_trajectory(rate):
    fine, compared = controller(), controller()
    fine.queue(cue(end=4))
    compared.queue(cue(end=4))
    expected, observed = render_until(fine, 3, 120), render_until(compared, 3, rate)
    for key in POSE_KEYS:
        assert observed[key] == pytest.approx(expected[key], abs=1e-12)


def test_repeated_active_playback_time_freezes_pose_even_with_render_delta():
    motion = controller()
    motion.queue(cue())
    before = render_until(motion, .5)
    for _ in range(100):
        after = motion.update(.5, 1 / 30)
    assert {key: after[key] for key in POSE_KEYS} == {key: before[key] for key in POSE_KEYS}


def test_repeated_time_outside_voice_boundary_settles_with_explicit_delta():
    motion = controller()
    motion.queue(cue(end=.6))
    render_until(motion, .6)
    before = dict(motion.pose)
    frame = motion.update(.6, .1)
    assert not frame["active"] and frame["energy"] == 0
    assert abs(frame["headY"]) < abs(before["headY"])


def test_inferred_delta_initializes_without_jumping_then_tracks_audio_clock():
    motion = controller()
    motion.queue(cue(start=10, end=12))
    assert {key: motion.update(10)[key] for key in POSE_KEYS} == baseline_pose()
    assert motion.update(10.1)["headY"] != 0


def test_voice_end_is_exclusive_and_final_pause_has_no_emotion_cue():
    motion = controller()
    motion.queue(cue(start=1, end=2, emotion="sayang", stage="deep", segmentId=2, partId="a:deep"))
    assert not motion.update(.9, .02)["active"]
    voiced = motion.update(1.9, .02)
    assert voiced["emotion"] == "sayang" and voiced["cue"]["stage"] == "deep"
    assert voiced["cue"]["segmentId"] == 2 and voiced["cue"]["partId"] == "a:deep"
    pause = motion.update(2, .1)
    assert not pause["active"] and pause["emotion"] == "netral" and pause["cue"] is None
    assert motion.cues == ()


def test_same_speech_segment_reuses_exact_unfinished_gesture_after_prior_cue_expires():
    split, whole = controller(), controller()
    split.queue(cue(end=.6))
    whole.queue(cue(end=1.2))
    for index in range(73):
        now = index / 120
        split.update(now, 0 if not index else 1 / 120)
        whole.update(now, 0 if not index else 1 / 120)
    first_gesture = split.last_speech_gesture
    assert not split.cues
    assert split.queue(cue(start=.6, end=1.2, segmentId=1))
    assert split.cues[0]["gestures"][0] is first_gesture
    for index in range(73, 145):
        now = index / 120
        observed, expected = split.update(now, 1 / 120), whole.update(now, 1 / 120)
        for key in POSE_KEYS:
            assert observed[key] == pytest.approx(expected[key], abs=1e-12)


def test_cancel_pending_other_speech_keeps_active_trajectory_and_pose():
    expected, actual = controller(), controller()
    for motion in (expected, actual):
        motion.queue(cue(end=3))
        render_until(motion, .5)
    actual.queue(cue("pending", start=5, end=8))
    active = actual.cues[0]
    pose = dict(actual.pose)
    actual.cancel("pending")
    assert actual.cues == (active,) and actual.pose == pose
    for index in range(61, 181):
        now = index / 120
        observed, desired = actual.update(now, 1 / 120), expected.update(now, 1 / 120)
        assert {key: observed[key] for key in POSE_KEYS} == pytest.approx({key: desired[key] for key in POSE_KEYS})


def test_unknown_cancel_is_noop_and_reset_allows_replacement_clock():
    motion = controller()
    motion.queue(cue())
    render_until(motion, .5)
    before = motion.cues, dict(motion.pose), motion.last_gesture_end
    motion.cancel("unknown")
    assert (motion.cues, motion.pose, motion.last_gesture_end) == before
    motion.reset()
    assert motion.cues == () and motion.pose == baseline_pose()
    assert motion.last_kind is None and motion.last_time is None
    assert motion.update(0)["active"] is False


def test_next_speech_resets_pose_origins_but_preserves_global_spacing_and_kind():
    motion = controller()
    motion.queue(cue(end=1))
    first = motion.cues[0]["gestures"][0]
    motion.queue(cue("b", start=.6, end=1))
    second = motion.cues[1]
    assert second["bodyStart"] == dict.fromkeys(BODY_KEYS, 0)
    assert second["faceStart"] == dict.fromkeys(FACE_KEYS, 0)
    assert not second["gestures"]
    assert motion.last_gesture_end == first.start + first.duration
    assert motion.last_kind == "singleNod"


def test_duplicate_speech_and_start_rejects_even_when_segment_identity_differs():
    motion = controller()
    assert motion.queue(cue(segmentId=1))
    before = motion.cues, motion.last_speech_gesture
    assert not motion.queue(cue(segmentId=2, emotion="sedih"))
    assert (motion.cues, motion.last_speech_gesture) == before


def test_output_cue_and_nested_rhythm_are_owned_immutable_snapshots():
    source = cue(stage="surface")
    motion = controller()
    assert motion.queue(source)
    source["emotion"], source["stage"] = "marah", "deep"
    source["rhythm"]["envelope"][0] = 0
    source["rhythm"]["events"][0]["strength"] = 0
    frame = motion.update(0, 0)
    assert frame["emotion"] == "netral" and frame["cue"]["stage"] == "surface"
    assert frame["energy"] == 1 and frame["cue"]["rhythm"]["events"][0]["strength"] == 1
    with pytest.raises(TypeError):
        frame["cue"]["emotion"] = "sedih"
    with pytest.raises(TypeError):
        frame["cue"]["rhythm"]["events"][0]["time"] = 2
    frame["headX"] = 999
    assert motion.pose["headX"] != 999


def test_sustained_flat_voice_still_schedules_varied_authored_gestures():
    motion = controller()
    assert motion.queue(cue(end=5, events=[]))
    gestures = motion.cues[0]["gestures"]
    assert len(gestures) >= 3
    assert all(left.kind != right.kind for left, right in zip(gestures, gestures[1:]))
    assert all(right.start >= left.start + left.duration + .04 for left, right in zip(gestures, gestures[1:]))


@pytest.mark.parametrize("emotion", list(MOTION_PROFILES))
def test_emotion_profiles_keep_authored_poses_finite_and_bounded(emotion):
    motion = controller()
    assert motion.queue(cue(emotion=emotion))
    frame = render_until(motion, 1)
    assert frame["emotion"] == emotion
    assert all(math.isfinite(frame[key]) and abs(frame[key]) < 100 for key in POSE_KEYS)


@pytest.mark.parametrize("pick,kind", [(0, "singleNod"), (.34, "doubleNod"), (.45, "leftTilt"), (.62, "rightTilt"), (.78, "glance"), (.9, "recenterLean")])
def test_each_gesture_has_authored_face_and_body_frames(pick, kind):
    motion = SpeechMotionController(random_source=lambda: pick)
    assert motion.queue(cue(end=.5))
    gesture = motion.cues[0]["gestures"][0]
    assert gesture.kind == kind and kind in GESTURES
    assert len(gesture.body_frames) == (7 if kind == "doubleNod" else 5)
    assert set(gesture.sample(.3)) == set(POSE_KEYS)
    assert any(gesture.sample(.3)[key] != 0 for key in BODY_KEYS)


@pytest.mark.parametrize("options", [{"frequency": 0}, {}])
def test_disabled_motion_preserves_active_speech_metadata(options):
    motion = controller(**options)
    motion.queue(cue())
    frame = motion.update(.5, .1, enabled=False)
    assert frame["active"] and frame["energy"] == 1
    assert frame["gesture"] is None
    assert {key: frame[key] for key in POSE_KEYS} == baseline_pose()


def test_strength_zero_decays_existing_pose_without_reauthoring_gesture():
    motion = controller()
    motion.queue(cue())
    render_until(motion, .5)
    gesture = motion.last_speech_gesture
    before = abs(motion.pose["headY"])
    frame = motion.update(.6, .1, strength=0)
    assert abs(frame["headY"]) < before and motion.last_speech_gesture is gesture


def test_analyzer_multichannel_rms_and_last_partial_bin_use_actual_sample_count():
    rhythm = analyze_speech_rhythm([[1, 1, 0, 0, .5], [0, 0, 0, 0, .5]], 100)
    assert isinstance(rhythm, MappingProxyType)
    assert rhythm["step"] == .02
    assert rhythm["envelope"] == pytest.approx((1, 0, math.sqrt(.5)))
    assert rhythm["events"][0] == {"time": 0, "kind": "onset", "strength": 1}


def test_analyzer_preserves_single_onset_and_pause_after_silence():
    samples = [1] * 2 + [0] * 30 + [1] * 2
    rhythm = analyze_speech_rhythm([samples], 100)
    onsets = [event for event in rhythm["events"] if event["kind"] == "onset"]
    pauses = [event for event in rhythm["events"] if event["kind"] == "pause"]
    assert len(onsets) == 1
    assert pauses == [{"time": .18, "kind": "pause", "strength": .35}]


def test_analyzer_half_up_sample_rounding_and_flat_envelope_without_emphasis():
    rhythm = analyze_speech_rhythm([[1] * 10], 125)
    assert len(rhythm["envelope"]) == 4  # 2.5 samples rounds to 3.
    assert [event["kind"] for event in rhythm["events"]] == ["onset"]


def test_analyzer_near_silence_and_empty_pcm_produce_no_events():
    quiet = analyze_speech_rhythm([[.001] * 30], 100)
    assert set(quiet["envelope"]) == {0} and quiet["events"] == ()
    empty = analyze_speech_rhythm([[]], 100)
    assert empty["envelope"] == () and empty["events"] == ()


def test_analyzer_dense_events_cannot_return_rhythm_exceeding_cue_admission():
    samples = ([1] + [0] * 14) * 12_000
    with pytest.raises(SpeechMotionError, match="event budget"):
        analyze_speech_rhythm([samples], 50)


def test_energy_interpolates_last_bin_to_zero_and_negative_time_has_no_voice():
    rhythm = {"step": .02, "envelope": [1]}
    assert energy_at(rhythm, -.01) == 0
    assert energy_at(rhythm, .01) == .5
    assert energy_at(rhythm, .02) == 0


@pytest.mark.parametrize("source", [None, {}, cue(start=-1), cue(end=0), cue(speech_id=""), cue(speech_id="x\x00"),
    cue(envelope=[]), cue(envelope=[float("nan")]), cue(envelope=[-1]), cue(envelope=[2]),
    cue(events=[{"time": float("inf")}]), cue(events=[{"time": 0, "strength": True}]),
    {**cue(), "rhythm": {"step": 0, "envelope": [1]}},
    {**cue(), "rhythm": {"step": 1e-310, "envelope": [1]}},
    cue(events=[{}] * (MAX_EVENTS + 1)), cue(envelope=[0] * (MAX_ENVELOPE + 1)),
    {**cue(), "extra": []}, {**cue(), "gestures": "injected"}, {**cue(), "startAt": True}])
def test_invalid_queue_rejects_before_controller_mutation(source):
    motion = controller()
    assert not motion.queue(source)
    assert motion.cues == () and motion.pose == baseline_pose()
    assert motion.last_speech_id is None and motion.last_gesture_end == -math.inf


def test_preflight_reports_invalid_input_without_changing_controller():
    with pytest.raises(SpeechMotionError):
        validate_speech_cue(cue(envelope=[]))
    result = validate_speech_cue(cue(emotion="unknown", stage="surface"))
    assert result["emotion"] == "netral" and result["stage"] == "surface"


def test_queue_count_and_aggregate_envelope_budgets():
    motion = controller(frequency=0)
    for index in range(MAX_CUES):
        assert motion.queue(cue(str(index), start=index, end=index + 1, envelope=[0]))
    assert not motion.queue(cue("overflow", start=200, end=201, envelope=[0]))
    large = controller(frequency=0)
    bins = MAX_TOTAL_ENVELOPE // 2
    assert large.queue(cue("one", end=3600, envelope=[0] * bins))
    assert large.queue(cue("two", end=3600, envelope=[0] * bins))
    assert not large.queue(cue("three", envelope=[0]))


def test_carried_tail_counts_against_aggregate_gesture_budget(monkeypatch):
    motion = controller()
    assert motion.queue(cue(end=.6))
    before = motion.cues, motion.last_speech_gesture
    monkeypatch.setattr(speech_module, "MAX_TOTAL_GESTURES", 1)
    assert not motion.queue(cue(start=.6, end=.8, envelope=[0], events=[]))
    assert (motion.cues, motion.last_speech_gesture) == before


@pytest.mark.parametrize("random_value", [float("nan"), float("inf"), -1, 2, True, "x"])
def test_bad_injected_randomness_cannot_partially_publish_a_cue(random_value):
    motion = SpeechMotionController(random_source=lambda: random_value)
    with pytest.raises(SpeechMotionError):
        motion.queue(cue())
    assert motion.cues == () and motion.last_kind is None and motion.last_speech_id is None


def test_random_failure_after_an_authored_gesture_keeps_existing_state():
    values = iter([.1, .1, .1, float("nan")])
    motion = SpeechMotionController(random_source=lambda: next(values))
    with pytest.raises(SpeechMotionError):
        motion.queue(cue(end=3))
    assert motion.cues == () and motion.last_body_pose == dict.fromkeys(BODY_KEYS, 0)


@pytest.mark.parametrize("now,delta,options", [(-1, 0, {}), (float("nan"), 0, {}), (0, -.1, {}),
    (0, float("inf"), {}), (0, True, {}), (0, 0, {"enabled": 1}), (0, 0, {"strength": float("nan")})])
def test_invalid_update_cannot_advance_clock_or_pose(now, delta, options):
    motion = controller()
    motion.queue(cue())
    before = motion.cues
    with pytest.raises(SpeechMotionError):
        motion.update(now, delta, **options)
    assert motion.last_time is None and motion.pose == baseline_pose() and motion.cues == before


def test_backwards_clock_requires_explicit_reset():
    motion = controller()
    motion.update(2, 0)
    with pytest.raises(SpeechMotionError):
        motion.update(1, .1)
    assert motion.last_time == 2


@pytest.mark.parametrize("channels,rate", [([], 100), ([[0], []], 100), ([[float("nan")]], 100),
    ([[True]], 100), ([[0]], 0), ([[0]], float("inf")), ([[0]], True), ([[0]], 1e-310),
    ([[0]] * 9, 100), ("invalid", 100)])
def test_analyzer_admits_numeric_shapes_and_budgets_before_returning(channels, rate):
    with pytest.raises(SpeechMotionError):
        analyze_speech_rhythm(channels, rate)
