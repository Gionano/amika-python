"""Recorded loop fades, independent ownership and lifecycle fallback fixtures."""

from dataclasses import replace
from threading import Thread

import pytest

from amika.avatar.authored_motion_tracks import AuthoredMotionError, AuthoredMotionTracks
from amika.avatar.native_motion import MotionTracks, ParameterRange, parse_motion


PARAMETERS = {"angle": ParameterRange(-30, 30, 0), "idle": ParameterRange(-30, 30, 0)}


def clip(value, *, parameter="angle", parameters=None):
    return parse_motion({"Version": 3, "FadeInTime": 0, "FadeOutTime": 0,
        "Meta": {"Duration": 1, "Fps": 30, "Loop": False, "CurveCount": 1,
                 "TotalSegmentCount": 1, "TotalPointCount": 2},
        "Curves": [{"Target": "Parameter", "Id": parameter,
                    "Segments": [0, value, 0, 1, value]}]},
        PARAMETERS if parameters is None else parameters)


def tracks():
    return MotionTracks(PARAMETERS, loop_behavior="v2")


def test_recorded_fades_are_immutable_overrides_and_metadata_does_not_select_looping():
    idle, talking = clip(10, parameter="idle"), clip(20)
    owner = AuthoredMotionTracks(idle, talking)
    assert owner.idle is not idle and owner.talking is not talking
    assert owner.idle.fade_in == .45
    assert owner.talking.fade_in == .3 and owner.talking.fade_out == .4
    assert idle.fade_in == talking.fade_in == talking.fade_out == 0
    assert not owner.idle.loop_metadata and not owner.talking.loop_metadata


def test_idle_and_talking_use_expected_half_fades_and_loop_without_restarting():
    motion = tracks()
    owner = AuthoredMotionTracks(clip(10, parameter="idle"), clip(20))
    initial = owner.update(motion, 0, speaking=True)
    assert initial.idle_token is not None and initial.talking_token is not None
    assert motion.loop_fade_in  # The caller's policy is not changed for foreign clips.
    owner.update(motion, .15, speaking=True)
    frame = motion.compose({}, .15)
    assert frame.values["angle"] == pytest.approx(10)
    owner.update(motion, .225, speaking=True)
    assert motion.compose({}, .225).values["idle"] == pytest.approx(5)
    final = owner.update(motion, 4, speaking=True)
    assert final.idle_token == initial.idle_token and final.talking_token == initial.talking_token
    assert motion.compose({}, 4).values == {"angle": 20, "idle": 10}


def test_stopping_talking_preserves_idle_and_repeated_updates_do_not_extend_tail():
    motion = tracks()
    owner = AuthoredMotionTracks(clip(10, parameter="idle"), clip(20))
    initial = owner.update(motion, 0, speaking=True)
    owner.update(motion, .5, speaking=True)
    assert motion.compose({}, .5).values["angle"] == 20
    state = owner.update(motion, .5, speaking=False)
    assert state.stopping and state.talking_token is None
    state = owner.update(motion, .7, speaking=False)
    assert state.stopping
    assert motion.compose({}, .7).values["angle"] == pytest.approx(10)
    state = owner.update(motion, .91, speaking=False)
    assert not state.stopping and motion.is_finished("action", .91)
    assert state.idle_token == initial.idle_token
    assert motion.compose({}, .91).values == {"angle": 0, "idle": 10}


def test_resuming_waits_for_stop_tail_then_restarts_with_a_new_owned_loop():
    motion = tracks()
    owner = AuthoredMotionTracks(clip(10, parameter="idle"), clip(20))
    initial = owner.update(motion, 0, speaking=True)
    owner.update(motion, .5, speaking=False)
    assert owner.update(motion, .6, speaking=True).stopping
    restarted = owner.update(motion, .91, speaking=True)
    assert restarted.talking_token is not None and restarted.talking_token != initial.talking_token
    assert restarted.idle_token == initial.idle_token
    assert motion.compose({}, .91).values["angle"] == 0
    owner.update(motion, 1.06, speaking=True)
    assert motion.compose({}, 1.06).values["angle"] == pytest.approx(10)


def test_bank_mode_stops_owned_talking_and_never_stops_recorded_idle():
    motion = tracks()
    owner = AuthoredMotionTracks(clip(10, parameter="idle"), clip(20))
    initial = owner.update(motion, 0, speaking=True)
    state = owner.update(motion, .5, speaking=True, bank_enabled=True)
    assert state.stopping and state.idle_token == initial.idle_token
    state = owner.update(motion, 1, speaking=True, bank_enabled=True)
    assert state.talking_token is None and motion.is_finished("action", 1)
    state = owner.update(motion, 1.1, speaking=True, bank_enabled=False)
    assert state.talking_token is not None and state.talking_token != initial.talking_token
    assert state.idle_token == initial.idle_token


def test_missing_talking_motion_keeps_idle_and_missing_idle_preserves_pose_fallback():
    motion = tracks()
    owner = AuthoredMotionTracks(clip(10, parameter="idle"))
    state = owner.update(motion, 0, speaking=True)
    assert state.idle_token is not None and state.talking_token is None
    assert motion.is_finished("action", 0)
    assert motion.compose({}, .5).values == {"angle": 0, "idle": 10}
    motion = tracks()
    owner = AuthoredMotionTracks(talking=clip(20))
    state = owner.update(motion, 0, speaking=True)
    assert state.idle_token is None and state.talking_token is not None
    assert owner.idle is None and motion.is_finished("idle", 0)


