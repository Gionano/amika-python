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


def arm(session, source='screen', *, analyze=False):
    assert session.add_monitor('monitor-a')
    assert session.set_source(source, True, (0, 0, 64, 48) if source == 'screen' else b'camera-a')
    if analyze:
        session.set_continuous_vision(True)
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


def test_passive_snapshot_keeps_provenance_after_monitor_closes_until_analysis_is_off(create, app):
    session, captures, _, clock = create()
    arm(session, analyze=True)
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
    assert session.visual_snapshot() == context
    session.set_continuous_vision(False)
    assert session.visual_snapshot() is None
    assert session.context() == '' and session.source_is_live('screen')


@pytest.mark.parametrize('close_before_request', [True, False])
def test_completed_chat_result_survives_continuous_restart_but_not_reselection(create, app, close_before_request):
    session, captures, registries, _ = create()
    arm(session)
    if close_before_request:
        session.remove_monitor('monitor-a')
    identity = session.inspect('screen', (0, 0, 64, 48))
    captures[0].stop()
    session.tick()
    captures[1].emit()
    session.tick()
    if not close_before_request:
        session.remove_monitor('monitor-a')
    assert session.owns_inspection_work(identity)
    captures[1].stop()
    session.tick()
    until(app, session, lambda: session.inspection_result('screen', identity) is not None)
    result = session.inspection_result('screen', identity)
    assert result.state == 'completed' and result.captured_at_ms == 1000
    assert not session.owns_inspection_work(identity)
    session.tick()
    assert session.inspection_result('screen', identity) is result
    captures[-1].emit()
    session.tick()
    assert len(registries) == 1 and not session.continuous_vision and session.visual_snapshot() is None
    session.set_source('screen', True, (4, 0, 64, 48))
    assert session.inspection_result('screen', identity) is None


def test_opening_and_presence_alone_start_no_capture_provider(create):
    session, captures, registries, _ = create()
    session.tick()
    assert session.settled and not captures and not registries
    assert not session.continuous_vision and not any(session.source_is_live(s) for s in session.sources)
    assert session.add_monitor('monitor-a')
    session.tick()
    assert session.settled and not captures and not registries and session.context() == ''


@pytest.mark.parametrize('source', ['screen', 'webcam'])
def test_continuous_vision_uses_saved_vision_slot_and_closes_provider(create, app, source):
    session, captures, registries, _ = create()
    arm(session, source, analyze=True)
    frame = captures[0].emit()
    session.tick()
    until(app, session, lambda: session.sources[source].accepted is not None)
    assert session.sources[source].latest is frame
    assert registries[0].slots == ['vision'] and registries[0].closed
    assert registries[0].provider.closed and 'visible editor' in session.context()
    assert not captures[0].cancelled


def test_screen_and_webcam_have_independent_sessions(create, app):
    session, captures, registries, _ = create()
    arm(session, analyze=True)
    session.set_source('webcam', True, b'camera-a')
    session.tick()
    assert len(captures) == 2 and captures[0].session_id != captures[1].session_id
    for owner in captures:
        owner.emit()
    session.tick()
    until(app, session, lambda: all(state.accepted is not None for state in session.sources.values()))
    assert len(registries) == 2


def test_closing_all_monitors_and_reopening_keeps_the_same_capture_and_analysis(create, app):
    session, captures, registries, clock = create()
    arm(session, analyze=True)
    session.add_monitor('monitor-b')
    owner = captures[0]
    owner.emit()
    session.tick()
    until(app, session, lambda: session.sources['screen'].accepted is not None)
    session.remove_monitor('monitor-a')
    assert session.context() and not captures[0].cancelled
    session.remove_monitor('monitor-b')
    assert session.context() and not session.presence.active
    clock.now += 2000
    latest = owner.emit(100)
    session.tick()
    until(app, session, lambda: session.sources['screen'].accepted is not None
          and session.sources['screen'].accepted.signature is latest.signature)
    assert len(registries) == 2 and not owner.cancelled
    session.add_monitor('monitor-c')
    session.tick()
    assert captures == [owner] and session.sources['screen'].latest is latest


