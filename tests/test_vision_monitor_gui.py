"""Native monitor controls and shared chat lifetime with fixture devices only."""

import os
from types import SimpleNamespace

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PySide6.QtWidgets import QApplication

from amika.conversation.proactive import ProactiveConversation
from amika.core.paths import AppPaths
from amika.settings.schema import empty_settings
from amika.ui.chat_window import ChatWindow
from amika.ui.vision_monitor import VisionMonitor, _preview
from amika.vision.camera_inventory import camera_fingerprint
from amika.vision.session import VisionSession
from test_vision_session import Capture, Clock, until
from test_vision_capture_service import Registry, jpeg


@pytest.fixture(scope='module')
def app():
    return QApplication.instance() or QApplication(['vision-monitor-tests'])


@pytest.fixture
def chats(app, tmp_path):
    windows, captures, inventories, registries, clocks = [], [], [], [], []
    policy = ProactiveConversation()
    def registry_factory():
        value = Registry()
        registries.append(value)
        return value
    def capture_factory(**kwargs):
        value = Capture(**kwargs)
        captures.append(value)
        return value
    def inventory():
        inventories.append(True)
        return (('Fixture camera', b'fixture-camera'),)
    def session_factory(factory):
        clock = Clock()
        clocks.append(clock)
        return VisionSession(factory, capture_factory=capture_factory, clock=clock)
    def monitor_factory(session, **kwargs):
        return VisionMonitor(session, **kwargs, camera_inventory=inventory,
            affinity_factory=lambda *args: SimpleNamespace(applied=False))
    def make():
        window = ChatWindow(AppPaths(tmp_path), registry_factory=registry_factory,
            conversation_policy=policy, vision_session_factory=session_factory,
            vision_monitor_factory=monitor_factory)
        windows.append(window)
        return window
    yield make, captures, inventories, registries, clocks
    for owner in captures:
        owner.stop()
    for window in windows:
        assert window.shutdown() or window.vision.session is not None and window.vision.session.halted
        window.deleteLater()
    app.processEvents()


def test_chat_and_monitor_opening_are_lazy(chats, app):
    make, captures, inventories, registries, _ = chats
    window = make()
    assert window.vision.session is None and not captures and not registries
    monitor = window.vision.open()
    app.processEvents()
    assert monitor.session.presence.active
    assert not captures and not inventories and not registries
    assert not any(control['enabled'].isChecked() for control in monitor.controls.values())
    assert 'unavailable' in monitor.affinity_label.text()


def test_saved_region_and_analysis_apply_after_retirement_with_capture_off(chats, app):
    make, captures, inventories, registries, clocks = chats
    window = make()
    initial = empty_settings()
    initial.update(preferences={'visionEnabled': True, 'screenCaptureAllowed': True, 'cameraCaptureAllowed': True},
                   vision={'screenRegion': [-1920, 120, 320, 200]})
    assert window.apply_settings(initial)
    monitor = window.vision.open()
    assert monitor.selection('screen') == (-1920, 120, 320, 200)
    assert not captures and not inventories and not registries
    monitor.controls['screen']['enabled'].setChecked(True)
    session = monitor.session
    session.tick()
    assert captures[0].kwargs['selection'] == (-1920, 120, 320, 200)

    saved = {**initial, 'version': 1, 'vision': {'screenRegion': [-1800, 0, 640, 360],
        'freshnessMs': 2500, 'minInferenceIntervalMs': 6500, 'screenChangeThreshold': 6.5,
        'webcamChangeThreshold': 7.5, 'screenMaxWidth': 800, 'screenJpegQuality': 65,
        'webcamJpegQuality': 50}}
    assert window.apply_settings(saved)
    assert captures[0].cancelled and monitor.closed and window.vision.open() is None
    assert session.sources['screen'].freshness_ms == 5000
    captures[0].stop()
    until(app, session, lambda: window._settings_pending is None)
    assert session.sources['screen'].min_inference_interval_ms == 6500
    assert session.sources['screen'].change_threshold == 6.5
    assert session.sources['webcam'].change_threshold == 7.5
    reopened = window.vision.open()
    assert reopened.selection('screen') == (-1800, 0, 640, 360)
    assert not any(control['enabled'].isChecked() for control in reopened.controls.values())
    assert len(captures) == 1 and not inventories and not registries
    reopened.controls['screen']['enabled'].setChecked(True)
    session.tick()
    assert captures[1].kwargs['selection'] == (-1800, 0, 640, 360)
    assert (captures[1].kwargs['jpeg_width'], captures[1].kwargs['jpeg_quality']) == (800, 65)
    frame = captures[1].emit()
    clocks[0].now += 2500
    assert session.sources['screen'].is_fresh(frame)
    clocks[0].now += 1
    assert not session.sources['screen'].is_fresh(frame)
    assert session.inspect('webcam', b'fixture-camera') is not None
    session.tick()
    assert (captures[2].kwargs['jpeg_width'], captures[2].kwargs['jpeg_quality']) == (1280, 50)


