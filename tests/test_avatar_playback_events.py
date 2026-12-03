"""Renderer mirror ownership fixtures without audio devices or native providers."""

from copy import deepcopy
from dataclasses import FrozenInstanceError, asdict, replace
from threading import Thread

import pytest

from amika.audio.clock import PlaybackClock
from amika.avatar import playback_events as events
from amika.avatar.playback_events import (
    PlaybackEventError, PlaybackEventMirror, clock_snapshot, event_to_wire,
    playback_event, validate_playback_event,
)
from amika.avatar.speech_motion import SpeechMotionController


class Controller:
    def __init__(self, *, accepted=True):
        self.queued, self.cancelled = [], []
        self.voiced = []
        self.accepted = accepted

    def queue(self, cue):
        self.queued.append(cue)
        return self.accepted

    def cancel(self, speech_id=None):
        self.cancelled.append(speech_id)

    def reset(self):
        self.queued.clear()

    def observe_progressive_voice(self, time, level):
        self.voiced.append((time, level))


def cue():
    return {"emotion": "senang", "stage": "surface", "partId": "one", "register": "warm",
        "rhythm": {"step": .02, "envelope": [.8] * 50,
            "events": [{"time": .1, "kind": "onset", "strength": .8}]}}


def owner(clock, *, speech="s", segment="a"):
    return clock.begin("t", speech, segment, sample_rate=1000, voice_frames=1000,
        pause_before_ms=200, pause_after_ms=200)


def begin(clock, token, sequence=1, session=1):
    return playback_event("begin", clock, token, model_session=session, sequence=sequence, cue=cue())


def progress(clock, token, sequence, frames, *, drained=False, session=1):
    clock.advance(token, frames, drained=drained)
    return playback_event("position", clock, token, model_session=session, sequence=sequence)


def finish(clock, token, sequence):
    clock.generation_ended(token)
    clock.advance(token, clock.total_frames, drained=True)
    result = clock.acknowledge(token)
    return playback_event("finish", clock, token, model_session=1, sequence=sequence, result=result)


def test_admission_owns_nested_cue_and_returns_fresh_wire_values():
    clock = PlaybackClock()
    token = owner(clock)
    metadata = cue()
    admitted = playback_event("begin", clock, token, model_session=1, sequence=1, cue=metadata)
    metadata["rhythm"]["envelope"][0] = .1
    wire = event_to_wire(admitted)
    assert wire["cue"]["rhythm"]["envelope"][0] == .8
    wire["cue"]["rhythm"]["envelope"][0] = .2
    assert event_to_wire(admitted)["cue"]["rhythm"]["envelope"][0] == .8
    with pytest.raises(TypeError):
        admitted.cue["rhythm"]["envelope"] = ()
    with pytest.raises(FrozenInstanceError):
        admitted.sequence = 2
    assert validate_playback_event(event_to_wire(admitted)) == admitted


@pytest.mark.parametrize("field,value", [("version", True), ("version", 2),
    ("model_session", 0), ("sequence", True), ("sequence", 0), ("operation", "acknowledge")])
def test_version_counter_and_operation_admission(field, value):
    clock = PlaybackClock()
    wire = event_to_wire(begin(clock, owner(clock)))
    wire[field] = value
    with pytest.raises(PlaybackEventError):
        validate_playback_event(wire)


@pytest.mark.parametrize("field,value", [("sample_rate", True), ("sample_rate", 384001),
    ("voice_frames", 30001), ("before_frames", 401), ("after_frames", -1),
    ("processed_frames", 1401), ("processed_frames", 1.0), ("generation_ended", 1),
    ("drained", True), ("owned", False), ("generation", 2), ("mute_revision", 1)])
def test_invalid_clock_snapshots_cannot_touch_any_owner(field, value):
    clock = PlaybackClock()
    token = owner(clock)
    wire = event_to_wire(begin(clock, token))
    wire["clock"][field] = value
    before = clock_snapshot(clock, token)
    with pytest.raises(PlaybackEventError):
        validate_playback_event(wire)
    assert clock_snapshot(clock, token) == before


