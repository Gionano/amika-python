"""Consumed-PCM and stale-owner regressions without device access."""

from dataclasses import FrozenInstanceError, replace
from threading import Thread

import pytest

from amika.audio.clock import PlaybackClock, PlaybackResult
from amika.avatar.playback_motion import PlaybackMotionBridge, PlaybackMotionError
from amika.avatar.speech_motion import SpeechMotionController


class ControllerFixture:
    def __init__(self, *, accepted=True, fail_cancel=False, fail_reset=False):
        self.queued = []
        self.cancelled = []
        self.resets = 0
        self.accepted = accepted
        self.fail_cancel = fail_cancel
        self.fail_reset = fail_reset

    def queue(self, cue):
        self.queued.append(cue)
        return self.accepted

    def cancel(self, speech_id=None):
        self.cancelled.append(speech_id)
        if self.fail_cancel:
            raise RuntimeError("fixture cancellation failure")

    def reset(self):
        self.resets += 1
        if self.fail_reset:
            raise RuntimeError("fixture reset failure")


def metadata(**changes):
    return {"emotion": "sedih", "stage": "deep", "partId": "part", "register": "intimate",
        "rhythm": {"step": .02, "envelope": [.8] * 50,
            "events": [{"time": 0, "kind": "onset", "strength": .8}]}, **changes}


def token(clock, *, speech="speech", segment="segment", voice_frames=1000, before=200, after=200):
    return clock.begin("turn", speech, segment, sample_rate=1000,
        voice_frames=voice_frames, pause_before_ms=before, pause_after_ms=after)


def begin(bridge, clock, owner, *, cue=None, wall=10, session=1):
    return bridge.begin(clock, owner, metadata() if cue is None else cue,
        model_session=session, wall_time=wall)


def sample(bridge, clock, owner=None, *, wall=10, session=1):
    return bridge.sample(clock, owner, model_session=session, wall_time=wall)


def finish(bridge, clock, result, *, wall=10, session=1):
    return bridge.finish(clock, result, model_session=session, wall_time=wall)


def acknowledged(clock, owner):
    clock.generation_ended(owner)
    clock.advance(owner, clock.total_frames, drained=True)
    return clock.acknowledge(owner)


def test_device_start_excludes_pre_pause_and_repaint_cannot_queue_twice():
    speech, banks, clock = ControllerFixture(), ControllerFixture(), PlaybackClock()
    bridge = PlaybackMotionBridge(speech, banks)
    owner = token(clock)
    assert begin(bridge, clock, owner)
    assert not speech.queued and not banks.queued
    clock.generation_ended(owner)
    for frames in (0, 100, 200):
        clock.advance(owner, frames)
        frame = sample(bridge, clock, owner)
        assert not frame.speaking and frame.time == frame.voice_position == 0
        assert not speech.queued and not banks.queued
    clock.advance(owner, 201)
    first = sample(bridge, clock, owner)
    assert first.speaking and first.voice_position == first.time == .001
    assert len(speech.queued) == len(banks.queued) == 1
    assert sample(bridge, clock, owner) == first
    assert len(speech.queued) == 1
    assert speech.queued[0]["turnId"] == "turn"
    assert speech.queued[0]["segmentId"] == "segment"
    assert speech.queued[0]["startAt"] == 0
    assert speech.queued[0]["endAt"] == 1
    with pytest.raises(FrozenInstanceError):
        first.speaking = False


def test_final_pause_freezes_voice_and_only_external_drain_result_releases_owner():
    speech, clock = ControllerFixture(), PlaybackClock()
    bridge = PlaybackMotionBridge(speech)
    owner = token(clock)
    begin(bridge, clock, owner)
    clock.generation_ended(owner)
    clock.advance(owner, 700)
    assert sample(bridge, clock, owner).voice_position == .5
    clock.advance(owner, 1200, drained=True)
    final_voice = sample(bridge, clock, owner, wall=12)
    assert final_voice.time == 1 and not final_voice.speaking
    assert clock.acknowledge(owner) is None
    assert not finish(bridge, clock, PlaybackResult(owner, True, "played"), wall=12)
    clock.advance(owner, 1300)
    assert sample(bridge, clock, owner, wall=20).time == 1
    assert bridge.identity == owner
    clock.advance(owner, 1400, drained=True)
    result = clock.acknowledge(owner)
    assert result.played
    assert finish(bridge, clock, result, wall=20)
    tail = sample(bridge, clock, wall=20.3)
    assert tail.time == pytest.approx(1.3)
    assert tail.voice_position == 0 and not tail.speaking and tail.identity is None
    assert not speech.cancelled
    assert not finish(bridge, clock, result, wall=20.3)


