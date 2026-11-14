"""Actual synthetic PCM16 VAD fixtures; no device, provider or fabricated audio."""

from dataclasses import FrozenInstanceError
import math
import struct

import pytest

from amika.audio.vad import MAX_COUNTER, NativeVad, VadEvent


def pcm(amplitude=4096, samples=320):
    return struct.pack('<h', amplitude) * samples


def record(vad, frames=20, *, initial=0, step=20, **kwargs):
    events = []
    for index in range(frames):
        events.extend(vad.feed(pcm(), initial + index * step, **kwargs))
    return tuple(events)


def silence(vad, *, initial=400, final=1320, step=20, **kwargs):
    events = []
    for now in range(initial, final + 1, step):
        events.extend(vad.feed(pcm(0), now, **kwargs))
    return tuple(events)


def test_rms_uses_native_signed_pcm16_and_strict_start_threshold():
    vad = NativeVad(start=.125, stop=.0625)
    assert vad.feed(pcm(4096), 0) == ()  # Exactly .125 RMS.
    events = vad.feed(pcm(4097), 20)
    assert [event.kind for event in events] == ['start']
    assert vad.speaking and vad.buffered_bytes == 640
    assert vad._rms(pcm(-32768)) == 1
    assert vad._rms(pcm(32767)) == 32767 / 32768
    assert vad._rms(struct.pack('<hh', 4096, -4096)) == .125


def test_start_hysteresis_continues_until_strictly_over_nine_hundred_ms_silence():
    vad = NativeVad(start=.125, stop=.0625)
    high = pcm(4097)
    for now in range(0, 400, 20):
        vad.feed(high, now)
    assert vad.feed(pcm(2049), 400) == ()
    assert vad._silence_at is None
    assert vad.feed(pcm(2048), 420) == ()
    for now in range(440, 1321, 20):
        assert vad.feed(pcm(0), now) == ()
    assert vad.speaking  # 900 ms exactly since the first at/below-stop frame.
    events = vad.feed(pcm(0), 1340)
    assert [event.kind for event in events] == ['segment']
    event = events[0]
    assert event.reason == 'silence' and event.duration_ms == len(event.pcm) / 32
    assert event.pcm == high * 20 + pcm(2049) + pcm(2048) + pcm(0) * 46
    assert not vad.speaking and vad.buffered_bytes == 0


def test_segment_contains_only_observed_pcm_without_wall_gap_padding():
    vad = NativeVad()
    frames = []
    for now in range(0, 1000, 100):
        frame = pcm(samples=640)
        frames.append(frame)
        vad.feed(frame, now)
    events = vad.finish()
    assert len(events) == 1 and events[0].kind == 'segment'
    assert events[0].pcm == b''.join(frames)
    assert events[0].duration_ms == 400  # Observed clock spans 900 ms.
    assert events[0].reason == 'capture_complete'


def test_short_actual_sample_count_is_cancelled_even_after_long_clock_span():
    vad = NativeVad()
    vad.feed(pcm(samples=1), 0)
    for now in range(100, 1101, 100):
        events = vad.feed(pcm(0, samples=1), now)
    assert [event.kind for event in events] == ['cancel']
    assert events[0].reason == 'short_segment' and events[0].pcm == b''
    assert events[0].duration_ms < 1
    assert not vad.speaking and vad.buffered_bytes == 0


def test_maximum_pcm_duration_publishes_at_exact_nine_hundred_sixty_thousand_bytes():
    vad = NativeVad()
    start = vad.feed(pcm(), 0)[0]
    for index in range(1, 1499):
        assert vad.feed(pcm(), index * 20) == ()
    events = vad.feed(pcm(), 1499 * 20)
    assert len(events) == 1 and events[0].kind == 'segment'
    assert len(events[0].pcm) == 960000 and events[0].duration_ms == 30000
    assert events[0].pcm == pcm() * 1500 and events[0].reason == 'maximum_duration'
    assert events[0].segment_id == start.id and events[0].generation == start.generation
    assert not vad.speaking and vad.buffered_bytes == 0
    newer = vad.feed(pcm(), 30000)[0]
    assert newer.id > start.id and newer.generation > start.generation


