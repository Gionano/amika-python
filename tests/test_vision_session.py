"""Native monitor/session integration with deterministic capture/provider owners."""

from collections import deque
from threading import Event
import asyncio
import os
import time

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PySide6.QtWidgets import QApplication

from amika.vision.contracts import CaptureFrame, SIGNATURE_SIZES, VisionSignature
from amika.vision.session import VisionSession
from test_vision_capture_service import Provider, Registry, jpeg


class Clock:
    def __init__(self):
        self.now = 1000.

    def __call__(self):
        return self.now


class Capture:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.source, self.session_id = kwargs['source'], kwargs['session_id']
        self.generation, self.clock = kwargs['generation'], kwargs['clock']
        self.frames = deque()
        self.result, self.stopped = None, False
        self.cancelled = False
        self.sequence = 0
        self.close_calls = []

    def emit(self, level=0, *, session=None, timestamp=None):
        self.sequence += 1
        width, height = SIGNATURE_SIZES[self.source]
        frame = CaptureFrame(self.source, session or self.session_id, self.generation,
            self.sequence, self.clock() if timestamp is None else timestamp, jpeg(),
            VisionSignature(1, width, height, bytes([level]) * width * height))
        self.frames.clear()
        self.frames.append(frame)
        return frame

    def drain(self):
        result = tuple(self.frames)
        self.frames.clear()
        return result

    def cancel(self):
        self.cancelled = True

    def stop(self, result=(False, 'capture_cancelled')):
        self.result, self.stopped = result, True

    def close(self, timeout=0):
        self.close_calls.append(timeout)
        return self.stopped


def until(app, session, predicate, timeout=2):
    deadline = time.monotonic() + timeout
    while not predicate():
        session.tick()
        app.processEvents()
        time.sleep(.002)
        assert time.monotonic() < deadline, 'Vision fixture failed to settle.'


@pytest.fixture(scope='module')
def app():
    return QApplication.instance() or QApplication(['vision-session-tests'])


@pytest.fixture
def create(app):
    owners, gates = [], []
    def make(factory=None, **options):
        captures, registries, clock = [], [], Clock()
        def capture_factory(**kwargs):
            value = Capture(**kwargs)
            captures.append(value)
            return value
        def registry_factory():
            value = factory() if factory is not None else Registry()
            registries.append(value)
            return value
        session = VisionSession(registry_factory, capture_factory=capture_factory, clock=clock, **options)
        owners.append((session, captures))
        return session, captures, registries, clock
    make.gates = gates
    yield make
    for gate in gates:
        gate.set()
    for session, captures in owners:
        for capture in captures:
            capture.stop()
        assert session.shutdown() or session.halted
        assert all(slot['worker'] is None or not slot['worker']._thread.is_alive()
                   for slot in session.slots.values())
        session.timer.stop()
        session.deleteLater()
    app.processEvents()


def arm(session, source='screen'):
    assert session.add_monitor('monitor-a')
    assert session.set_source(source, True, (0, 0, 64, 48) if source == 'screen' else b'camera-a')
    session.tick()


def test_selection_consent_is_stable_across_capture_epochs_and_changes_on_reselection(create):
    session, captures, _, _ = create()
    arm(session)
    selected = session.selection_snapshot()['screen']
    identity = session.inspect('screen', (0, 0, 64, 48))
    assert session.selection_snapshot()['screen'] == selected
    assert not session.cancel_inspection('screen', 'another-request')
    assert session.slots['screen']['inspection']['id'] == identity
    session.cancel_inspection('screen', identity)
    captures[0].stop()
    session.tick()
    assert session.selection_snapshot()['screen'] == selected
    session.set_source('screen', True, (4, 0, 64, 48))
    changed = session.selection_snapshot()['screen']
    assert changed['session_id'] != selected['session_id']
    assert changed['revision'] == selected['revision'] + 1


def test_passive_snapshot_admits_descriptions_provenance_and_clears_on_monitor_close(create, app):
    session, captures, _, clock = create()
    arm(session)
    assert session.visual_snapshot() is None
    captures[0].emit()
    session.tick()
    until(app, session, lambda: session.sources['screen'].accepted is not None)
    context = session.visual_snapshot()
    entry = context['sources'][0]
    assert context['requested'] is False and entry['status'] == 'current'
    assert entry['captured_at_ms'] == clock.now
    assert entry['selection_id'] == session.selection_snapshot()['screen']['session_id']
    assert set(entry) == {'source', 'status', 'description', 'captured_at_ms', 'selection_id'}
    session.remove_monitor('monitor-a')
    assert session.visual_snapshot() is None