def test_camera_enumeration_is_explicit_and_does_not_capture(chats):
    make, captures, inventories, registries, _ = chats
    monitor = make().vision.open()
    monitor._cameras()
    until(QApplication.instance(), monitor.session, lambda: monitor.cameras.count() == 1)
    monitor.tick()
    assert inventories == [True] and monitor.cameras.currentData() == b'fixture-camera'
    assert not captures and not registries
    monitor.controls['webcam']['enabled'].setChecked(True)
    monitor.session.tick()
    assert captures[0].kwargs['selection'] == b'fixture-camera'


@pytest.mark.parametrize('present', [True, False])
def test_monitor_resolves_saved_camera_only_on_explicit_discovery(chats, app, present):
    make, captures, inventories, registries, _ = chats
    window = make()
    preferred = b'preferred-fixture'
    settings = empty_settings()
    settings['ui']['language'] = 'en'
    settings.update(preferences={'visionEnabled': True, 'cameraCaptureAllowed': True},
                    vision={'cameraFingerprint': camera_fingerprint(preferred)})
    assert window.apply_settings(settings)
    monitor = window.vision.open()

    def inventory():
        inventories.append(True)
        return (('Camera', b'different-fixture'), ('Camera', preferred)) if present else (
            ('Camera', b'different-fixture'),)

    monitor.camera_inventory = inventory
    camera = monitor.controls['webcam']
    assert not inventories and monitor.cameras.count() == 0 and not camera['inspect'].isEnabled()
    monitor._cameras()
    until(app, monitor.session, lambda: monitor.inventory is None)
    monitor.refresh()
    assert inventories == [True] and not captures and not registries
    assert not camera['enabled'].isChecked()
    if present:
        assert monitor.selection('webcam') == preferred
    else:
        assert monitor.selection('webcam') is None and 'unavailable' in monitor.cameras.placeholderText()
        assert not camera['inspect'].isEnabled() and monitor.inspect('webcam') is None
        assert not camera['enabled'].isEnabled()
        monitor.cameras.setCurrentIndex(0)
    assert camera['enabled'].isEnabled()
    camera['enabled'].setChecked(True)
    monitor.session.tick()
    assert captures[0].kwargs['selection'] == (preferred if present else b'different-fixture')


def test_two_chat_monitors_share_selection_and_one_capture_owner(chats):
    make, captures, _, _, _ = chats
    first, second = make(), make()
    monitor_a, monitor_b = first.vision.open(), second.vision.open()
    assert monitor_a.session is monitor_b.session
    monitor_a.region[2].setValue(64)
    monitor_a.region[3].setValue(48)
    monitor_a.controls['screen']['enabled'].setChecked(True)
    monitor_a.session.tick()
    monitor_b.refresh()
    assert len(captures) == 1 and monitor_b.controls['screen']['enabled'].isChecked()
    assert monitor_b.selection('screen') == (0, 0, 64, 48)
    first.close()
    assert not captures[0].cancelled and second.vision.session.presence.active
    second.close()
    assert captures[0].cancelled and not second.vision.session.presence.active
    assert not second.vision.settled


