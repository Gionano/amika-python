"""Deterministic capture/inference freshness, coalescing and cleanup ownership."""

from dataclasses import replace
import math

import pytest

from amika.vision.contracts import CaptureFrame, SIGNATURE_SIZES, VisionSignature
from amika.vision.continuous_vision_source import ContinuousVisionSource


class Clock:
    now = 1000

    def __call__(self):
        return self.now


def frame(clock, *, source='screen', session='s', generation=1, sequence=1, value=20, age=0):
    width, height = SIGNATURE_SIZES[source]
    signature = VisionSignature(1, width, height, bytes([value]) * (width * height))
    return CaptureFrame(source, session, generation, sequence, clock.now - age, b'jpeg', signature)


def state(source='screen'):
    clock = Clock()
    source_state = ContinuousVisionSource(source, clock=clock)
    assert source_state.set_status(True, 's', 1)
    return source_state, clock


def inferred(source, captured, text='The selected scene.'):
    assert source.offer(captured)
    assert source.take_pending() is captured
    assert source.complete(captured, text)
    assert source.finish(captured)


def test_idle_and_explicit_status_do_not_create_capture_or_context():
    source = ContinuousVisionSource('screen')
    assert source.snapshot()['freshness'] == 'off'
    assert source.context() is None and source.take_pending() is None
    assert not source.offer(frame(Clock()))
    assert source.set_status(True, 's', 1)
    assert source.context() is None and source.snapshot()['freshness'] == 'expired'


def test_newest_frame_replaces_pending_while_actual_inflight_owner_remains():
    source, clock = state()
    first = frame(clock)
    assert source.offer(first) and source.take_pending() is first
    second = frame(clock, sequence=2, value=30)
    third = frame(clock, sequence=3, value=40)
    assert source.offer(second) and source.offer(third)
    assert source.pending is third and source.inflight is first and source.latest is third
    assert source.take_pending() is None and source.stats['superseded'] == 1
    assert source.finish(first)
    clock.now += 2000
    assert source.take_pending() is third


def test_inference_throttling_preserves_latest_pending_until_interval():
    source, clock = state()
    inferred(source, frame(clock))
    next_frame = frame(clock, sequence=2, value=40)
    assert source.offer(next_frame)
    clock.now += 1999
    assert source.take_pending() is None and source.pending is next_frame
    clock.now += 1
    assert source.take_pending() is next_frame


def test_expired_pending_is_removed_instead_of_described():
    source, clock = state()
    assert source.offer(frame(clock))
    clock.now += 5001
    assert source.take_pending() is None and source.pending is None
    assert source.stats['expired'] == 1 and source.context() is None


def test_current_context_is_verified_by_unchanged_new_capture_without_new_inference():
    source, clock = state()
    inferred(source, frame(clock), 'The editor is open.')
    clock.now += 5000
    latest = frame(clock, sequence=2)
    assert source.offer(latest)
    assert source.pending is None and source.stats['unchanged'] == 1
    assert source.accepted.verified_at_ms == latest.captured_at_ms
    assert source.context() == '[Layar saat ini] The editor is open.'
    assert source.snapshot()['freshness'] == 'current'
    clock.now += 5001
    assert source.context() is None and source.snapshot()['freshness'] == 'expired'


def test_changed_scene_downgrades_previous_description_to_recent_then_expires_it():
    source, clock = state()
    inferred(source, frame(clock), 'Old scene.')
    clock.now += 1000
    assert source.offer(frame(clock, sequence=2, value=60))
    assert source.context() == '[Layar baru saja, bukan kondisi saat ini] Old scene.'
    assert source.snapshot()['freshness'] == 'recent'
    clock.now += 4001
    assert source.offer(frame(clock, sequence=3, value=60))
    assert source.context() is None and source.snapshot()['freshness'] == 'waiting'


def test_result_of_superseded_scene_is_recent_and_does_not_replace_current_latest():
    source, clock = state()
    first = frame(clock)
    assert source.offer(first) and source.take_pending() is first
    clock.now += 1000
    latest = frame(clock, sequence=2, value=100)
    assert source.offer(latest)
    assert source.complete(first, 'Earlier scene.')
    assert source.accepted is None and source.recent.description == 'Earlier scene.'
    assert source.context() == '[Layar baru saja, bukan kondisi saat ini] Earlier scene.'
    assert source.pending is latest


def test_unchanged_new_capture_verifies_inflight_result_without_second_inference():
    source, clock = state()
    first = frame(clock)
    assert source.offer(first) and source.take_pending() is first
    clock.now += 1000
    newest = frame(clock, sequence=2)
    assert source.offer(newest)
    assert source.complete(first, 'Still the same scene.')
    assert source.accepted.verified_at_ms == newest.captured_at_ms
    assert source.context() == '[Layar saat ini] Still the same scene.'


def test_retired_source_clears_context_and_pending_but_retains_real_inference_owner():
    source, clock = state()
    first = frame(clock)
    assert source.offer(first) and source.take_pending() is first
    assert source.set_status(False, 's', 1)
    assert not source.active and source.latest is source.pending is source.accepted is source.recent is None
    assert source.inflight is first and source.context() is None
    assert not source.complete(first, 'Late retired description.')
    assert source.set_status(True, 'next', 2)
    newest = frame(clock, session='next', generation=2)
    assert source.offer(newest)
    assert source.take_pending() is None
    assert not source.finish(replace(first))
    assert source.finish(first)
    assert source.take_pending() is newest