def test_empty_model_motion_catalogue_does_not_create_any_recorded_track():
    motion = tracks()
    owner = AuthoredMotionTracks()
    state = owner.update(motion, 0, speaking=True)
    assert state.idle_token is state.talking_token is None
    assert motion.is_finished("idle", 0) and motion.is_finished("action", 0)
    assert motion.compose({}, 1).values == {"angle": 0, "idle": 0}


def test_finished_idle_restarts_after_external_stop_tail_without_double_composition():
    motion = tracks()
    owner = AuthoredMotionTracks(clip(10, parameter="idle"))
    initial = owner.update(motion, 0)
    motion.cancel(initial.idle_token, .5, fade_out=.4)
    assert owner.update(motion, .6).idle_token is None
    restarted = owner.update(motion, .91)
    assert restarted.idle_token is not None and restarted.idle_token != initial.idle_token
    assert motion.compose({}, .91).values["idle"] == 0


def test_foreign_action_owner_survives_late_speech_and_bank_transitions():
    motion = tracks()
    owner = AuthoredMotionTracks(clip(10, parameter="idle"), clip(20))
    initial = owner.update(motion, 0, speaking=True)
    foreign = motion.start_action(clip(25), .5, loop=True)
    assert foreign != initial.talking_token
    state = owner.update(motion, .6, speaking=False, bank_enabled=True)
    assert state.talking_token is None
    assert motion.current_token("action", .6) == foreign
    owner.update(motion, 2, speaking=True, bank_enabled=False)
    assert motion.current_token("action", 2) == foreign
    assert motion.compose({}, 2).values["angle"] == 25


def test_foreign_idle_loop_is_not_replaced_until_its_track_finishes():
    motion = tracks()
    foreign = motion.start_idle(clip(7, parameter="idle"), 0)
    owner = AuthoredMotionTracks(clip(10, parameter="idle"))
    assert owner.update(motion, 0).idle_token == foreign
    motion.cancel(foreign, .5, fade_out=0)
    assert owner.update(motion, .5).idle_token != foreign


def test_foreign_action_keeps_its_loop_fade_policy_when_recorded_idle_starts():
    motion, baseline = tracks(), tracks()
    foreign_clip = replace(clip(20), fade_in=1)
    foreign = motion.start_action(foreign_clip, 0, loop=True)
    baseline.start_action(foreign_clip, 0, loop=True)
    owner = AuthoredMotionTracks(clip(10, parameter="idle"))
    motion.compose({}, .5)
    baseline.compose({}, .5)
    owner.update(motion, .5)
    for now in (2, 2.1, 3, 3.2):
        owner.update(motion, now)
        assert motion.compose({}, now).values["angle"] == pytest.approx(
            baseline.compose({}, now).values["angle"])
        assert motion.current_token("action", now) == foreign
    assert motion.loop_fade_in


def test_invalid_talking_catalogue_cannot_start_valid_idle_or_change_loop_policy():
    foreign = dict(PARAMETERS)
    foreign["angle"] = ParameterRange(-1, 1, 0)
    owner = AuthoredMotionTracks(clip(10, parameter="idle"), clip(.5, parameters=foreign))
    motion = tracks()
    with pytest.raises(AuthoredMotionError, match="catalogues"):
        owner.update(motion, 0, speaking=True)
    assert motion.current_token("idle", 0) is None and motion.current_token("action", 0) is None
    assert motion.loop_fade_in


@pytest.mark.parametrize("idle,talking", [(object(), None), (None, {}), (1, clip(20))])
def test_unadmitted_recorded_clips_fail_before_binding(idle, talking):
    with pytest.raises(AuthoredMotionError, match="admitted"):
        AuthoredMotionTracks(idle, talking)


@pytest.mark.parametrize("now,options", [(True, {}), (float("nan"), {}),
    (float("inf"), {}), (-1, {}), (10**1000, {}), (.1, {"speaking": 1}),
    (.1, {"bank_enabled": None})])
def test_invalid_clock_and_flags_do_not_mutate_or_bind_any_track(now, options):
    owner = AuthoredMotionTracks(clip(10, parameter="idle"), clip(20))
    motion = tracks()
    with pytest.raises(AuthoredMotionError):
        owner.update(motion, now, **options)
    assert motion.current_token("idle", 0) is None and motion.loop_fade_in
    assert owner.update(motion, 0).idle_token is not None


def test_backwards_clock_and_model_replacement_leave_original_owners_intact():
    owner = AuthoredMotionTracks(clip(10, parameter="idle"), clip(20))
    motion = tracks()
    state = owner.update(motion, .5, speaking=True)
    with pytest.raises(AuthoredMotionError, match="monotonic"):
        owner.update(motion, .4)
    other = tracks()
    with pytest.raises(AuthoredMotionError, match="another model"):
        owner.update(other, .6)
    assert other.current_token("idle", 0) is None
    assert motion.current_token("idle", .5) == state.idle_token
    assert motion.current_token("action", .5) == state.talking_token


def test_cross_thread_lifecycle_update_is_rejected_before_track_mutation():
    owner = AuthoredMotionTracks(clip(10, parameter="idle"))
    motion = tracks()
    failures = []

    def run():
        try:
            owner.update(motion, 0)
        except AuthoredMotionError as error:
            failures.append(error)

    thread = Thread(target=run)
    thread.start()
    thread.join(1)
    assert not thread.is_alive() and len(failures) == 1
    assert motion.current_token("idle", 0) is None
    assert owner.update(motion, 0).idle_token is not None


def test_curve_specific_fade_override_is_preserved_when_recorded_global_fade_changes():
    original = clip(10, parameter="idle")
    original = replace(original, curves=(replace(original.curves[0], fade_in=0),))
    owner = AuthoredMotionTracks(original)
    motion = tracks()
    owner.update(motion, 0)
    assert motion.compose({}, 0).values["idle"] == 10