def test_completed_chat_result_survives_continuous_restart_but_not_reselection(create, app):
    session, captures, _, _ = create()
    arm(session)
    identity = session.inspect('screen', (0, 0, 64, 48))
    captures[0].stop()
    session.tick()
    captures[1].emit()
    session.tick()
    assert session.owns_inspection_work(identity)
    captures[1].stop()
    session.tick()
    until(app, session, lambda: session.inspection_result('screen', identity) is not None)
    result = session.inspection_result('screen', identity)
    assert result.state == 'completed' and result.captured_at_ms == 1000
    assert not session.owns_inspection_work(identity)
    session.tick()
    assert session.inspection_result('screen', identity) is result
    session.set_source('screen', True, (4, 0, 64, 48))
    assert session.inspection_result('screen', identity) is None


def test_opening_and_presence_alone_start_no_capture_provider(create):
    session, captures, registries, _ = create()
    session.tick()
    assert session.settled and not captures and not registries
    assert session.add_monitor('monitor-a')
    session.tick()
    assert session.settled and not captures and not registries and session.context() == ''


@pytest.mark.parametrize('source', ['screen', 'webcam'])
def test_explicit_source_opt_in_uses_saved_vision_slot_and_closes_provider(create, app, source):
    session, captures, registries, _ = create()
    arm(session, source)
    frame = captures[0].emit()
    session.tick()
    until(app, session, lambda: session.sources[source].accepted is not None)
    assert session.sources[source].latest is frame
    assert registries[0].slots == ['vision'] and registries[0].closed
    assert registries[0].provider.closed and 'visible editor' in session.context()
    assert not captures[0].cancelled


def test_screen_and_webcam_have_independent_sessions(create, app):
    session, captures, registries, _ = create()
    arm(session)
    session.set_source('webcam', True, b'camera-a')
    session.tick()
    assert len(captures) == 2 and captures[0].session_id != captures[1].session_id
    for owner in captures:
        owner.emit()
    session.tick()
    until(app, session, lambda: all(state.accepted is not None for state in session.sources.values()))
    assert len(registries) == 2


def test_last_monitor_clears_context_and_reopen_waits_native_cleanup(create, app):
    session, captures, _, _ = create()
    arm(session)
    session.add_monitor('monitor-b')
    captures[0].emit()
    session.tick()
    until(app, session, lambda: session.sources['screen'].accepted is not None)
    session.remove_monitor('monitor-a')
    assert session.context() and not captures[0].cancelled
    session.remove_monitor('monitor-b')
    assert not session.context() and captures[0].cancelled and not session.settled
    session.add_monitor('monitor-c')
    session.tick()
    assert len(captures) == 1
    captures[0].stop()
    session.tick()
    assert len(captures) == 2 and captures[1].session_id != captures[0].session_id
    assert session.sources['screen'].latest is None
    assert all(timeout == 0 for timeout in captures[0].close_calls)


def test_retired_and_future_capture_frames_never_reach_provider(create):
    session, captures, registries, clock = create()
    arm(session)
    captures[0].emit(session='retired-session')
    session.tick()
    captures[0].emit(timestamp=clock.now + 1)
    session.tick()
    assert not registries and session.sources['screen'].latest is None


def test_unchanged_capture_reverifies_and_context_expires(create, app):
    session, captures, registries, clock = create()
    arm(session)
    captures[0].emit()
    session.tick()
    until(app, session, lambda: session.sources['screen'].accepted is not None)
    clock.now += 2000
    captures[0].emit()
    session.tick()
    assert len(registries) == 1 and session.sources['screen'].stats['unchanged'] == 1
    clock.now += 5001
    assert session.context() == ''


def test_fresh_inspection_waits_capture_cleanup_without_cached_fallback(create, app):
    session, captures, registries, _ = create()
    identity = session.inspect('screen', (0, 0, 64, 48), question='What is visible?')
    session.tick()
    captures[0].emit()
    session.tick()
    assert captures[0].cancelled and not registries and session.context() == ''
    captures[0].stop()
    session.tick()
    until(app, session, lambda: session.slots['screen']['result'] is not None)
    result = session.slots['screen']['result']
    assert result.request_id == identity and result.state == 'completed'
    assert 'visible editor' in result.description and session.context() == ''
    assert 'What is visible?' in registries[0].provider.requests[0]['messages'][0]['content'][1]['text']