@pytest.mark.parametrize('sources', [('screen',), ('webcam',), ('screen', 'webcam')])
def test_local_capture_admits_frames_without_monitor_or_provider(create, sources):
    session, captures, registries, clock = create()
    selections = {'screen': (0, 0, 64, 48), 'webcam': b'camera-a'}
    for name in sources:
        assert session.set_source(name, True, selections[name])
    session.tick()
    assert {owner.source for owner in captures} == set(sources)
    for owner in captures:
        assert not session.source_is_live(owner.source)
        owner.emit(session='retired-session')
    session.tick()
    assert not any(session.source_is_live(name) for name in sources)
    for level in (0, 20, 40):
        clock.now += 2100
        expected = {owner.source: owner.emit(level) for owner in captures}
        session.tick()
        for name in sources:
            assert session.source_is_live(name) and session.sources[name].latest is expected[name]
            assert session.slots[name]['job'] is None and session.sources[name].stats['inferred'] == 0
        assert not registries and not session.context() and session.visual_snapshot() is None


@pytest.mark.parametrize(('stopped', 'revoke'), [('webcam', True), ('screen', False), ('webcam', False)])
def test_background_sources_stop_individually_then_release_on_session_exit(create, stopped, revoke):
    session, captures, registries, _ = create()
    arm(session)
    session.set_source('webcam', True, b'camera-a')
    session.tick()
    stopped_owner = next(owner for owner in captures if owner.source == stopped)
    remaining_owner = next(owner for owner in captures if owner.source != stopped)
    for owner in captures:
        owner.emit()
    session.tick()
    session.remove_monitor('monitor-a')
    if revoke:
        session.set_allowed_sources({remaining_owner.source})
    else:
        assert session.set_source(stopped, False)
    assert stopped_owner.cancelled and not session.source_is_live(stopped)
    assert not remaining_owner.cancelled and session.source_is_live(remaining_owner.source)
    stopped_owner.stop()
    if revoke:
        session.set_allowed_sources({'screen', 'webcam'})
    session.tick()
    assert session.slots[stopped]['capture'] is None and len(captures) == 2
    session.close()
    assert remaining_owner.cancelled and not session.source_is_live(remaining_owner.source)
    remaining_owner.stop()
    assert session.shutdown() and not registries and len(captures) == 2


def test_camera_disconnect_leaves_screen_capture_running(create):
    session, captures, _, _ = create()
    arm(session)
    session.set_source('webcam', True, b'camera-a')
    session.tick()
    screen, webcam = captures
    screen.emit()
    webcam.emit()
    session.tick()
    assert session.source_is_live('webcam')
    webcam.stop((False, 'capture_device_failed'))
    session.tick()
    assert session.slots['webcam']['error'] and session.slots['webcam']['analysis_error'] is None
    assert not session.source_is_live('webcam')
    assert session.source_is_live('screen') and not screen.cancelled


def test_unavailable_analysis_preserves_local_frames_and_retries_on_next_opt_in(create, app):
    attempts = iter((Registry(available=False, unavailable_code='AUTH'), Registry()))
    session, captures, registries, clock = create(lambda: next(attempts))
    arm(session, analyze=True)
    owner = captures[0]
    owner.emit()
    session.tick()
    slot = session.slots['screen']
    until(app, session, lambda: slot['analysis_error'] is not None)
    assert slot['analysis_error'] == 'AUTH' and slot['error'] is None
    for level in (20, 40):
        clock.now += 2100
        frame = owner.emit(level)
        session.tick()
        assert session.sources['screen'].latest is frame and session.source_is_live('screen')
    assert len(registries) == 1 and not owner.cancelled
    session.set_continuous_vision(False)
    session.set_continuous_vision(True)
    owner.emit(60)
    until(app, session, lambda: session.sources['screen'].accepted is not None)
    assert len(registries) == 2 and slot['analysis_error'] is None and not owner.cancelled


def test_failed_explicit_inspection_reports_analysis_error_and_resumes_selected_camera(create, app):
    session, captures, registries, _ = create(lambda: Registry(available=False, unavailable_code='AUTH'))
    arm(session, 'webcam')
    captures[0].emit()
    session.tick()
    session.remove_monitor('monitor-a')
    identity = session.inspect('webcam', b'camera-a', question='What is in front of the camera?')
    captures[0].stop()
    session.tick()
    captures[1].emit()
    session.tick()
    captures[1].stop()
    until(app, session, lambda: len(captures) == 3)
    captures[2].emit()
    session.tick()
    result = session.inspection_result('webcam', identity)
    assert result is not None and result.state == 'failed' and result.code == 'AUTH'
    assert session.slots['webcam']['analysis_error'] == 'AUTH' and session.slots['webcam']['error'] is None
    assert session.source_is_live('webcam') and not session.context() and len(registries) == 1


