"""Deterministic sustained-level interruption, with no microphone or playback."""

import math

import pytest

from amika.audio.vad import ProactiveVoiceGate


def sample(gate, now, *, level=.1, **kwargs):
    return gate.sample(active=True, rms=level, now=now, **kwargs)


def test_default_gate_requires_two_hundred_ms_above_start_gain():
    gate = ProactiveVoiceGate()
    assert not sample(gate, 0)
    assert not sample(gate, 100)
    assert not sample(gate, 199)
    assert sample(gate, 200)
    assert gate.since is gate.last_sample_at is None
    assert not sample(gate, 201)


def test_equal_threshold_does_not_interrupt_and_resets_sustained_start():
    gate = ProactiveVoiceGate()
    assert not sample(gate, 0)
    assert not sample(gate, 100, level=.055 * 1.5)
    assert gate.since is None
    assert not sample(gate, 200)
    assert not sample(gate, 300)
    assert sample(gate, 400)


@pytest.mark.parametrize('changes', [{'active': False}, {'active': 1}, {'muted': True},
    {'muted': 1}, {'rms': math.nan}, {'rms': math.inf}, {'rms': True},
    {'now': math.nan}, {'now': math.inf}, {'now': True}, {'now': 10**1000},
    {'threshold': math.nan}, {'threshold': math.inf}, {'threshold': True}])
def test_invalid_muted_or_inactive_samples_reset_without_interrupt(changes):
    gate = ProactiveVoiceGate()
    assert not sample(gate, 0)
    values = {'active': True, 'muted': False, 'rms': .1, 'now': 100, 'threshold': .055, **changes}
    assert not gate.sample(**values)
    assert gate.since is gate.last_sample_at is None


def test_sample_gap_strictly_over_one_hundred_ms_restarts_the_gate():
    gate = ProactiveVoiceGate()
    assert not sample(gate, 0)
    assert not sample(gate, 100)
    assert not sample(gate, 201)
    assert gate.since == 201
    assert not sample(gate, 301)
    assert sample(gate, 401)


def test_time_rewind_restarts_instead_of_counting_previous_interval():
    gate = ProactiveVoiceGate()
    assert not sample(gate, 0)
    assert not sample(gate, 100)
    assert not sample(gate, 50)
    assert gate.since == 50
    assert not sample(gate, 150)
    assert sample(gate, 250)


def test_reset_and_custom_gate_parameters_apply_without_timers():
    gate = ProactiveVoiceGate(duration_ms=100, threshold_gain=2, max_sample_gap_ms=50)
    assert not sample(gate, 0, level=.11)
    assert not sample(gate, 0, level=.2)
    assert not sample(gate, 50, level=.2)
    assert sample(gate, 100, level=.2)
    assert not sample(gate, 120, level=.2)
    gate.reset()
    assert gate.since is None and gate.last_sample_at is None


@pytest.mark.parametrize('kwargs', [{'duration_ms': math.nan}, {'duration_ms': -1},
    {'threshold_gain': 101}, {'threshold_gain': True}, {'max_sample_gap_ms': math.inf}])
def test_constructor_rejects_unbounded_or_nonfinite_values(kwargs):
    with pytest.raises(ValueError):
        ProactiveVoiceGate(**kwargs)