@pytest.mark.parametrize("alter", ["unknown", "identity", "cue-identity", "cue-secret", "rhythm-nan"])
def test_complete_fields_and_prepared_cue_are_required(alter):
    clock = PlaybackClock()
    wire = event_to_wire(begin(clock, owner(clock)))
    if alter == "unknown":
        wire["extra"] = 1
    elif alter == "identity":
        wire["identity"].pop("turn_id")
    elif alter == "cue-identity":
        wire["cue"]["speechId"] = "foreign"
    elif alter == "cue-secret":
        wire["cue"]["api_key"] = "must-not-enter-events"
    else:
        wire["cue"]["rhythm"]["envelope"][0] = float("nan")
    with pytest.raises(PlaybackEventError):
        validate_playback_event(wire)


def test_invalid_identity_encoding_raises_admission_error_before_mutation():
    clock = PlaybackClock()
    token = owner(clock)
    wire = event_to_wire(begin(clock, token))
    wire["identity"]["turn_id"] = "\ud800"
    speech = Controller()
    mirror = PlaybackEventMirror(speech)
    with pytest.raises(PlaybackEventError, match="encoding"):
        mirror.handle(wire, wall_time=0)
    assert mirror.identity is None and not speech.queued


def test_packet_and_dense_rhythm_budgets_precede_state_mutation(monkeypatch):
    clock = PlaybackClock()
    token = owner(clock)
    wire = event_to_wire(begin(clock, token))
    wire["cue"]["rhythm"]["envelope"] = [.5] * (events.MAX_RHYTHM_BINS + 1)
    with pytest.raises(PlaybackEventError):
        validate_playback_event(wire)
    monkeypatch.setattr(events, "MAX_PLAYBACK_EVENT_BYTES", 100)
    with pytest.raises(PlaybackEventError):
        begin(clock, token)
    assert clock.processed_frames == 0 and clock.current(token)


def test_public_dto_is_revalidated_instead_of_bypassing_packet_admission():
    clock = PlaybackClock()
    admitted = begin(clock, owner(clock))
    with pytest.raises(PlaybackEventError):
        validate_playback_event(replace(admitted, sequence=True))
    with pytest.raises(PlaybackEventError):
        event_to_wire(replace(admitted, clock=replace(admitted.clock, sample_rate=-1)))
    with pytest.raises(PlaybackEventError):
        event_to_wire(replace(admitted, identity="foreign"))
    with pytest.raises(PlaybackEventError):
        event_to_wire(replace(admitted, clock=None))
    cyclic = {}
    cyclic["rhythm"] = cyclic
    with pytest.raises(PlaybackEventError):
        event_to_wire(replace(admitted, cue=cyclic))


def test_startup_idle_and_leading_pause_never_queue_a_gesture():
    speech = Controller()
    mirror, clock = PlaybackEventMirror(speech), PlaybackClock()
    sample = mirror.sample(wall_time=0)
    assert sample.time == 0 and sample.identity is None and sample.mouth_level == 0
    token = owner(clock)
    clock.generation_ended(token)
    assert mirror.handle(begin(clock, token), wall_time=.1)
    for sequence, frames in enumerate((0, 100, 200), 2):
        assert mirror.handle(progress(clock, token, sequence, frames), wall_time=sequence)
        sample = mirror.sample(wall_time=sequence + .1)
        assert sample.time == .1
        assert sample.voice_position == sample.mouth_level == 0
        assert not sample.speaking and not speech.queued
    assert mirror.handle(progress(clock, token, 5, 201), wall_time=5)
    sample = mirror.sample(wall_time=5.1)
    assert sample.time == pytest.approx(.101) and sample.voice_position == .001
    assert sample.speaking and sample.mouth_level == .8
    assert len(speech.queued) == 1
    assert mirror.sample(wall_time=5.1) == sample
    assert len(speech.queued) == 1


def test_device_stall_freezes_voice_despite_advancing_gui_wall_time():
    speech, clock = Controller(), PlaybackClock()
    mirror = PlaybackEventMirror(speech)
    token = owner(clock)
    mirror.handle(begin(clock, token), wall_time=0)
    mirror.handle(progress(clock, token, 2, 700), wall_time=.1)
    first = mirror.sample(wall_time=.2)
    second = mirror.sample(wall_time=20)
    assert first == second
    assert first.voice_position == .5 and first.speaking