def test_analysis_off_retires_automatic_job_and_delayed_observation(create, app):
    entered, release = Event(), Event()
    create.gates.append(release)

    class ClosingRegistry(Registry):
        async def aclose(self):
            entered.set()
            while not release.is_set():
                await asyncio.sleep(.002)
            await super().aclose()

    session, captures, registries, clock = create(ClosingRegistry)
    arm(session, analyze=True)
    owner = captures[0]
    owner.emit()
    session.tick()
    until(app, session, entered.is_set)
    cancel = session.slots['screen']['job']['cancel']
    session.set_continuous_vision(False)
    assert cancel.is_set() and session.source_is_live('screen') and not owner.cancelled
    release.set()
    until(app, session, lambda: session.slots['screen']['job'] is None)
    clock.now += 2200
    local_frame = owner.emit(80)
    session.tick()
    assert session.sources['screen'].latest is local_frame
    assert session.sources['screen'].accepted is None and len(registries) == 1
    assert not session.context() and session.visual_snapshot() is None


def test_analysis_off_preserves_explicit_inspection_awaiting_delivery(create, app):
    session, captures, registries, _ = create()
    session.set_continuous_vision(True)
    identity = session.inspect('screen', (0, 0, 64, 48), question='Describe this selected region.')
    session.tick()
    captures[0].emit()
    session.tick()
    captures[0].stop()
    session.tick()
    job = session.slots['screen']['job']
    assert job['future'].result(timeout=2).state == 'completed'
    session.set_continuous_vision(False)
    until(app, session, lambda: session.inspection_result('screen', identity) is not None)
    assert not job['cancel'].is_set() and session.inspection_result('screen', identity).state == 'completed'
    assert not session.context() and session.visual_snapshot() is None and len(registries) == 1


def test_retired_and_future_capture_frames_never_reach_provider(create):
    session, captures, registries, clock = create()
    arm(session, analyze=True)
    captures[0].emit(session='retired-session')
    session.tick()
    captures[0].emit(timestamp=clock.now + 1)
    session.tick()
    assert not registries and session.sources['screen'].latest is None


def test_unchanged_capture_reverifies_and_context_expires(create, app):
    session, captures, registries, clock = create()
    arm(session, analyze=True)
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


@pytest.mark.parametrize('close_owner_before_delivery', [False, True])
def test_monitor_inspection_uses_next_frame_from_live_camera(create, app, close_owner_before_delivery):
    session, captures, registries, clock = create()
    arm(session, 'webcam')
    session.add_monitor('monitor-b')
    camera = captures[0]
    camera.emit()
    session.tick()
    clock.now += 10
    camera.emit(timestamp=clock.now - 5)
    identity = session.inspect('webcam', b'camera-a', monitor_id='monitor-a')
    assert identity is not None
    session.remove_monitor('monitor-b')
    late_frame = camera.emit(timestamp=clock.now - 2)
    session.tick()
    assert session.sources['webcam'].latest is late_frame and not camera.cancelled
    assert session.slots['webcam']['job'] is None and not registries

    clock.now += 10
    fresh = camera.emit()
    session.tick()
    job = session.slots['webcam']['job']
    assert job['future'].result(timeout=2).state == 'completed'
    if close_owner_before_delivery:
        session.remove_monitor('monitor-a')
    until(app, session, lambda: session.slots['webcam']['job'] is None)
    result = session.inspection_result('webcam', identity)
    if close_owner_before_delivery:
        assert result.state == 'cancelled' and job['cancel'].is_set()
    else:
        assert result.state == 'completed' and result.captured_at_ms == fresh.captured_at_ms
        session.remove_monitor('monitor-a')
    assert captures == [camera] and not camera.cancelled and session.source_is_live('webcam')
    assert len(registries) == 1 and session.visual_snapshot() is None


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
    arm(session, analyze=True)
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
    arm(session, analyze=True)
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