def test_generation_and_decoding_cannot_acknowledge_or_start_motion(monkeypatch):
    speech, clock = ControllerFixture(), PlaybackClock()
    bridge = PlaybackMotionBridge(speech)
    owner = token(clock)
    begin(bridge, clock, owner)
    clock.generation_ended(owner)
    monkeypatch.setattr(clock, "acknowledge", lambda *_: pytest.fail("bridge attempted acknowledgment"))
    assert sample(bridge, clock, owner, wall=100).voice_position == 0
    assert not finish(bridge, clock, PlaybackResult(owner, True, "played"), wall=100)
    assert not speech.queued and bridge.identity == owner


def test_deferred_cue_retains_owned_metadata_after_caller_edits():
    speech, clock = ControllerFixture(), PlaybackClock()
    bridge = PlaybackMotionBridge(speech)
    owner, cue = token(clock), metadata()
    begin(bridge, clock, owner, cue=cue)
    cue["emotion"] = "marah"
    cue["rhythm"]["envelope"][0] = 0
    cue["rhythm"]["events"][0]["strength"] = 0
    clock.advance(owner, 300)
    sample(bridge, clock, owner)
    stored = speech.queued[0]
    assert stored["emotion"] == "sedih"
    assert stored["rhythm"]["envelope"][0] == .8
    assert stored["rhythm"]["events"][0]["strength"] == .8
    with pytest.raises(TypeError):
        stored["rhythm"]["events"][0]["strength"] = 0


@pytest.mark.parametrize("changes", [{"speechId": "other"}, {"turnId": "other"},
    {"segmentId": "other"}, {"startAt": 1}, {"endAt": 2}, {"startAt": False},
    {"rhythm": {"step": .02, "envelope": [float("nan")]}}, {"secret": "excluded"}])
def test_rejected_metadata_preserves_existing_controller_and_owner(changes):
    speech, banks, clock = ControllerFixture(), ControllerFixture(), PlaybackClock()
    bridge = PlaybackMotionBridge(speech, banks)
    owner = token(clock)
    with pytest.raises(PlaybackMotionError):
        begin(bridge, clock, owner, cue=metadata(**changes))
    assert bridge.identity is None
    assert not speech.queued and not speech.cancelled and not banks.cancelled
    assert begin(bridge, clock, owner)


@pytest.mark.parametrize("reason,muted", [("typing", False), ("ptt", False),
    ("device_failed", False), ("mute", True)])
def test_cancellation_fences_stale_callbacks_with_reused_identifiers(reason, muted):
    speech, banks, clock = ControllerFixture(), ControllerFixture(), PlaybackClock()
    bridge = PlaybackMotionBridge(speech, banks)
    old = token(clock)
    begin(bridge, clock, old)
    clock.advance(old, 500)
    sample(bridge, clock, old)
    cancelled = clock.invalidate(reason, muted=muted)
    assert finish(bridge, clock, cancelled)
    assert speech.cancelled == banks.cancelled == ["speech"]
    new = token(clock)
    assert begin(bridge, clock, new, wall=11)
    clock.advance(new, 500)
    assert sample(bridge, clock, old, wall=1) is None
    assert not finish(bridge, clock, cancelled, wall=1)
    assert not begin(bridge, clock, old, wall=11)
    assert not bridge.cancel(clock, old, model_session=1, wall_time=1)
    assert sample(bridge, clock, new, wall=11).speaking
    assert bridge.identity == new and len(speech.queued) == 2
    assert speech.cancelled == ["speech"]


def test_polling_observes_invalidation_before_finished_signal_and_does_not_revive():
    speech, clock = ControllerFixture(), PlaybackClock()
    bridge = PlaybackMotionBridge(speech)
    owner = token(clock)
    begin(bridge, clock, owner)
    clock.advance(owner, 500)
    sample(bridge, clock, owner)
    result = clock.invalidate("device_failed")
    assert not sample(bridge, clock, owner).speaking
    assert bridge.identity is None and speech.cancelled == ["speech"]
    assert not finish(bridge, clock, result)
    assert not begin(bridge, clock, owner)


def test_matching_token_from_foreign_clock_cannot_sample_cancel_or_finish():
    speech, clock, foreign = ControllerFixture(), PlaybackClock(), PlaybackClock()
    bridge = PlaybackMotionBridge(speech)
    owner, foreign_owner = token(clock), token(foreign)
    assert owner == foreign_owner
    begin(bridge, clock, owner)
    foreign.advance(foreign_owner, 500)
    assert sample(bridge, foreign, foreign_owner) is None
    assert not begin(bridge, foreign, foreign_owner)
    assert not bridge.cancel(foreign, foreign_owner, model_session=1, wall_time=10)
    result = acknowledged(foreign, foreign_owner)
    assert not finish(bridge, foreign, result)
    assert bridge.identity == owner and not speech.queued and not speech.cancelled


