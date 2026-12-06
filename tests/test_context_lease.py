"""Original visual expiry and source/scene identity without device access."""

from types import SimpleNamespace

from amika.core.messages import freeze
from amika.vision import context_lease


def rig(monkeypatch, *, status='current'):
    clock = SimpleNamespace(ms=1000., seconds=10.)
    monkeypatch.setattr(context_lease, 'time', SimpleNamespace(monotonic=lambda: clock.seconds))
    observation = SimpleNamespace(captured_at_ms=1000., generated_at_ms=1001.)
    source = SimpleNamespace(accepted=observation, recent=None, freshness_ms=5000,
                             session_id='capture-a', generation=1)
    entry = {'source': 'screen', 'status': status, 'description': 'private screen snapshot',
             'captured_at_ms': clock.ms, 'selection_id': 'selection-a'}
    session = SimpleNamespace(closed=False, halted=False, continuous_vision=True, presence=SimpleNamespace(active=True),
                               sources={'screen': source}, clock=lambda: clock.ms,
                               visual_snapshot=lambda: freeze({'requested': False, 'sources': [entry]}))
    return clock, session, source, entry


def test_unchanged_reverification_never_extends_original_lease(monkeypatch):
    clock, session, _, entry = rig(monkeypatch)
    lease = context_lease.capture_context(session)
    clock.ms, clock.seconds, entry['captured_at_ms'] = 6000., 14.9, 6000.
    assert context_lease.context_current(lease)
    clock.seconds = 15.
    assert not context_lease.context_current(lease)
    assert 'private screen snapshot' not in repr(lease)


def test_lease_survives_monitor_close_until_source_or_analysis_changes(monkeypatch):
    _, session, source, _ = rig(monkeypatch)
    lease = context_lease.capture_context(session)
    assert lease is not None
    session.presence.active = False
    assert context_lease.context_current(lease)
    source.generation = 2
    assert not context_lease.context_current(lease)
    lease = context_lease.capture_context(session)
    assert lease is not None
    session.continuous_vision = False
    assert not context_lease.context_current(lease)
    assert context_lease.capture_context(session) is None


def test_recent_can_be_accepted_observation_or_newer_recent_result(monkeypatch):
    _, session, source, _ = rig(monkeypatch, status='recent')
    lease = context_lease.capture_context(session)
    assert lease is not None and context_lease.context_current(lease)
    source.recent = SimpleNamespace(captured_at_ms=1000., generated_at_ms=1002.)
    assert not context_lease.context_current(lease)


def test_scene_change_retires_current_reflection_snapshot(monkeypatch):
    _, session, _, entry = rig(monkeypatch)
    lease = context_lease.capture_context(session)
    entry['status'] = 'recent'
    assert not context_lease.context_current(lease)


def test_missing_or_expired_context_has_no_lease(monkeypatch):
    clock, session, _, _ = rig(monkeypatch)
    assert context_lease.capture_context(None) is None
    clock.ms = 6001.
    assert context_lease.capture_context(session) is None
    assert context_lease.context_current(None)