def test_preview_and_description_clear_when_source_disabled(chats, app):
    make, captures, _, _, _ = chats
    monitor = make().vision.open()
    monitor.controls['screen']['enabled'].setChecked(True)
    monitor.session.tick()
    captures[0].emit()
    monitor.session.tick()
    until(app, monitor.session, lambda: monitor.session.sources['screen'].accepted is not None)
    monitor.refresh()
    assert not monitor.previews['screen'].pixmap().isNull()
    assert 'visible editor' in monitor.descriptions['screen'].text()
    monitor.controls['screen']['enabled'].setChecked(False)
    monitor.refresh()
    assert monitor.descriptions['screen'].text() == ''
    assert monitor.previews['screen'].pixmap().isNull()


def test_fresh_inspection_control_waits_native_cleanup(chats, app):
    make, captures, _, registries, _ = chats
    monitor = make().vision.open()
    identity = monitor.inspect('screen')
    monitor.session.tick()
    captures[0].emit()
    monitor.session.tick()
    assert captures[0].cancelled and not registries
    captures[0].stop()
    monitor.session.tick()
    until(app, monitor.session, lambda: monitor.session.slots['screen']['result'] is not None)
    monitor.refresh()
    assert monitor.session.slots['screen']['result'].request_id == identity
    assert 'Fresh inspection:' in monitor.descriptions['screen'].text()
    monitor.controls['screen']['enabled'].setChecked(True)
    monitor.session.tick()
    monitor.refresh()
    assert monitor.session.slots['screen']['result'] is None
    assert monitor.descriptions['screen'].text() == ''


def test_settled_closed_session_can_be_replaced_without_reusing_sources(chats):
    make, _, _, _, _ = chats
    first = make()
    first.vision.open()
    previous = first.vision.session
    assert first.shutdown()
    second = make()
    monitor = second.vision.open()
    assert monitor is not None and monitor.session is not previous
    assert all(slot['selection'] is None for slot in monitor.session.slots.values())


def test_closing_chat_retains_blocked_camera_discovery_without_gui_wait(chats):
    from threading import Event
    import time
    make, _, _, _, _ = chats
    window = make()
    monitor = window.vision.open()
    entered, release = Event(), Event()
    def held():
        entered.set()
        release.wait(2)
        return (('Fixture camera', b'fixture-camera'),)
    monitor.camera_inventory = held
    try:
        monitor._cameras()
        assert entered.wait(1)
        started = time.monotonic()
        window.close()
        assert time.monotonic() - started < .2
        assert not window.vision.settled and monitor.inventory is not None
        window._poll()
        assert monitor.inventory is not None
        release.set()
        until(QApplication.instance(), monitor.session,
              lambda: monitor.inventory is None or monitor.inventory.stopped)
        window._poll()
        assert window.vision.settled and monitor.cameras.count() == 0
    finally:
        release.set()


@pytest.mark.parametrize('source', ['screen', 'webcam'])
def test_selection_changes_cancel_temporary_inspection_while_continuous_is_off(chats, source):
    make, captures, _, registries, _ = chats
    monitor = make().vision.open()
    if source == 'webcam':
        monitor.camera_inventory = lambda: (('Camera A', b'camera-a'), ('Camera B', b'camera-b'))
        monitor._cameras()
        until(QApplication.instance(), monitor.session, lambda: monitor.inventory is None)
    identity = monitor.inspect(source)
    monitor.session.tick()
    owner = captures[-1]
    owner.emit()
    assert not monitor.controls[source]['enabled'].isChecked()
    if source == 'screen':
        monitor.region[0].setValue(1)
    else:
        monitor.cameras.setCurrentIndex(1)
    owner.stop()
    monitor.session.tick()
    result = monitor.session.slots[source]['result']
    assert owner.cancelled and not registries and result.request_id == identity and result.state == 'cancelled'
@pytest.mark.parametrize('value', [b'', b'not-jpeg', b'\xff\xd8\xff\xd9'])
def test_malformed_preview_is_rejected_before_gui_allocation(value):
    assert _preview(value) is None


def test_bounded_fixture_preview_is_readable(app):
    assert not _preview(jpeg()).isNull()