def test_retired_off_message_cannot_disable_newer_source_session():
    source, _ = state()
    assert source.set_status(True, 'new', 2)
    assert not source.set_status(False, 's', 1)
    assert source.active and source.session_id == 'new'


def test_same_identity_reannouncement_preserves_active_state():
    source, clock = state()
    captured = frame(clock)
    assert source.offer(captured)
    assert source.set_status(True, 's', 1)
    assert source.latest is captured


@pytest.mark.parametrize('changes', [{'source': 'webcam'}, {'session': 'old'}, {'generation': 0},
    {'sequence': 1}, {'age': -1}, {'age': 5001}])
def test_wrong_source_session_generation_order_or_capture_time_does_not_advance_latest(changes):
    source, clock = state()
    clock.now = 10000
    admitted = frame(clock)
    assert source.offer(admitted)
    rejected = frame(clock, **{'sequence': 2, **changes})
    assert not source.offer(rejected)
    assert source.latest is admitted and source.last_sequence == 1


def test_capture_timestamp_rewind_is_rejected_even_with_new_sequence():
    source, clock = state()
    assert source.offer(frame(clock))
    assert not source.offer(frame(clock, sequence=2, age=1))
    assert source.last_sequence == 1


def test_generation_cannot_be_reused_with_a_different_active_session():
    source, _ = state()
    assert not source.set_status(True, 'other', 1)
    source.set_status(False)
    assert not source.set_status(True, 'other', 1)
    assert source.set_status(True, 'other', 2)


def test_expired_inference_result_cannot_be_claimed_as_current_using_new_unchanged_capture():
    source, clock = state()
    first = frame(clock)
    assert source.offer(first) and source.take_pending() is first
    clock.now += 5001
    assert source.offer(frame(clock, sequence=2))
    assert not source.complete(first, 'Too late.')
    assert source.accepted is None and source.context() is None
    assert source.inflight is first


def test_exact_freshness_boundary_and_future_clock_observations():
    source, clock = state()
    inferred(source, frame(clock))
    clock.now += 5000
    assert source.context() is not None
    clock.now = 999
    assert source.context() is None and source.snapshot()['last_capture_age_ms'] is None


def test_provider_completion_is_one_shot_and_owner_identity_is_not_forgeable():
    source, clock = state()
    first = frame(clock)
    assert source.offer(first) and source.take_pending() is first
    assert not source.complete(replace(first), 'Forged alias.')
    assert source.complete(first, 'Real result.')
    assert not source.complete(first, 'Repeated result.')
    assert source.accepted.description == 'Real result.'
    assert source.finish(first) and not source.finish(first)


@pytest.mark.parametrize('description', ['', '  ', None, b'text', '\ud800', 'x' * 8193])
def test_invalid_descriptions_do_not_create_observations(description):
    source, clock = state()
    captured = frame(clock)
    assert source.offer(captured) and source.take_pending() is captured
    assert not source.complete(captured, description)
    assert source.accepted is None


def test_description_utf8_byte_limit_and_observation_retains_no_recorded_image():
    source, clock = state()
    captured = frame(clock)
    assert source.offer(captured) and source.take_pending() is captured
    assert not source.complete(captured, '🙂' * 2049)
    assert source.complete(captured, '🙂' * 2048)
    assert not hasattr(source.accepted, 'image') and not hasattr(source.accepted, 'frame')


def test_prompt_invalidation_fences_inflight_old_prompt_and_requeues_fresh_latest():
    source, clock = state()
    captured = frame(clock)
    assert source.offer(captured) and source.take_pending() is captured
    source.invalidate_prompt()
    assert not source.complete(captured, 'Old prompt result.')
    assert source.pending is captured and source.context() is None
    source.finish(captured)
    clock.now += 2000
    assert source.take_pending() is captured
    assert source.complete(captured, 'New prompt result.')


def test_screen_and_webcam_have_independent_latest_inflight_and_freshness():
    screen, clock = state()
    webcam = ContinuousVisionSource('webcam', clock=clock)
    assert webcam.set_status(True, 'w', 10)
    inferred(screen, frame(clock))
    inferred(webcam, frame(clock, source='webcam', session='w', generation=10), 'A person is visible.')
    assert webcam.context() == '[Kamera saat ini] A person is visible.'
    screen.set_status(False)
    assert screen.context() is None and webcam.context() is not None


@pytest.mark.parametrize('kwargs', [{'source': 'camera'}, {'clock': 1}, {'freshness_ms': 5001},
    {'freshness_ms': 999}, {'freshness_ms': True}, {'freshness_ms': math.nan},
    {'min_inference_interval_ms': 1999}, {'min_inference_interval_ms': math.inf},
    {'change_threshold': 0}, {'change_threshold': 10**1000}])
def test_unbounded_settings_are_rejected(kwargs):
    with pytest.raises(ValueError):
        ContinuousVisionSource(**{'source': 'screen', **kwargs})


@pytest.mark.parametrize('active,session,generation', [(1, 's', 1), (True, '', 1),
    (True, 's', True), (True, 's', -1), (True, 's', 1 << 53)])
def test_invalid_status_is_rejected_without_mutation(active, session, generation):
    source = ContinuousVisionSource('screen')
    assert not source.set_status(active, session, generation)
    assert not source.active