def test_final_pause_and_device_drain_do_not_acknowledge_without_external_result(monkeypatch):
    speech, clock = Controller(), PlaybackClock()
    mirror = PlaybackEventMirror(speech)
    token = owner(clock)
    clock.generation_ended(token)
    mirror.handle(begin(clock, token), wall_time=0)
    mirror.handle(progress(clock, token, 2, 700), wall_time=.1)
    mirror.handle(progress(clock, token, 3, 1200), wall_time=.2)
    assert clock.acknowledge(token) is None
    sample = mirror.sample(wall_time=.3)
    assert sample.voice_position == 1 and not sample.speaking and sample.mouth_level == 0
    assert mirror.identity == token
    mirror.handle(progress(clock, token, 4, 1400, drained=True), wall_time=.4)
    assert mirror.identity == token
    result = clock.acknowledge(token)
    final = playback_event("finish", clock, token, model_session=1, sequence=5, result=result)
    def forbidden(*args, **kwargs):
        raise AssertionError("Avatar mirror must never acknowledge playback")
    monkeypatch.setattr(mirror.clock, "acknowledge", forbidden)
    assert mirror.handle(final, wall_time=.5)
    assert mirror.identity is None and speech.cancelled == []
    assert mirror.sample(wall_time=.6).time == pytest.approx(1.1)
    assert clock.acknowledge(token) is None


@pytest.mark.parametrize("field,value", [("processed_frames", 1200), ("generation_ended", False),
    ("drained", False), ("generation", 2), ("mute_revision", 1)])
def test_forged_success_without_exact_parent_drain_is_rejected(field, value):
    clock = PlaybackClock()
    token = owner(clock)
    wire = event_to_wire(finish(clock, token, 2))
    wire["clock"][field] = value
    with pytest.raises(PlaybackEventError):
        validate_playback_event(wire)


def test_successful_segments_keep_same_speech_timeline_and_do_not_cancel_tail():
    speech, clock = Controller(), PlaybackClock()
    mirror = PlaybackEventMirror(speech)
    first = owner(clock)
    mirror.handle(begin(clock, first), wall_time=0)
    mirror.handle(progress(clock, first, 2, 500), wall_time=.1)
    mirror.handle(finish(clock, first, 3), wall_time=.2)
    second = owner(clock, segment="b")
    mirror.handle(begin(clock, second, 4), wall_time=.25)
    mirror.handle(progress(clock, second, 5, 300), wall_time=.3)
    assert speech.cancelled == []
    assert len(speech.queued) == 2
    assert speech.queued[1]["startAt"] == pytest.approx(1.05)
    assert speech.queued[1]["endAt"] == pytest.approx(2.05)
    assert mirror.sample(wall_time=.3).time == pytest.approx(1.15)


def test_mute_failure_cancels_only_current_speech_and_fences_late_events():
    speech, clock = Controller(), PlaybackClock()
    mirror = PlaybackEventMirror(speech)
    token = owner(clock)
    mirror.handle(begin(clock, token), wall_time=0)
    wire = event_to_wire(progress(clock, token, 2, 600))
    mirror.handle(wire, wall_time=.1)
    result = clock.invalidate("mute", muted=True)
    cancelled = playback_event("finish", clock, token, model_session=1, sequence=3, result=result)
    mirror.handle(cancelled, wall_time=.2)
    assert speech.cancelled == ["s"]
    late = deepcopy(wire)
    late["sequence"] = 4
    assert not mirror.handle(late, wall_time=.3)
    assert mirror.sample(wall_time=.3).mouth_level == 0
    new = owner(clock, speech="new")
    assert mirror.handle(begin(clock, new, 5), wall_time=.4)
    assert mirror.identity == new


def test_detach_animation_does_not_invalidate_or_acknowledge_parent_clock():
    speech, clock = Controller(), PlaybackClock()
    mirror = PlaybackEventMirror(speech)
    token = owner(clock)
    mirror.handle(begin(clock, token), wall_time=0)
    mirror.handle(progress(clock, token, 2, 500), wall_time=.1)
    cancelled = playback_event("cancel", clock, token, model_session=1, sequence=3)
    mirror.handle(cancelled, wall_time=.2)
    assert clock.current(token) and clock.acknowledge(token) is None
    assert speech.cancelled == ["s"] and mirror.identity is None
    assert not mirror.handle(begin(clock, token, 4), wall_time=.3)


def test_out_of_order_or_foreign_model_packets_cannot_advance_current_owner():
    speech, clock = Controller(), PlaybackClock()
    mirror = PlaybackEventMirror(speech)
    token = owner(clock)
    start = begin(clock, token)
    mirror.handle(start, wall_time=0)
    position = progress(clock, token, 2, 700)
    mirror.handle(position, wall_time=.1)
    assert not mirror.handle(start, wall_time=.2)
    assert not mirror.handle(replace(position, model_session=2, sequence=3), wall_time=.2)
    assert mirror.sample(wall_time=.2).voice_position == .5
    assert len(speech.queued) == 1