def test_temporary_inspection_is_retired_when_its_monitor_closes(create):
    session, captures, registries, _ = create()
    session.add_monitor('monitor-a')
    identity = session.inspect('screen', (0, 0, 64, 48), monitor_id='monitor-a')
    session.tick()
    captures[0].emit()
    session.remove_monitor('monitor-a')
    captures[0].stop()
    session.tick()
    assert not registries and session.slots['screen']['result'].request_id == identity
    assert session.slots['screen']['result'].state == 'cancelled'


def test_expired_temporary_capture_never_calls_provider(create):
    session, captures, registries, clock = create(cleanup_timeout_ms=10000)
    session.inspect('screen', (0, 0, 64, 48))
    session.tick()
    captures[0].emit()
    session.tick()
    clock.now += 5001
    captures[0].stop()
    session.tick()
    assert not registries and session.slots['screen']['result'].code == 'capture_expired'


@pytest.mark.parametrize('code', ['capture_device_failed', 'capture_clock_invalid', 'capture_invalid_image'])
def test_native_failure_after_explicit_frame_invalidates_held_image(create, code):
    session, captures, registries, _ = create()
    session.inspect('screen', (0, 0, 64, 48))
    session.tick()
    captures[0].emit()
    session.tick()
    captures[0].stop((False, code))
    session.tick()
    assert not registries and session.slots['screen']['result'].state == 'failed'


def test_invalid_region_retires_previous_capture(create):
    session, captures, _, _ = create()
    arm(session)
    assert not session.set_source('screen', True, (0, 0, 4096, 4096))
    assert captures[0].cancelled and session.slots['screen']['selection'] is None


def test_failed_native_cleanup_retains_owner_and_blocks_all_sources(create):
    session, captures, _, _ = create()
    arm(session)
    captures[0].stop((False, 'capture_cleanup_failed'))
    session.tick()
    assert session.halted and not session.settled and captures[0] in session.retained_owners
    assert not session.set_source('webcam', True, b'camera-a')
    assert session.context() == ''


def test_provider_cleanup_failure_is_retained_even_if_future_cancelled(create, app):
    gate, started = Event(), Event()
    create.gates.append(gate)
    class HeldRegistry(Registry):
        async def aclose(self):
            started.set()
            while not gate.is_set():
                try:
                    await asyncio.sleep(.002)
                except asyncio.CancelledError:
                    pass  # Hold the actual close owner after wrapper cancellation.
            raise RuntimeError('fixture-private-owner')
    session, captures, _, _ = create(HeldRegistry)
    arm(session)
    captures[0].emit()
    session.tick()
    until(app, session, started.is_set)
    session.slots['screen']['job']['future'].cancel()
    session.tick()
    assert not session.settled and session.slots['screen']['service'].active
    gate.set()
    until(app, session, lambda: session.halted)
    assert session.retained_owners and not session.context() and captures[0].cancelled


def test_changed_scene_keeps_only_newest_pending_and_labels_recent(create, app):
    gate, entered = Event(), Event()
    create.gates.append(gate)
    class HeldProvider(Provider):
        def stream(self, request):
            parent = super().stream(request)
            async def values():
                entered.set()
                while not gate.is_set():
                    await asyncio.sleep(.002)
                async for value in parent:
                    yield value
            return values()
    first = True
    def factory():
        nonlocal first
        value = Registry(HeldProvider() if first else Provider())
        first = False
        return value
    session, captures, registries, clock = create(factory)
    arm(session)
    captures[0].emit(0)
    session.tick()
    until(app, session, entered.is_set)
    captures[0].emit(20)
    session.tick()
    newest = captures[0].emit(40)
    session.tick()
    assert session.sources['screen'].pending is newest and len(registries) == 1
    gate.set()
    until(app, session, lambda: session.sources['screen'].recent is not None)
    assert 'bukan kondisi saat ini' in session.context()
    clock.now += 2000
    session.tick()
    until(app, session, lambda: session.sources['screen'].accepted is not None)
    assert session.sources['screen'].accepted.signature is newest.signature and len(registries) == 2