def test_same_speech_segments_preserve_actual_gesture_tail_after_acknowledgment():
    speech, clock = SpeechMotionController(random_source=lambda: 0), PlaybackClock()
    bridge = PlaybackMotionBridge(speech)
    first = token(clock, voice_frames=400, before=0, after=0)
    begin(bridge, clock, first)
    clock.advance(first, 100)
    first_sample = sample(bridge, clock, first)
    first_pose = speech.update(first_sample.time, .1)
    gesture = first_pose["cue"]["gestures"][0]
    assert gesture.start == 0 and gesture.duration > .4
    result = acknowledged(clock, first)
    assert finish(bridge, clock, result)
    speech.update(.4, .1)
    second = token(clock, segment="next", voice_frames=400, before=0, after=0)
    assert begin(bridge, clock, second)
    clock.advance(second, 1)
    second_sample = sample(bridge, clock, second)
    assert second_sample.time == pytest.approx(.401)
    second_pose = speech.update(second_sample.time, .001)
    assert second_pose["cue"]["gestures"][0] is gesture
    assert second_pose["cue"]["bodyStart"] == speech.last_body_pose


def test_new_speech_and_tail_gap_use_absolute_unvoiced_time_without_resetting_clock():
    speech, clock = ControllerFixture(), PlaybackClock()
    bridge = PlaybackMotionBridge(speech)
    first = token(clock)
    begin(bridge, clock, first)
    clock.advance(first, 300)
    sample(bridge, clock, first)
    finish(bridge, clock, acknowledged(clock, first))
    second = token(clock, speech="other", segment="next")
    assert begin(bridge, clock, second, wall=10.5)
    assert not sample(bridge, clock, second, wall=11).speaking
    assert sample(bridge, clock, second, wall=12).time == 1.5
    clock.advance(second, 300)
    assert sample(bridge, clock, second, wall=12).time == pytest.approx(1.6)
    assert speech.queued[-1]["startAt"] == 1.5
    assert speech.queued[-1]["speechId"] == "other"


def test_model_replacement_resets_and_fences_old_callbacks_and_same_generation():
    speech, banks, clock = ControllerFixture(), ControllerFixture(), PlaybackClock()
    bridge = PlaybackMotionBridge(speech, banks)
    owner = token(clock)
    begin(bridge, clock, owner)
    clock.advance(owner, 500)
    sample(bridge, clock, owner)
    bridge.switch_model(2, wall_time=11)
    assert speech.resets == banks.resets == 1
    assert sample(bridge, clock, owner, session=1, wall=1) is None
    assert not begin(bridge, clock, owner, session=1, wall=1)
    assert not begin(bridge, clock, owner, session=2, wall=11)
    cancelled = clock.invalidate("model_switch")
    assert not finish(bridge, clock, cancelled, session=1, wall=1)
    next_owner = token(clock, segment="next")
    assert begin(bridge, clock, next_owner, session=2, wall=11)
    assert bridge.identity == next_owner


def test_stale_success_after_replacement_cannot_release_or_cancel_new_owner():
    speech, clock = ControllerFixture(), PlaybackClock()
    bridge = PlaybackMotionBridge(speech)
    old = token(clock)
    begin(bridge, clock, old)
    old_result = acknowledged(clock, old)
    assert finish(bridge, clock, old_result)
    new = token(clock, segment="next")
    assert begin(bridge, clock, new, wall=11)
    assert not finish(bridge, clock, old_result, wall=1)
    assert bridge.identity == new and not speech.cancelled


def test_acknowledged_segment_not_seen_during_playback_does_not_queue_afterward():
    speech, clock = ControllerFixture(), PlaybackClock()
    bridge = PlaybackMotionBridge(speech)
    owner = token(clock)
    begin(bridge, clock, owner)
    result = acknowledged(clock, owner)
    assert not sample(bridge, clock, owner).speaking
    assert not speech.queued
    assert finish(bridge, clock, result)
    assert not speech.queued


def test_failed_result_without_clock_invalidation_cannot_cancel_acknowledged_tail():
    speech, clock = ControllerFixture(), PlaybackClock()
    bridge = PlaybackMotionBridge(speech)
    owner = token(clock)
    begin(bridge, clock, owner)
    clock.advance(owner, 500)
    sample(bridge, clock, owner)
    result = acknowledged(clock, owner)
    assert not finish(bridge, clock, PlaybackResult(owner, False, "device_failed"))
    assert bridge.identity == owner and not speech.cancelled
    assert finish(bridge, clock, result)