@pytest.mark.parametrize("change", ["backwards", "shape"])
def test_invalid_progress_preserves_owned_clock_and_allows_corrected_event(change):
    speech, clock = Controller(), PlaybackClock()
    mirror = PlaybackEventMirror(speech)
    token = owner(clock)
    mirror.handle(begin(clock, token), wall_time=0)
    mirror.handle(progress(clock, token, 2, 700), wall_time=.1)
    valid = progress(clock, token, 3, 800)
    wire = event_to_wire(valid)
    wire["clock"]["processed_frames" if change == "backwards" else "voice_frames"] = 100
    before = asdict(clock_snapshot(mirror.clock, token))
    with pytest.raises(PlaybackEventError):
        mirror.handle(wire, wall_time=.2)
    assert asdict(clock_snapshot(mirror.clock, token)) == before
    assert mirror.handle(valid, wall_time=.2)
    assert mirror.sample(wall_time=.2).voice_position == .6


def test_component_queue_failure_retires_mirror_instead_of_publishing_partial_state():
    speech, clock = Controller(accepted=False), PlaybackClock()
    mirror = PlaybackEventMirror(speech)
    token = owner(clock)
    mirror.handle(begin(clock, token), wall_time=0)
    with pytest.raises(ValueError):
        mirror.handle(progress(clock, token, 2, 201), wall_time=.1)
    assert mirror.retired
    with pytest.raises(PlaybackEventError):
        mirror.sample(wall_time=.2)
    mirror.close(wall_time=.2)
    mirror.close(wall_time=.3)
    assert mirror.identity is None


@pytest.mark.parametrize("flag", ["generation_ended", "drained"])
def test_active_completion_flags_cannot_regress_before_valid_finish(flag):
    clock = PlaybackClock()
    mirror = PlaybackEventMirror(Controller())
    token = owner(clock)
    clock.generation_ended(token)
    mirror.handle(begin(clock, token), wall_time=0)
    mirror.handle(progress(clock, token, 2, 1400, drained=True), wall_time=.1)
    wire = event_to_wire(progress(clock, token, 3, 1400, drained=True))
    wire["clock"][flag] = False
    before = clock_snapshot(mirror.clock, token)
    with pytest.raises(PlaybackEventError, match="backwards"):
        mirror.handle(wire, wall_time=.2)
    assert clock_snapshot(mirror.clock, token) == before
    assert mirror.handle(finish(clock, token, 3), wall_time=.2)


def test_mirror_close_is_idempotent_and_only_cancels_matching_animation():
    speech, clock = Controller(), PlaybackClock()
    mirror = PlaybackEventMirror(speech)
    token = owner(clock)
    mirror.handle(begin(clock, token), wall_time=0)
    mirror.handle(progress(clock, token, 2, 500), wall_time=.1)
    mirror.close(wall_time=.2)
    mirror.close(wall_time=.3)
    assert mirror.retired and mirror.identity is None
    assert speech.cancelled == ["s"]
    assert clock.current(token) and clock.acknowledge(token) is None


def test_cross_thread_mirror_use_rejects_before_clock_or_controller_mutation():
    speech, clock = Controller(), PlaybackClock()
    mirror = PlaybackEventMirror(speech)
    packet = begin(clock, owner(clock))
    failures = []
    def run():
        try:
            mirror.handle(packet, wall_time=0)
        except PlaybackEventError as error:
            failures.append(error)
    thread = Thread(target=run)
    thread.start()
    thread.join(1)
    assert not thread.is_alive() and len(failures) == 1
    assert mirror.identity is None and not speech.queued
    assert mirror.handle(packet, wall_time=0)


def progressive_event(operation, clock, token, sequence, **values):
    return playback_event(operation, clock, token, model_session=1, sequence=sequence,
                          progressive=True, **values)