def test_frame_crossing_maximum_is_bounded_without_synthesizing_or_retaining_tail():
    vad = NativeVad(min_segment_ms=1, max_segment_ms=50)
    assert [event.kind for event in vad.feed(pcm(), 0)] == ['start']
    assert vad.feed(pcm(), 20) == ()
    events = vad.feed(pcm(), 40)
    assert events[0].kind == 'segment' and events[0].duration_ms == 50
    assert events[0].pcm == pcm() * 2 + pcm(samples=160)
    assert vad.buffered_bytes == 0


def test_elapsed_capture_epoch_cap_is_separate_from_actual_sample_duration():
    vad = NativeVad(min_segment_ms=1, max_segment_ms=400)
    for now in range(0, 400, 100):
        vad.feed(pcm(samples=160), now)
    events = vad.feed(pcm(samples=160), 400)
    assert events[0].kind == 'segment'
    assert events[0].duration_ms == 50 and len(events[0].pcm) == 1600


def test_proactive_interruption_requires_sustained_louder_echo_cancelled_input():
    vad = NativeVad()
    for now in range(0, 200, 20):
        assert vad.feed(pcm(), now, mode='proactive', echo_cancelled=True) == ()
        assert not vad.speaking and vad.buffered_bytes == 0
    events = vad.feed(pcm(), 200, mode='proactive', echo_cancelled=True)
    assert [event.kind for event in events] == ['interrupt', 'start']
    assert events[0].id == events[1].id and events[0].generation == events[1].generation
    assert vad.speaking and vad.buffered_bytes == 640  # No held gate samples are invented.
    for now in range(220, 600, 20):
        assert vad.feed(pcm(), now, mode='proactive', echo_cancelled=True) == ()
    event = vad.finish()[0]
    assert event.kind == 'segment' and event.duration_ms == 400


@pytest.mark.parametrize('kwargs', [{'echo_cancelled': False}, {'echo_cancelled': 1}, {'muted': True}])
def test_proactive_gate_without_verified_echo_cancellation_or_when_muted_never_records(kwargs):
    vad = NativeVad()
    for now in range(0, 600, 20):
        assert vad.feed(pcm(), now, mode='proactive', **kwargs) == ()
    assert not vad.speaking and vad.buffered_bytes == 0


def test_proactive_rms_equal_to_gain_threshold_is_not_an_interruption():
    vad = NativeVad(start=.125)
    for now in range(0, 600, 20):
        assert vad.feed(pcm(6144), now, mode='proactive', echo_cancelled=True) == ()
    assert not vad.speaking


@pytest.mark.parametrize('mode,muted,reason', [('blocked', False, 'turn_blocked'),
    ('idle', True, 'muted'), ('proactive', True, 'muted')])
def test_ordinary_busy_or_muted_input_cancels_and_drops_partial_audio(mode, muted, reason):
    vad = NativeVad()
    start = record(vad)[0]
    events = vad.feed(pcm(), 400, mode=mode, muted=muted)
    assert events[0].kind == 'cancel' and events[0].pcm == b'' and events[0].reason == reason
    assert events[0].id == start.id and events[0].generation == start.generation
    assert not vad.speaking and vad.buffered_bytes == 0
    assert vad.finish() == ()


def test_loss_of_echo_cancellation_during_proactive_capture_cancels_partial():
    vad = NativeVad()
    for now in range(0, 201, 20):
        vad.feed(pcm(), now, mode='proactive', echo_cancelled=True)
    events = vad.feed(pcm(), 220, mode='proactive', echo_cancelled=False)
    assert events[0].kind == 'cancel' and events[0].reason == 'echo_cancellation_unavailable'
    assert vad.buffered_bytes == 0