@pytest.mark.parametrize("speech_accepts,bank_accepts", [(False, True), (True, False)])
def test_component_rejection_retires_bridge_and_cancels_only_admitted_speech(speech_accepts, bank_accepts):
    speech = ControllerFixture(accepted=speech_accepts)
    banks = ControllerFixture(accepted=bank_accepts)
    clock, bridge = PlaybackClock(), PlaybackMotionBridge(speech, banks)
    owner = token(clock)
    begin(bridge, clock, owner)
    clock.advance(owner, 500)
    with pytest.raises(PlaybackMotionError, match="atomically"):
        sample(bridge, clock, owner)
    assert bridge.retired and speech.cancelled == banks.cancelled == ["speech"]
    with pytest.raises(PlaybackMotionError, match="retired"):
        sample(bridge, clock, owner)
    assert clock.current(owner)


def test_cancel_failure_attempts_both_owned_controllers_and_retires_bridge():
    speech, banks, clock = ControllerFixture(fail_cancel=True), ControllerFixture(), PlaybackClock()
    bridge = PlaybackMotionBridge(speech, banks)
    owner = token(clock)
    begin(bridge, clock, owner)
    with pytest.raises(PlaybackMotionError, match="cancel"):
        bridge.cancel(clock, owner, model_session=1, wall_time=10)
    assert bridge.retired and speech.cancelled == banks.cancelled == ["speech"]


def test_reset_failure_attempts_both_controllers_and_retires_bridge():
    speech, banks = ControllerFixture(fail_reset=True), ControllerFixture()
    bridge = PlaybackMotionBridge(speech, banks)
    with pytest.raises(PlaybackMotionError, match="reset"):
        bridge.switch_model(2, wall_time=10)
    assert bridge.retired and speech.resets == banks.resets == 1


@pytest.mark.parametrize("field,value", [("sample_rate", True), ("voice_frames", 0),
    ("before_frames", 401), ("after_frames", -1), ("processed_frames", -1),
    ("processed_frames", True), ("generation", True), ("mute_revision", False)])
def test_pcm_admission_is_bounded_before_controller_mutation(field, value):
    speech, clock = ControllerFixture(), PlaybackClock()
    bridge = PlaybackMotionBridge(speech)
    owner = token(clock)
    setattr(clock, field, value)
    with pytest.raises(PlaybackMotionError):
        begin(bridge, clock, owner)
    assert not speech.queued and not speech.cancelled and bridge.identity is None


def test_clock_shape_change_or_backward_consumption_does_not_publish_motion():
    speech, clock = ControllerFixture(), PlaybackClock()
    bridge = PlaybackMotionBridge(speech)
    owner = token(clock)
    begin(bridge, clock, owner)
    clock.advance(owner, 500)
    sample(bridge, clock, owner)
    clock.processed_frames = 499
    with pytest.raises(PlaybackMotionError, match="changed"):
        sample(bridge, clock, owner)
    clock.processed_frames = 500
    clock.after_frames = 100
    with pytest.raises(PlaybackMotionError, match="changed"):
        sample(bridge, clock, owner)
    assert len(speech.queued) == 1 and not speech.cancelled


@pytest.mark.parametrize("wall", [-1, float("nan"), float("inf"), True, 10**1000])
def test_invalid_wall_clock_preserves_current_owner(wall):
    speech, clock = ControllerFixture(), PlaybackClock()
    bridge = PlaybackMotionBridge(speech)
    owner = token(clock)
    begin(bridge, clock, owner)
    with pytest.raises(PlaybackMotionError):
        sample(bridge, clock, owner, wall=wall)
    assert bridge.identity == owner and not speech.queued


def test_cross_thread_access_is_rejected_before_queueing():
    speech, clock = ControllerFixture(), PlaybackClock()
    bridge = PlaybackMotionBridge(speech)
    owner = token(clock)
    begin(bridge, clock, owner)
    clock.advance(owner, 500)
    failures = []

    def other_thread():
        try:
            sample(bridge, clock, owner)
        except PlaybackMotionError as error:
            failures.append(error)

    thread = Thread(target=other_thread)
    thread.start()
    thread.join(1)
    assert not thread.is_alive() and len(failures) == 1 and not speech.queued


def test_mismatched_full_identity_cannot_take_over_even_with_same_generation():
    speech, clock = ControllerFixture(), PlaybackClock()
    bridge = PlaybackMotionBridge(speech)
    owner = token(clock)
    for field in ("turn_id", "speech_id", "segment_id", "mute_revision", "generation"):
        changed = "other" if field.endswith("_id") else getattr(owner, field) + 1
        assert not begin(bridge, clock, replace(owner, **{field: changed}))
    assert not speech.queued and bridge.identity is None