def test_progressive_feed_keeps_one_owner_and_uses_only_consumed_mouth_values():
    speech, banks, clock = Controller(), Controller(), PlaybackClock()
    mirror = PlaybackEventMirror(speech, banks)
    token = clock.begin("t", "s", "a", sample_rate=1000, voice_frames=0,
                        pause_before_ms=50, pause_after_ms=100, progressive=True)
    cue_data = {"emotion": "senang", "stage": "surface", "partId": "one", "register": "warm"}
    start = progressive_event("begin", clock, token, 1, cue=cue_data)
    assert event_to_wire(start)["version"] == 2
    assert mirror.handle(start, wall_time=0)
    clock.grow(token, 200)
    clock.advance(token, 50)
    assert mirror.handle(progressive_event("position", clock, token, 2, mouth_level=.9), wall_time=.05)
    sample = mirror.sample(wall_time=.06)
    assert not sample.speaking and sample.mouth_level == 0 and not speech.queued
    assert not speech.voiced
    clock.advance(token, 150)
    assert mirror.handle(progressive_event("position", clock, token, 3, mouth_level=.3), wall_time=.1)
    sample = mirror.sample(wall_time=.18)
    assert sample.speaking and sample.identity == token and sample.emotion == "senang"
    assert sample.voice_position == .1 and sample.mouth_level == .3
    assert [item["endAt"] for item in speech.queued] == [.2]
    clock.grow(token, 500)
    clock.advance(token, 300)
    assert mirror.handle(progressive_event("position", clock, token, 4, mouth_level=.6), wall_time=.2)
    sample = mirror.sample(wall_time=.21)
    assert sample.speaking and sample.voice_position == .25 and sample.mouth_level == .6
    assert speech.queued == banks.queued
    assert speech.voiced == [(.1, .3), (.25, .6)] and not banks.voiced
    assert [(item["startAt"], item["endAt"]) for item in speech.queued] == [(0, .2), (.2, .5)]
    # A final snapshot can supersede an unsent/coalesced position update.
    clock.grow(token, 600)
    clock.generation_ended(token)
    clock.advance(token, 750, drained=True)
    result = clock.acknowledge(token)
    assert mirror.handle(progressive_event("finish", clock, token, 5, result=result), wall_time=.3)
    sample = mirror.sample(wall_time=.3)
    assert sample.time == .6 and sample.identity is None and sample.mouth_level == 0
    assert clock_snapshot(mirror.clock, token).voice_frames == 600


def test_progressive_gestures_continue_when_the_pcm_prefix_stops_growing():
    speech = SpeechMotionController(random_source=lambda: .1)
    mirror, clock = PlaybackEventMirror(speech), PlaybackClock()
    token = clock.begin("turn", "speech", "part", sample_rate=1000,
                        voice_frames=2400, progressive=True)
    assert mirror.handle(progressive_event("begin", clock, token, 1,
        cue={"emotion": "netral"}), wall_time=0)

    for sequence, frames in enumerate(range(20, 2201, 20), start=2):
        seconds = frames / 1000
        clock.advance(token, frames)
        level = .8 if frames >= 200 else 0.
        assert mirror.handle(progressive_event("position", clock, token, sequence,
            mouth_level=level), wall_time=seconds)
        speech.update(mirror.sample(wall_time=seconds).time, .02)

    first, second = speech.cues[0]["gestures"]
    assert first.start == .2
    assert second.start > first.start + first.duration
    assert first.kind != second.kind


@pytest.mark.parametrize("field,invalid", [("voice_frames", 199), ("sample_rate", 2000),
    ("after_frames", 101), ("processed_frames", 251), ("drained", True)])
def test_progressive_clock_shape_rejections_do_not_mutate_renderer(field, invalid):
    clock = PlaybackClock()
    token = clock.begin("t", "s", "a", sample_rate=1000, voice_frames=200,
                        pause_before_ms=50, pause_after_ms=100, progressive=True)
    mirror = PlaybackEventMirror(Controller())
    assert mirror.handle(progressive_event("begin", clock, token, 1, cue={"emotion": "malu"}), wall_time=0)
    snapshot = clock_snapshot(mirror.clock, token)
    valid = progressive_event("position", clock, token, 2, mouth_level=0.)
    wire = event_to_wire(valid)
    wire["clock"][field] = invalid
    with pytest.raises(PlaybackEventError):
        mirror.handle(wire, wall_time=.1)
    assert clock_snapshot(mirror.clock, token) == snapshot
    assert mirror.handle(valid, wall_time=.1)


@pytest.mark.parametrize("mouth_level", [None, True, float("nan"), -.1, 1.1])
def test_progressive_positions_require_normalized_amplitude(mouth_level):
    clock = PlaybackClock()
    token = clock.begin("t", "s", "a", sample_rate=1000, voice_frames=200, progressive=True)
    with pytest.raises(PlaybackEventError):
        progressive_event("position", clock, token, 1, mouth_level=mouth_level)