@pytest.mark.parametrize('now,reason', [(481, 'capture_gap'), (300, 'clock_reversed')])
def test_capture_gaps_and_rewinds_cancel_without_admitting_the_new_frame(now, reason):
    vad = NativeVad()
    record(vad)
    events = vad.feed(pcm(), now)
    assert events[0].kind == 'cancel' and events[0].reason == reason
    assert events[0].duration_ms == 400 and events[0].pcm == b''
    assert vad.buffered_bytes == 0 and vad.gate.since is None


def test_maximum_gap_boundary_is_accepted_without_padding():
    vad = NativeVad()
    record(vad)
    assert vad.feed(pcm(), 480) == ()
    event = vad.finish()[0]
    assert event.duration_ms == 420 and event.pcm == pcm() * 21


@pytest.mark.parametrize('frame,now,kwargs', [(b'', 400, {}), (b'\0', 400, {}),
    (bytearray(b'\0\0'), 400, {}), (None, 400, {}), (pcm(), math.nan, {}),
    (pcm(), math.inf, {}), (pcm(), True, {}), (pcm(), -1, {}), (pcm(), 10**1000, {}),
    (pcm(), 400, {'mode': 'other'}), (pcm(), 400, {'mode': ['idle']}), (pcm(), 400, {'muted': 1}),
    (pcm(), 400, {'echo_cancelled': 1})])
def test_invalid_observation_cancels_existing_private_segment(frame, now, kwargs):
    vad = NativeVad()
    record(vad)
    events = vad.feed(frame, now, **kwargs)
    assert events[0].kind == 'cancel' and events[0].reason == 'invalid_frame'
    assert events[0].pcm == b'' and not vad.speaking and vad.buffered_bytes == 0


def test_oversized_packet_rejects_before_any_current_state_mutation():
    vad = NativeVad()
    record(vad)
    previous = bytes(vad._pcm), vad._last_at, vad.id, vad.generation
    with pytest.raises(ValueError):
        vad.feed(bytes(4098), 400, mode='blocked', muted=True)
    assert (bytes(vad._pcm), vad._last_at, vad.id, vad.generation) == previous
    assert vad.speaking


def test_reset_drops_pcm_while_clean_finish_publishes_only_admitted_sample_count():
    vad = NativeVad()
    start = record(vad)[0]
    events = vad.reset()
    assert events[0].kind == 'cancel' and events[0].reason == 'reset' and events[0].pcm == b''
    assert events[0].duration_ms == 400
    assert vad.finish() == ()
    new_start = record(vad, initial=500)[0]
    event = vad.finish()[0]
    assert event.pcm == pcm() * 20 and event.kind == 'segment'
    assert new_start.id > start.id and new_start.generation > start.generation
    assert isinstance(event, VadEvent) and 'pcm=' not in repr(event)
    with pytest.raises(FrozenInstanceError):
        event.kind = 'cancel'


def test_clean_finish_cancels_a_segment_with_less_than_four_hundred_ms_captured_pcm():
    vad = NativeVad()
    record(vad, frames=19)
    events = vad.finish()
    assert events[0].kind == 'cancel' and events[0].reason == 'short_segment'
    assert events[0].duration_ms == 380 and events[0].pcm == b''


def test_exhausted_identity_budget_cannot_wrap_or_reuse_an_old_segment():
    vad = NativeVad()
    vad.id = MAX_COUNTER
    with pytest.raises(ValueError):
        vad.feed(pcm(), 0)
    assert not vad.speaking and vad.buffered_bytes == 0
    vad.id = 0
    vad.generation = MAX_COUNTER
    with pytest.raises(ValueError):
        vad.feed(pcm(), 0)
    assert not vad.speaking


@pytest.mark.parametrize('kwargs', [{'start': math.nan}, {'start': True}, {'stop': .06},
    {'silence_ms': math.inf}, {'min_segment_ms': -1}, {'max_segment_ms': 30001},
    {'min_segment_ms': 500, 'max_segment_ms': 400}, {'max_gap_ms': -1}])
def test_invalid_vad_configuration_rejects_before_capture_can_start(kwargs):
    with pytest.raises(ValueError):
        NativeVad(**kwargs)
